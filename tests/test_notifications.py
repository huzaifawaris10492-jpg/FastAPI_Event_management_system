import logging

from app.tasks import email as email_tasks
from tests.conftest import settle


async def _notes(client, actor, query=""):
    return (await client.get(f"/notifications{query}", headers=actor.headers)).json()


async def test_booking_creates_in_app_notification_and_mock_email(client, make_event, attendee, book):
    event = await make_event(price="0.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await settle()
    notes = await _notes(client, attendee)
    assert notes["total"] == 1
    note = notes["items"][0]
    assert note["type"] == "booking_confirmed" and ref in note["message"]
    assert note["resource_id"] == ref and note["is_read"] is False and note["read_at"] is None
    assert [m.to for m in email_tasks.outbox] == [attendee.email]
    assert "confirmed" in email_tasks.outbox[0].body


async def test_pending_reservation_sends_nothing_until_payment_outcome(client, make_event, attendee, book, pay):
    event = await make_event(price="10.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await settle()
    assert (await _notes(client, attendee))["total"] == 0
    await pay(attendee, ref)
    await settle()
    assert (await _notes(client, attendee))["total"] == 2


async def test_mark_read_is_idempotent_and_filters(client, make_event, attendee, book, pay, frozen_clock):
    event = await make_event(price="10.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    await pay(attendee, ref)
    await settle()
    first, second = (await _notes(client, attendee))["items"]
    read = await client.patch(f"/notifications/{first['id']}/read", headers=attendee.headers)
    assert read.status_code == 200 and read.json()["is_read"] is True
    stamp = read.json()["read_at"]
    frozen_clock.advance(minutes=5)
    again = await client.patch(f"/notifications/{first['id']}/read", headers=attendee.refresh().headers)
    assert again.json()["read_at"] == stamp  # first read time is kept
    assert (await _notes(client, attendee, "?unread_only=true"))["total"] == 1
    assert (await client.patch("/notifications/9999/read", headers=attendee.headers)).status_code == 404
    assert (await client.patch("/notifications/abc/read", headers=attendee.headers)).status_code == 422
    done = await client.post("/notifications/read-all", headers=attendee.headers)
    assert done.json()["message"].startswith("1 notification")
    assert (await _notes(client, attendee, "?unread_only=true"))["total"] == 0
    assert second["id"] != first["id"]


async def test_notifications_require_authentication(client):
    assert (await client.get("/notifications")).status_code == 401
    assert (await client.post("/notifications/read-all")).status_code == 401


async def test_email_failure_does_not_affect_the_booking(client, make_event, attendee, book, monkeypatch, caplog):
    async def broken_email(*_args, **_kwargs):
        raise RuntimeError("smtp down")

    monkeypatch.setattr("app.tasks.notifications.send_email", broken_email)
    event = await make_event(price="0.00")
    with caplog.at_level(logging.ERROR):
        response = await book(attendee, event["id"])
        await settle()
    assert response.status_code == 201 and response.json()["status"] == "confirmed"
    assert (await _notes(client, attendee))["total"] == 1  # the in-app record still exists
    assert "Could not send e-mail" in caplog.text


async def test_notification_storage_failure_does_not_affect_the_booking(
    client, make_event, attendee, book, monkeypatch, caplog
):
    def broken_sessionmaker():
        raise RuntimeError("notification store unavailable")

    monkeypatch.setattr("app.tasks.notifications.get_sessionmaker", broken_sessionmaker)
    event = await make_event(price="0.00", capacity=3)
    with caplog.at_level(logging.ERROR):
        response = await book(attendee, event["id"], 2)
        await settle()
    assert response.status_code == 201
    monkeypatch.undo()
    detail = (await client.get(f"/events/{event['id']}")).json()
    assert detail["seats_available"] == 1  # the booking and its seats are intact
    assert (await client.get("/bookings/me", headers=attendee.headers)).json()["total"] == 1
    assert (await _notes(client, attendee))["total"] == 0
    assert "Could not store" in caplog.text


async def test_rejected_actions_send_no_notifications(client, admin, make_event, make_user, book):
    event = await make_event(price="10.00")
    await client.post(
        "/coupons",
        json={"code": "ONCE", "discount_type": "percentage", "value": "10", "usage_limit": 1},
        headers=admin.headers,
    )
    first, second = await make_user(), await make_user()
    await book(first, event["id"], 1, coupon_code="ONCE")
    assert (await book(second, event["id"], 1, coupon_code="ONCE")).status_code == 409
    await settle()
    assert (await _notes(client, second))["total"] == 0
    assert email_tasks.outbox == []
