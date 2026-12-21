import re
from datetime import timedelta

import pytest

from app.models.enums import Role
from app.tasks.expiry import sweep_once
from tests.conftest import NOW, iso, settle


async def _seats(client, event_id):
    return (await client.get(f"/events/{event_id}")).json()["seats_available"]


async def test_booking_snapshot_and_server_side_totals(client, make_event, attendee, book):
    event = await make_event(capacity=10, price="25.50")
    response = await book(attendee, event["id"], 3)
    assert response.status_code == 201
    body = response.json()
    assert re.fullmatch(r"BK-[A-Z2-9]{10}", body["reference"])
    assert (body["unit_price"], body["subtotal"], body["discount"], body["total"]) == (
        "25.50",
        "76.50",
        "0.00",
        "76.50",
    )
    assert (body["status"], body["payment_status"], body["source"]) == ("pending", "unpaid", "direct")
    assert body["event_title"] == event["title"] and body["coupon_code"] is None
    assert body["expires_at"] == iso(NOW + timedelta(minutes=15))
    assert await _seats(client, event["id"]) == 7


async def test_price_snapshot_survives_event_changes(client, organizer, make_event, attendee, book, pay):
    event = await make_event(price="20.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await pay(attendee, ref)
    await client.patch(f"/events/{event['id']}", json={"title": "Renamed"}, headers=organizer.headers)
    booking = (await client.get(f"/bookings/{ref}", headers=attendee.headers)).json()
    assert booking["event_title"] != "Renamed" and booking["unit_price"] == "20.00"


@pytest.mark.parametrize(
    "body",
    [
        {"quantity": 1, "price": "0.01"},
        {"quantity": 1, "total": "0.00"},
        {"quantity": 1, "status": "confirmed"},
        {"quantity": 1, "payment_status": "paid"},
        {"quantity": 0},
        {"quantity": -1},
        {"quantity": 101},
        {"quantity": "two"},
        {"quantity": 1.5},
        {},
    ],
)
async def test_booking_rejects_untrusted_or_invalid_input(client, make_event, attendee, body):
    event = await make_event()
    response = await client.post(f"/events/{event['id']}/bookings", json=body, headers=attendee.headers)
    assert response.status_code == 422, response.text
    assert await _seats(client, event["id"]) == 10


async def test_quantity_above_configured_maximum(client, make_event, attendee, book):
    event = await make_event(capacity=50)
    response = await book(attendee, event["id"], 11)
    assert response.status_code == 400 and response.json()["error"]["code"] == "quantity_too_large"
    assert await _seats(client, event["id"]) == 50


async def test_capacity_is_enforced_with_details(client, make_event, make_user, book):
    event = await make_event(capacity=3)
    first, second = await make_user(), await make_user()
    assert (await book(first, event["id"], 2)).status_code == 201
    response = await book(second, event["id"], 2)
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "insufficient_capacity" and error["details"][0]["message"] == "seats_available=1"
    assert (await book(second, event["id"], 1)).status_code == 201
    assert await _seats(client, event["id"]) == 0
    third = await make_user()
    assert (await book(third, event["id"], 1)).status_code == 409


async def test_free_event_confirms_immediately(client, make_event, attendee, book, pay):
    event = await make_event(price="0.00")
    body = (await book(attendee, event["id"], 2)).json()
    assert (body["status"], body["payment_status"], body["total"]) == ("confirmed", "not_required", "0.00")
    assert body["expires_at"] is None and body["confirmed_at"] is not None
    refused = await pay(attendee, body["reference"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "booking_not_payable"


async def test_duplicate_active_booking_is_rejected(client, make_event, attendee, book):
    event = await make_event()
    assert (await book(attendee, event["id"], 2)).status_code == 201
    second = await book(attendee, event["id"], 1)
    assert second.status_code == 409 and second.json()["error"]["code"] == "duplicate_booking"
    assert await _seats(client, event["id"]) == 8  # the rejected request reserved nothing


async def test_idempotency_key_replays_the_original(client, make_event, make_user, attendee, book):
    event = await make_event()
    key = {"headers": {"Idempotency-Key": "order-12345678"}}
    first = await book(attendee, event["id"], 2, **key)
    replay = await book(attendee, event["id"], 2, **key)
    assert (first.status_code, replay.status_code) == (201, 200)
    assert first.json()["reference"] == replay.json()["reference"]
    assert await _seats(client, event["id"]) == 8
    clash = await book(attendee, event["id"], 3, **key)
    assert clash.status_code == 409 and clash.json()["error"]["code"] == "idempotency_key_reuse"
    # Keys are scoped to the user.
    other = await make_user()
    assert (await book(other, event["id"], 1, **key)).status_code == 201
    assert (await book(other, event["id"], 1, headers={"Idempotency-Key": "short"})).status_code == 422


async def test_booking_state_checks(client, organizer, make_event, attendee, book, frozen_clock):
    draft = await make_event(publish=False)
    assert (await book(attendee, draft["id"])).status_code == 404
    assert (await book(attendee, 99999)).status_code == 404
    cancelled = await make_event()
    await client.post(f"/events/{cancelled['id']}/cancel", headers=organizer.headers)
    refused = await book(attendee, cancelled["id"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "event_not_open"
    open_event = await make_event()
    frozen_clock.advance(days=9, minutes=1)  # past the registration deadline
    late = await book(attendee.refresh(), open_event["id"])
    assert late.status_code == 409 and late.json()["error"]["code"] == "registration_closed"
    assert (await client.post(f"/events/{open_event['id']}/bookings", json={"quantity": 1})).status_code == 401


async def test_cancel_pending_booking_releases_seats(client, make_event, attendee, book):
    event = await make_event(capacity=4)
    ref = (await book(attendee, event["id"], 3)).json()["reference"]
    cancelled = await client.post(f"/bookings/{ref}/cancel", headers=attendee.headers)
    assert cancelled.status_code == 200
    body = cancelled.json()
    assert (body["status"], body["cancel_reason"], body["expires_at"]) == ("cancelled", "user", None)
    assert await _seats(client, event["id"]) == 4
    again = await client.post(f"/bookings/{ref}/cancel", headers=attendee.headers)
    assert again.status_code == 409 and again.json()["error"]["code"] == "booking_not_cancellable"
    assert await _seats(client, event["id"]) == 4  # not released twice
    # A cancelled booking no longer blocks a new one.
    assert (await book(attendee, event["id"], 1)).status_code == 201


async def test_cancel_paid_booking_refunds(client, make_event, attendee, book, pay):
    event = await make_event(capacity=4)
    ref = (await book(attendee, event["id"], 2)).json()["reference"]
    await pay(attendee, ref)
    body = (await client.post(f"/bookings/{ref}/cancel", headers=attendee.headers)).json()
    assert (body["status"], body["payment_status"]) == ("cancelled", "refunded")
    assert (await client.get("/payments/me", headers=attendee.headers)).json()["items"][0]["status"] == "refunded"
    assert await _seats(client, event["id"]) == 4
    await settle()
    kinds = [n["type"] for n in (await client.get("/notifications", headers=attendee.headers)).json()["items"]]
    assert "booking_cancelled" in kinds


async def test_cancellation_deadline(client, admin, make_event, attendee, book, pay, frozen_clock):
    event = await make_event(price="10.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await pay(attendee, ref)
    frozen_clock.advance(days=9, hours=1)  # 23h before the start: inside the 24h cutoff
    late = await client.post(f"/bookings/{ref}/cancel", headers=attendee.refresh().headers)
    assert late.status_code == 409 and late.json()["error"]["code"] == "cancellation_deadline_passed"
    assert (await client.get(f"/bookings/{ref}", headers=attendee.headers)).json()["status"] == "confirmed"
    forced = await client.post(f"/bookings/{ref}/cancel", headers=admin.refresh().headers)
    assert forced.status_code == 200 and forced.json()["cancel_reason"] == "admin"
    logs = (await client.get("/admin/audit-logs?action=booking.cancel", headers=admin.headers)).json()
    assert logs["total"] == 1


async def test_cancellation_allowed_exactly_at_the_cutoff(client, make_event, attendee, book, pay, frozen_clock):
    event = await make_event(price="10.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await pay(attendee, ref)
    frozen_clock.advance(days=9)  # exactly 24h before start
    assert (await client.post(f"/bookings/{ref}/cancel", headers=attendee.refresh().headers)).status_code == 200


async def test_expired_reservation_is_released_lazily(client, make_event, make_user, book, pay, frozen_clock):
    event = await make_event(capacity=1)
    first, second = await make_user(), await make_user()
    ref = (await book(first, event["id"])).json()["reference"]
    assert (await book(second, event["id"])).status_code == 409
    frozen_clock.advance(minutes=14, seconds=59)
    assert (await book(second.refresh(), event["id"])).status_code == 409  # hold still valid
    frozen_clock.advance(seconds=1)  # the hold is over exactly now
    assert (await book(second.refresh(), event["id"])).status_code == 201
    expired = (await client.get(f"/bookings/{ref}", headers=first.refresh().headers)).json()
    assert (expired["status"], expired["cancel_reason"]) == ("cancelled", "expired")
    late_payment = await pay(first, ref)
    assert late_payment.status_code == 409 and late_payment.json()["error"]["code"] == "booking_not_payable"


async def test_paying_an_expired_hold_is_refused_and_releases_it(client, make_event, attendee, book, pay, frozen_clock):
    event = await make_event(capacity=2)
    ref = (await book(attendee, event["id"], 2)).json()["reference"]
    frozen_clock.advance(minutes=16)
    response = await pay(attendee.refresh(), ref)
    assert response.status_code == 409 and response.json()["error"]["code"] == "reservation_expired"
    assert await _seats(client, event["id"]) == 2
    assert (await client.get("/payments/me", headers=attendee.headers)).json()["total"] == 0


async def test_background_sweeper_releases_expired_holds(client, make_event, attendee, book, frozen_clock):
    event = await make_event(capacity=2)
    await book(attendee, event["id"], 2)
    assert await sweep_once() == 0
    frozen_clock.advance(minutes=20)
    assert await sweep_once() == 1
    assert await _seats(client, event["id"]) == 2
    assert await sweep_once() == 0


async def test_attendance_marking(client, make_user, make_event, book, pay, frozen_clock):
    owner = await make_user(Role.organizer)
    other_organizer = await make_user(Role.organizer)
    buyer = await make_user()
    event = await make_event(owner=owner, price="10.00")
    ref = (await book(buyer, event["id"])).json()["reference"]
    pending = await client.post(f"/bookings/{ref}/attend", headers=owner.headers)
    assert pending.status_code == 409 and pending.json()["error"]["code"] == "invalid_booking_state"
    await pay(buyer, ref)
    early = await client.post(f"/bookings/{ref}/attend", headers=owner.headers)
    assert early.status_code == 409 and early.json()["error"]["code"] == "event_not_started"
    frozen_clock.advance(days=10, minutes=1)
    assert (await client.post(f"/bookings/{ref}/attend", headers=other_organizer.refresh().headers)).status_code == 404
    assert (await client.post(f"/bookings/{ref}/attend", headers=buyer.refresh().headers)).status_code == 403
    done = await client.post(f"/bookings/{ref}/attend", headers=owner.refresh().headers)
    assert done.status_code == 200 and done.json()["status"] == "attended"
    assert (await client.post(f"/bookings/{ref}/attend", headers=owner.headers)).status_code == 409
    # An attended booking can no longer be cancelled.
    assert (await client.post(f"/bookings/{ref}/cancel", headers=buyer.headers)).status_code == 409


async def test_booking_history_and_attendee_list(client, organizer, make_event, make_user, attendee, book):
    events = [await make_event(title=f"Event {i}", price="0.00") for i in range(3)]
    for event in events:
        await book(attendee, event["id"])
    history = (await client.get("/bookings/me?page_size=2", headers=attendee.headers)).json()
    assert history["total"] == 3 and len(history["items"]) == 2 and history["pages"] == 2
    assert history["items"][0]["event_title"] == "Event 2"  # newest first
    assert (await client.get("/bookings/me?status=cancelled", headers=attendee.headers)).json()["total"] == 0
    assert (await client.get("/bookings/me?status=bogus", headers=attendee.headers)).status_code == 422

    other = await make_user()
    await book(other, events[0]["id"], 2)
    listing = (await client.get(f"/events/{events[0]['id']}/attendees", headers=organizer.headers)).json()
    assert listing["total"] == 2
    assert {a["attendee_id"] for a in listing["items"]} == {attendee.user_id, other.user_id}
    assert listing["items"][0]["email"] == attendee.email
    only_confirmed = await client.get(
        f"/events/{events[0]['id']}/attendees?status=confirmed", headers=organizer.headers
    )
    assert only_confirmed.json()["total"] == 2
    assert (await client.get(f"/events/{events[0]['id']}/attendees?status=pending", headers=organizer.headers)).json()[
        "total"
    ] == 0
