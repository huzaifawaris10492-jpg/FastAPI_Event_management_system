"""Capacity, coupon and payment correctness under simultaneous requests."""

import asyncio
from collections import Counter

from sqlalchemy import func, select

from app.database import session as db_session
from app.models import Booking, Coupon, Event, Payment
from app.models.enums import ACTIVE_BOOKING_STATUSES, PaymentStatus


async def _snapshot(event_id: int) -> dict:
    """Read the ground truth straight from the database."""
    async with db_session.get_sessionmaker()() as session:
        event = (await session.execute(select(Event).where(Event.id == event_id))).scalar_one()
        booked = (
            await session.execute(
                select(func.coalesce(func.sum(Booking.quantity), 0)).where(
                    Booking.event_id == event_id, Booking.status.in_(ACTIVE_BOOKING_STATUSES)
                )
            )
        ).scalar_one()
        return {"seats_taken": event.seats_taken, "capacity": event.capacity, "booked": int(booked)}


def _statuses(responses) -> Counter:
    return Counter(r.status_code for r in responses)


async def test_last_seats_are_never_oversold(client, make_event, make_user, book):
    event = await make_event(capacity=3, price="10.00")
    users = [await make_user() for _ in range(12)]
    responses = await asyncio.gather(*(book(user, event["id"], 1) for user in users))
    assert _statuses(responses) == {201: 3, 409: 9}
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {"insufficient_capacity"}
    snap = await _snapshot(event["id"])
    assert snap == {"seats_taken": 3, "capacity": 3, "booked": 3}
    assert (await client.get(f"/events/{event['id']}")).json()["sold_out"] is True


async def test_mixed_quantities_keep_the_invariant(client, make_event, make_user, book):
    event = await make_event(capacity=5, price="10.00")
    users = [await make_user() for _ in range(9)]
    quantities = [2, 2, 2, 1, 3, 1, 2, 1, 3]
    responses = await asyncio.gather(*(book(u, event["id"], q) for u, q in zip(users, quantities, strict=True)))
    snap = await _snapshot(event["id"])
    won = sum(q for r, q in zip(responses, quantities, strict=True) if r.status_code == 201)
    assert snap["seats_taken"] == snap["booked"] == won <= snap["capacity"]
    assert set(_statuses(responses)) <= {201, 409}


async def test_same_user_double_submit_books_once(client, make_event, attendee, book):
    event = await make_event(capacity=10, price="10.00")
    responses = await asyncio.gather(*(book(attendee, event["id"], 2) for _ in range(6)))
    assert _statuses(responses) == {201: 1, 409: 5}
    snap = await _snapshot(event["id"])
    assert snap["seats_taken"] == snap["booked"] == 2  # rejected duplicates released their seats


async def test_same_idempotency_key_in_parallel_creates_one_booking(client, make_event, attendee, book):
    event = await make_event(capacity=10, price="10.00")
    headers = {"Idempotency-Key": "parallel-key-001"}
    responses = await asyncio.gather(*(book(attendee, event["id"], 2, headers=headers) for _ in range(6)))
    assert set(_statuses(responses)) <= {200, 201} and _statuses(responses)[201] >= 1
    assert len({r.json()["reference"] for r in responses}) == 1
    snap = await _snapshot(event["id"])
    assert snap["seats_taken"] == snap["booked"] == 2


async def test_parallel_payments_confirm_once(client, make_event, attendee, book, pay):
    event = await make_event(capacity=3, price="10.00")
    ref = (await book(attendee, event["id"], 2)).json()["reference"]
    responses = await asyncio.gather(*(pay(attendee, ref) for _ in range(6)))
    assert set(_statuses(responses)) <= {200, 201}
    assert len({r.json()["id"] for r in responses}) == 1
    async with db_session.get_sessionmaker()() as session:
        payments = (await session.execute(select(Payment))).scalars().all()
        booking = (await session.execute(select(Booking))).scalar_one()
    assert [p.status for p in payments] == [PaymentStatus.successful]
    assert booking.status.value == "confirmed" and booking.payment_status.value == "paid"


async def test_parallel_cancellations_release_seats_once(client, make_event, make_user, attendee, book):
    event = await make_event(capacity=4, price="10.00")
    ref = (await book(attendee, event["id"], 3)).json()["reference"]
    other = await make_user()
    await book(other, event["id"], 1)
    responses = await asyncio.gather(
        *(client.post(f"/bookings/{ref}/cancel", headers=attendee.headers) for _ in range(6))
    )
    assert _statuses(responses) == {200: 1, 409: 5}
    snap = await _snapshot(event["id"])
    assert snap["seats_taken"] == snap["booked"] == 1


async def test_cancel_and_pay_race_never_leaves_paid_but_cancelled(client, make_event, attendee, book, pay):
    for _ in range(5):
        event = await make_event(capacity=2, price="10.00")
        ref = (await book(attendee, event["id"], 1)).json()["reference"]
        cancel, payment = await asyncio.gather(
            client.post(f"/bookings/{ref}/cancel", headers=attendee.headers), pay(attendee, ref)
        )
        booking = (await client.get(f"/bookings/{ref}", headers=attendee.headers)).json()
        valid = {("confirmed", "paid"), ("cancelled", "refunded"), ("cancelled", "unpaid")}
        assert (booking["status"], booking["payment_status"]) in valid, (cancel.text, payment.text)
        snap = await _snapshot(event["id"])
        assert snap["seats_taken"] == snap["booked"]
        # Money invariant: a refunded booking has a refunded payment, a paid one a successful payment.
        async with db_session.get_sessionmaker()() as session:
            statuses = [
                p.status.value
                for p in (await session.execute(select(Payment).where(Payment.booking_reference == ref))).scalars()
            ]
        expected = {"paid": ["successful"], "refunded": ["refunded"], "unpaid": []}[booking["payment_status"]]
        assert statuses == expected
        await client.post(f"/events/{event['id']}/cancel", headers=(await _owner(client, event)).headers)


async def _owner(client, event):
    from tests.conftest import Actor

    # Events are created by the `organizer` fixture, whose id is the event's organizer_id.
    return Actor(event["organizer_id"], "", {}).refresh()


async def test_coupon_usage_limit_holds_under_concurrency(client, admin, make_event, make_user, book):
    event = await make_event(capacity=20, price="50.00")
    created = await client.post(
        "/coupons",
        json={"code": "TWICE", "discount_type": "percentage", "value": "10", "usage_limit": 2},
        headers=admin.headers,
    )
    assert created.status_code == 201
    users = [await make_user() for _ in range(8)]
    responses = await asyncio.gather(*(book(u, event["id"], 1, coupon_code="TWICE") for u in users))
    assert _statuses(responses) == {201: 2, 409: 6}
    assert {r.json()["error"]["code"] for r in responses if r.status_code == 409} == {"coupon_exhausted"}
    async with db_session.get_sessionmaker()() as session:
        coupon = (await session.execute(select(Coupon))).scalar_one()
    assert coupon.used_count == 2
    snap = await _snapshot(event["id"])
    assert snap["seats_taken"] == snap["booked"] == 2  # the rejected attempts rolled back their seats


async def test_waitlist_promotion_under_parallel_cancellations(client, make_event, make_user, book):
    event = await make_event(capacity=3, price="0.00")
    holders = [await make_user() for _ in range(3)]
    refs = []
    for holder in holders:
        refs.append((await book(holder, event["id"], 1)).json()["reference"])
    waiting = [await make_user() for _ in range(5)]
    for user in waiting:
        assert (
            await client.post(f"/events/{event['id']}/waitlist", json={"quantity": 1}, headers=user.headers)
        ).status_code == 201
    await asyncio.gather(
        *(client.post(f"/bookings/{r}/cancel", headers=h.headers) for r, h in zip(refs, holders, strict=True))
    )
    snap = await _snapshot(event["id"])
    assert snap["seats_taken"] == snap["booked"] == 3  # exactly three promoted, never more
    statuses = Counter()
    for user in waiting:
        entry = (await client.get(f"/events/{event['id']}/waitlist/me", headers=user.headers)).json()
        statuses[entry["status"]] += 1
    assert statuses == {"promoted": 3, "waiting": 2}
    promoted_order = [
        (await client.get(f"/events/{event['id']}/waitlist/me", headers=u.headers)).json()["status"] for u in waiting
    ]
    assert promoted_order == ["promoted"] * 3 + ["waiting"] * 2  # strictly first-come, first-served


async def test_event_row_rejects_overselling_at_database_level(db, make_event, attendee):
    """Defence in depth: even a buggy writer cannot push seats_taken above capacity."""
    import pytest
    from sqlalchemy.exc import IntegrityError

    event = await make_event(capacity=2)
    async with db_session.get_sessionmaker()() as session:
        row = (await session.execute(select(Event).where(Event.id == event["id"]))).scalar_one()
        row.seats_taken = 3
        with pytest.raises(IntegrityError):
            await session.commit()
