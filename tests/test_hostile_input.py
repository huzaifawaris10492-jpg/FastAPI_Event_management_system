"""Extreme and malformed input must produce a clean 4xx, never a 500 and never a state change."""

import json

import pytest

from tests.conftest import event_payload

HUGE = 10**30


@pytest.mark.parametrize(
    "path",
    [
        f"/events/{HUGE}",
        f"/events/{HUGE}/reviews",
        f"/events/{HUGE}/waitlist/me",
        f"/notifications/{HUGE}/read",
        f"/admin/users/{HUGE}",
        f"/coupons/{HUGE}",
        "/events/2147483648",
        "/events/-1",
        "/events/0",
        "/events/1e3",
        "/events/abc",
        f"/bookings/{'x' * 500}",
        "/bookings/%00",
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST", "PATCH", "PUT", "DELETE"])
async def test_odd_path_values_never_crash(client, admin, path, method):
    response = await client.request(method, path, headers=admin.headers, json=None if method == "GET" else {})
    assert response.status_code < 500, response.text
    assert response.json()["error"]["code"]


async def test_booking_body_with_nan_literal(client, attendee, make_event):
    event = await make_event()
    response = await client.post(
        f"/events/{event['id']}/bookings",
        content=b'{"quantity": NaN}',
        headers={**attendee.headers, "Content-Type": "application/json"},
    )
    assert response.status_code == 422


@pytest.mark.parametrize(
    "body",
    [None, [], "text", 5, {"quantity": HUGE}, {"quantity": True}],
)
async def test_booking_bodies(client, attendee, make_event, body):
    event = await make_event()
    response = await client.post(f"/events/{event['id']}/bookings", json=body, headers=attendee.headers)
    assert response.status_code == 422, response.text
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 10


@pytest.mark.parametrize("price", ["NaN", "Infinity", "-Infinity", "1e400", "1000000.01", 1e30, True, [], {}])
async def test_price_values(client, organizer, category, price):
    response = await client.post("/events", json=event_payload(category, price=price), headers=organizer.headers)
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("category_id", [HUGE, 2147483648, 0, -1, "1; DROP TABLE events"])
async def test_ids_in_bodies(client, organizer, category, category_id):
    response = await client.post(
        "/events", json=event_payload(category, category_id=category_id), headers=organizer.headers
    )
    assert response.status_code == 422, response.text


@pytest.mark.parametrize(
    "query",
    [
        "q=" + "a" * 5000,
        "city=%00",
        f"page={HUGE}",
        "category=" + "x" * 500,
        "min_price=1e400",
        "start_from=0000-01-01",
        "start_from=9999-12-31T23:59:59",
        f"category_id={HUGE}",
    ],
)
async def test_listing_queries(client, query):
    assert (await client.get(f"/events?{query}")).status_code < 500


async def test_bad_json_and_oversized_fields(client, organizer, category):
    for content in (b"\xff\xfe", b"{bad", b""):
        response = await client.post("/auth/login", content=content, headers={"Content-Type": "application/json"})
        assert response.status_code == 422
    huge_name = {"name": "x" * 10_000, "email": "a@example.com", "password": "Passw0rd!x"}
    assert (await client.post("/auth/register", json=huge_name)).status_code == 422
    blank = await client.post("/events", json=event_payload(category, title="   "), headers=organizer.headers)
    assert blank.status_code == 422


async def test_far_future_dates_do_not_crash(client, organizer, category):
    payload = event_payload(
        category,
        start_at="9999-12-31T23:59:59Z",
        end_at="9999-12-31T23:59:59.5Z",
        registration_deadline="9999-12-31T00:00:00Z",
    )
    assert (await client.post("/events", json=payload, headers=organizer.headers)).status_code < 500


async def test_unknown_booking_reference_is_404_every_time(client, attendee):
    for _ in range(2):
        assert (await client.get("/bookings/bk-lowercase", headers=attendee.headers)).status_code == 404
        assert (await client.post("/bookings/bk-lowercase/cancel", headers=attendee.headers)).status_code == 404


@pytest.mark.parametrize(
    ("model_path", "payload"),
    [
        ("app.schemas.booking.BookingCreate", {"quantity": True}),
        ("app.schemas.booking.WaitlistJoin", {"quantity": True}),
        ("app.schemas.review.ReviewCreate", {"rating": True}),
        ("app.schemas.coupon.CouponValidateIn", {"event_id": 1, "quantity": True}),
    ],
)
def test_json_booleans_are_not_accepted_as_integers(model_path, payload):
    import importlib

    from pydantic import ValidationError

    module, name = model_path.rsplit(".", 1)
    with pytest.raises(ValidationError):
        getattr(importlib.import_module(module), name).model_validate(payload)


@pytest.mark.parametrize("bad", ["a\x00b", "a\x1bb", "a\ud800b"])
async def test_control_characters_in_bodies_are_422(client, attendee, make_event, bad):
    event = await make_event()
    register = {"name": bad, "email": "nul@example.com", "password": "Passw0rd!x"}
    requests = [
        ("POST", "/auth/register", register, {}),
        ("PATCH", "/users/me", {"name": bad}, attendee.headers),
        ("POST", f"/events/{event['id']}/bookings", {"quantity": 1, "coupon_code": bad}, attendee.headers),
    ]
    for method, path, body, headers in requests:
        # json.dumps escapes the character, so it reaches the app the way a real client would send it.
        response = await client.request(
            method, path, content=json.dumps(body), headers={**headers, "Content-Type": "application/json"}
        )
        assert response.status_code == 422, (path, response.text)


async def test_control_characters_in_query_and_form_are_422(client):
    assert (await client.get("/events?q=%00")).status_code == 422
    form = {"username": "a\x00@example.com", "password": "Passw0rd!x"}
    assert (await client.post("/auth/token", data=form)).status_code == 422


async def test_unencodable_unknown_key_is_422(client):
    response = await client.post("/auth/login", content=b'{"\\ud800": 1}', headers={"Content-Type": "application/json"})
    assert response.status_code == 422


async def test_multiline_text_is_still_allowed(client, organizer, category):
    payload = event_payload(category, description="line one\nline two\ttabbed")
    assert (await client.post("/events", json=payload, headers=organizer.headers)).status_code == 201
