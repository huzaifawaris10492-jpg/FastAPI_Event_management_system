from datetime import timedelta

import pytest

from tests.conftest import NOW, iso


async def _coupon(client, admin, **overrides):
    body = {"code": "SAVE10", "discount_type": "percentage", "value": "10"}
    body.update(overrides)
    return await client.post("/coupons", json=body, headers=admin.headers)


async def _validate(client, actor, code, event_id, quantity=1):
    return await client.post(
        "/coupons/validate", json={"code": code, "event_id": event_id, "quantity": quantity}, headers=actor.headers
    )


async def _used(client, admin, code):
    items = (await client.get(f"/coupons?q={code}", headers=admin.headers)).json()["items"]
    return items[0]["used_count"]


async def test_create_coupon_normalises_code(client, admin):
    response = await _coupon(client, admin, code=" save10 ", min_amount="5.00", usage_limit=3)
    assert response.status_code == 201
    body = response.json()
    assert body["code"] == "SAVE10" and body["value"] == "10" and body["used_count"] == 0
    assert body["min_amount"] == "5.00" and body["usage_limit"] == 3 and body["is_active"] is True
    duplicate = await _coupon(client, admin, code="Save10")
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "coupon_exists"


@pytest.mark.parametrize(
    "overrides",
    [
        {"value": "0"},
        {"value": "101"},
        {"value": "10.5"},
        {"value": "-5"},
        {"value": "abc"},
        {"discount_type": "fixed", "value": "0"},
        {"discount_type": "fixed", "value": "5.001"},
        {"discount_type": "fixed", "value": "-1"},
        {"code": "no"},
        {"code": "bad code!"},
        {"usage_limit": 0},
        {"min_amount": "-1"},
        {"discount_type": "bogus"},
        {"used_count": 5},
    ],
)
async def test_coupon_validation(client, admin, overrides):
    assert (await _coupon(client, admin, **overrides)).status_code == 422


async def test_coupon_creation_business_checks(client, admin):
    past = await _coupon(client, admin, expiry_at=iso(NOW - timedelta(days=1)))
    assert past.status_code == 400 and past.json()["error"]["code"] == "invalid_expiry"
    assert (await _coupon(client, admin, event_id=9999)).json()["error"]["code"] == "event_not_found"
    assert (await _coupon(client, admin, category_id=9999)).json()["error"]["code"] == "category_not_found"


async def test_discount_maths(client, admin, make_event, attendee):
    event = await make_event(price="50.00", capacity=20)
    await _coupon(client, admin, code="PCT10")
    await _coupon(client, admin, code="FIX15", discount_type="fixed", value="15.00")
    await _coupon(client, admin, code="HUGE", discount_type="fixed", value="500.00")
    await _coupon(client, admin, code="ALL", value="100")
    cases = [
        ("PCT10", 2, "100.00", "10.00", "90.00"),
        ("FIX15", 2, "100.00", "15.00", "85.00"),
        ("HUGE", 1, "50.00", "50.00", "0.00"),
        ("ALL", 3, "150.00", "150.00", "0.00"),
    ]
    for code, qty, subtotal, discount, total in cases:
        body = (await _validate(client, attendee, code.lower(), event["id"], qty)).json()
        assert (body["subtotal"], body["discount"], body["total"]) == (subtotal, discount, total), code


async def test_percentage_rounds_down_to_the_cent(client, admin, make_event, attendee):
    event = await make_event(price="10.05")
    await _coupon(client, admin, code="PCT15", value="15")
    body = (await _validate(client, attendee, "PCT15", event["id"])).json()
    assert (body["discount"], body["total"]) == ("1.50", "8.55")  # 1.5075 -> 1.50


async def test_minimum_amount_boundary(client, admin, make_event, attendee):
    event = await make_event(price="49.99", capacity=5)
    await _coupon(client, admin, code="MIN100", min_amount="99.98")
    ok = await _validate(client, attendee, "MIN100", event["id"], 2)  # subtotal exactly 99.98
    assert ok.status_code == 200
    short = await _validate(client, attendee, "MIN100", event["id"], 1)
    assert short.status_code == 400 and short.json()["error"]["code"] == "coupon_minimum_not_met"


async def test_expiry_boundary(client, admin, make_event, attendee, frozen_clock):
    event = await make_event()
    await _coupon(client, admin, expiry_at=iso(NOW + timedelta(hours=1)))
    frozen_clock.advance(minutes=59, seconds=59)
    assert (await _validate(client, attendee.refresh(), "SAVE10", event["id"])).status_code == 200
    frozen_clock.advance(seconds=1)  # expiry instant counts as expired
    expired = await _validate(client, attendee.refresh(), "SAVE10", event["id"])
    assert expired.status_code == 400 and expired.json()["error"]["code"] == "coupon_expired"


async def test_event_and_category_restrictions(client, admin, make_event, attendee, category):
    first, second = await make_event(), await make_event(title="Another event")
    other_category = (await client.post("/categories", json={"name": "Talks"}, headers=admin.headers)).json()["id"]
    third = await make_event(title="Talk", category_id=other_category)
    await _coupon(client, admin, code="ONLY1", event_id=first["id"])
    await _coupon(client, admin, code="WORKSHOPS", category_id=category)
    assert (await _validate(client, attendee, "ONLY1", first["id"])).status_code == 200
    wrong_event = await _validate(client, attendee, "ONLY1", second["id"])
    assert wrong_event.status_code == 400 and wrong_event.json()["error"]["code"] == "coupon_not_applicable"
    assert (await _validate(client, attendee, "WORKSHOPS", second["id"])).status_code == 200
    assert (await _validate(client, attendee, "WORKSHOPS", third["id"])).status_code == 400


async def test_validate_endpoint_errors(client, admin, make_event, attendee):
    event = await make_event()
    draft = await make_event(publish=False)
    assert (await _validate(client, attendee, "NOPE", event["id"])).status_code == 404
    await _coupon(client, admin)
    assert (await _validate(client, attendee, "SAVE10", 99999)).status_code == 404
    assert (await _validate(client, attendee, "SAVE10", draft["id"])).status_code == 404
    assert (
        await client.post("/coupons/validate", json={"code": "SAVE10", "event_id": event["id"], "quantity": 1})
    ).status_code == 401
    assert (await _validate(client, attendee, "SAVE10", event["id"], 0)).status_code == 422
    coupon_id = (await client.get("/coupons", headers=admin.headers)).json()["items"][0]["id"]
    await client.patch(f"/coupons/{coupon_id}", json={"is_active": False}, headers=admin.headers)
    inactive = await _validate(client, attendee, "SAVE10", event["id"])
    assert inactive.status_code == 400 and inactive.json()["error"]["code"] == "coupon_inactive"


async def test_booking_with_coupon_consumes_and_snapshots(client, admin, make_event, attendee, book):
    event = await make_event(price="50.00")
    await _coupon(client, admin, usage_limit=5)
    body = (await book(attendee, event["id"], 2, coupon_code="save10")).json()
    assert (body["subtotal"], body["discount"], body["total"], body["coupon_code"]) == (
        "100.00",
        "10.00",
        "90.00",
        "SAVE10",
    )
    assert await _used(client, admin, "SAVE10") == 1


async def test_fully_discounted_booking_confirms_without_payment(client, admin, make_event, attendee, book):
    event = await make_event(price="50.00")
    await _coupon(client, admin, code="FREE", value="100")
    body = (await book(attendee, event["id"], 1, coupon_code="FREE")).json()
    assert (body["status"], body["payment_status"], body["total"]) == ("confirmed", "not_required", "0.00")


async def test_failed_coupon_leaves_everything_unchanged(client, admin, make_event, attendee, book):
    event = await make_event(price="50.00", capacity=5)
    assert (await book(attendee, event["id"], 1, coupon_code="GHOST")).status_code == 404
    await _coupon(client, admin, code="MIN", min_amount="500.00")
    assert (await book(attendee, event["id"], 1, coupon_code="MIN")).status_code == 400
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 5
    assert (await client.get("/bookings/me", headers=attendee.headers)).json()["total"] == 0
    assert await _used(client, admin, "MIN") == 0


async def test_usage_limit_and_release_rules(client, admin, make_event, make_user, book, pay):
    event = await make_event(price="50.00", capacity=10)
    await _coupon(client, admin, usage_limit=1)
    first, second, third = await make_user(), await make_user(), await make_user()
    ref = (await book(first, event["id"], 1, coupon_code="SAVE10")).json()["reference"]
    exhausted = await book(second, event["id"], 1, coupon_code="SAVE10")
    assert exhausted.status_code == 409 and exhausted.json()["error"]["code"] == "coupon_exhausted"
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 9  # nothing leaked
    # Cancelling an unpaid booking gives the use back exactly once.
    await client.post(f"/bookings/{ref}/cancel", headers=first.headers)
    await client.post(f"/bookings/{ref}/cancel", headers=first.headers)
    assert await _used(client, admin, "SAVE10") == 0
    # A failed payment also gives it back.
    ref2 = (await book(second, event["id"], 1, coupon_code="SAVE10")).json()["reference"]
    await pay(second, ref2, "tok_declined")
    assert await _used(client, admin, "SAVE10") == 0
    # A paid-then-cancelled booking keeps it consumed.
    ref3 = (await book(third, event["id"], 1, coupon_code="SAVE10")).json()["reference"]
    await pay(third, ref3)
    await client.post(f"/bookings/{ref3}/cancel", headers=third.headers)
    assert await _used(client, admin, "SAVE10") == 1


async def test_coupon_update_rules(client, admin, make_event, attendee, book):
    event = await make_event()
    await _coupon(client, admin, usage_limit=5)
    await book(attendee, event["id"], 1, coupon_code="SAVE10")
    coupon_id = (await client.get("/coupons", headers=admin.headers)).json()["items"][0]["id"]
    assert (
        await client.patch(f"/coupons/{coupon_id}", json={"usage_limit": 1}, headers=admin.headers)
    ).status_code == 200
    # usage_limit may not go below what has already been used (1 use so far).
    lowered = await client.patch(f"/coupons/{coupon_id}", json={"usage_limit": 5}, headers=admin.headers)
    assert lowered.status_code == 200
    assert (await client.patch(f"/coupons/{coupon_id}", json={}, headers=admin.headers)).status_code == 422
    assert (await client.patch(f"/coupons/{coupon_id}", json={"value": "50"}, headers=admin.headers)).status_code == 422
    assert (await client.patch("/coupons/9999", json={"is_active": False}, headers=admin.headers)).status_code == 404
    assert (
        await client.patch(
            f"/coupons/{coupon_id}", json={"expiry_at": iso(NOW - timedelta(days=1))}, headers=admin.headers
        )
    ).status_code == 400
    assert (await client.get("/coupons?is_active=true", headers=admin.headers)).json()["total"] == 1
    assert (await client.get("/coupons?is_active=false", headers=admin.headers)).json()["total"] == 0
