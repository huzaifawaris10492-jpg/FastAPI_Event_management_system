from sqlalchemy import func, select

from app.database import session as db_session
from app.models import Payment
from tests.conftest import settle


async def _payment_count():
    async with db_session.get_sessionmaker()() as session:
        return (await session.execute(select(func.count()).select_from(Payment))).scalar_one()


async def test_successful_payment_confirms_booking(client, make_event, attendee, book, pay):
    event = await make_event(price="30.00", capacity=5)
    booking = (await book(attendee, event["id"], 2)).json()
    response = await pay(attendee, booking["reference"])
    assert response.status_code == 201
    payment = response.json()
    assert payment["status"] == "successful" and payment["amount"] == "60.00"
    assert payment["booking_reference"] == booking["reference"] and payment["transaction_ref"].startswith("TX-")
    assert payment["failure_reason"] is None
    confirmed = (await client.get(f"/bookings/{booking['reference']}", headers=attendee.headers)).json()
    assert (confirmed["status"], confirmed["payment_status"], confirmed["expires_at"]) == ("confirmed", "paid", None)
    assert confirmed["confirmed_at"] is not None
    await settle()
    kinds = {n["type"] for n in (await client.get("/notifications", headers=attendee.headers)).json()["items"]}
    assert kinds == {"payment_successful", "booking_confirmed"}


async def test_failed_payment_releases_seats(client, make_event, attendee, book, pay):
    event = await make_event(price="30.00", capacity=2)
    ref = (await book(attendee, event["id"], 2)).json()["reference"]
    failed = await pay(attendee, ref, "tok_declined")
    assert failed.status_code == 201
    assert failed.json()["status"] == "failed" and failed.json()["failure_reason"] == "card_declined"
    booking = (await client.get(f"/bookings/{ref}", headers=attendee.headers)).json()
    assert (booking["status"], booking["payment_status"], booking["cancel_reason"]) == (
        "cancelled",
        "failed",
        "payment_failed",
    )
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 2
    await settle()
    kinds = {n["type"] for n in (await client.get("/notifications", headers=attendee.headers)).json()["items"]}
    assert kinds == {"payment_failed"}
    # The attendee may try again with a new booking.
    retry = await book(attendee, event["id"], 2)
    assert retry.status_code == 201
    insufficient = await pay(attendee, retry.json()["reference"], "tok_insufficient_funds")
    assert insufficient.json()["failure_reason"] == "insufficient_funds"


async def test_repeating_a_successful_payment_is_idempotent(client, make_event, attendee, book, pay):
    event = await make_event(price="30.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    first = await pay(attendee, ref)
    second = await pay(attendee, ref)
    third = await pay(attendee, ref, "tok_declined")  # even a different token cannot re-charge
    assert (first.status_code, second.status_code, third.status_code) == (201, 200, 200)
    assert first.json()["id"] == second.json()["id"] == third.json()["id"]
    assert await _payment_count() == 1
    assert (await client.get(f"/bookings/{ref}", headers=attendee.headers)).json()["status"] == "confirmed"


async def test_payment_idempotency_key_replays_failures_too(client, make_event, attendee, book, pay):
    event = await make_event(price="30.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    headers = {"Idempotency-Key": "pay-0001-abcdef"}
    first = await pay(attendee, ref, "tok_declined", **headers)
    again = await pay(attendee, ref, "tok_declined", **headers)
    assert (first.status_code, again.status_code) == (201, 200)
    assert first.json()["id"] == again.json()["id"]
    assert await _payment_count() == 1


async def test_payment_authorization_and_state_rules(client, make_event, make_user, attendee, book, pay):
    event = await make_event(price="30.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    stranger = await make_user()
    assert (await pay(stranger, ref)).status_code == 404
    assert (await pay(attendee, "BK-NOPE")).status_code == 404
    await client.post(f"/bookings/{ref}/cancel", headers=attendee.headers)
    refused = await pay(attendee, ref)
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "booking_not_payable"
    assert await _payment_count() == 0


async def test_payment_rejects_real_card_data_and_unknown_tokens(client, make_event, attendee, book):
    event = await make_event(price="30.00")
    ref = (await book(attendee, event["id"])).json()["reference"]
    for body in (
        {"payment_token": "4242424242424242"},
        {"payment_token": "tok_unknown"},
        {"card_number": "4242424242424242", "payment_token": "tok_success"},
        {},
    ):
        response = await client.post(f"/bookings/{ref}/payments", json=body, headers=attendee.headers)
        assert response.status_code == 422
        assert "4242" not in response.text
    assert await _payment_count() == 0


async def test_payment_history_is_private_and_paginated(client, make_event, make_user, book, pay):
    event = await make_event(price="5.00", capacity=5)
    buyer, other = await make_user(), await make_user()
    ref = (await book(buyer, event["id"])).json()["reference"]
    await pay(buyer, ref)
    assert (await client.get("/payments/me", headers=buyer.headers)).json()["total"] == 1
    assert (await client.get("/payments/me", headers=other.headers)).json()["total"] == 0
    assert (await client.get("/payments/me?page_size=0", headers=buyer.headers)).status_code == 422
