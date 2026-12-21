from app.models.enums import Role
from tests.conftest import settle


async def _join(client, actor, event_id, quantity=1):
    return await client.post(f"/events/{event_id}/waitlist", json={"quantity": quantity}, headers=actor.headers)


async def _full_event(make_event, book, make_user, capacity=1, **kwargs):
    event = await make_event(capacity=capacity, **kwargs)
    holder = await make_user()
    assert (await book(holder, event["id"], capacity)).status_code == 201
    return event, holder


async def test_can_only_join_when_full(client, make_event, make_user, book):
    event = await make_event(capacity=2)
    user = await make_user()
    refused = await _join(client, user, event["id"])
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "seats_available"
    await book(await make_user(), event["id"], 2)
    joined = await _join(client, user, event["id"])
    assert joined.status_code == 201
    assert (joined.json()["status"], joined.json()["position"], joined.json()["sequence"]) == ("waiting", 1, 1)


async def test_waitlist_rules(client, make_event, make_user, book, organizer, attendee):
    event, holder = await _full_event(make_event, book, make_user)
    assert (await _join(client, holder, event["id"])).status_code == 409  # already has a booking
    assert (await _join(client, attendee, event["id"])).status_code == 201
    duplicate = await _join(client, attendee, event["id"])
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "already_waitlisted"
    assert (await _join(client, organizer, event["id"])).status_code == 403
    assert (
        await client.post(f"/events/{event['id']}/waitlist", json={"quantity": 0}, headers=attendee.headers)
    ).status_code == 422
    assert (await _join(client, attendee, 99999)).status_code == 404
    draft = await make_event(publish=False)
    assert (await _join(client, attendee, draft["id"])).status_code == 404


async def test_queue_order_and_positions(client, make_event, make_user, book):
    event, _ = await _full_event(make_event, book, make_user)
    users = [await make_user() for _ in range(3)]
    for user in users:
        await _join(client, user, event["id"])
    for expected, user in enumerate(users, start=1):
        mine = (await client.get(f"/events/{event['id']}/waitlist/me", headers=user.headers)).json()
        assert (mine["position"], mine["sequence"]) == (expected, expected)


async def test_cancellation_promotes_first_in_line(client, make_event, make_user, book, pay):
    event, holder = await _full_event(make_event, book, make_user, price="20.00")
    first, second = await make_user(), await make_user()
    await _join(client, first, event["id"])
    await _join(client, second, event["id"])
    holder_ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]

    assert (await client.post(f"/bookings/{holder_ref}/cancel", headers=holder.headers)).status_code == 200

    entry = (await client.get(f"/events/{event['id']}/waitlist/me", headers=first.headers)).json()
    assert entry["status"] == "promoted" and entry["position"] is None and entry["booking_reference"]
    offered = (await client.get(f"/bookings/{entry['booking_reference']}", headers=first.headers)).json()
    assert (offered["status"], offered["source"], offered["total"]) == ("pending", "waitlist", "20.00")
    assert offered["expires_at"] is not None
    still_waiting = (await client.get(f"/events/{event['id']}/waitlist/me", headers=second.headers)).json()
    assert (still_waiting["status"], still_waiting["position"]) == ("waiting", 1)
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 0  # seat is held for the offer
    await settle()
    notes = (await client.get("/notifications", headers=first.headers)).json()["items"]
    assert notes[0]["type"] == "waitlist_promoted"
    assert (await pay(first, offered["reference"])).status_code == 201


async def test_unpaid_offer_expires_and_passes_to_next(client, make_event, make_user, book, frozen_clock):
    event, holder = await _full_event(make_event, book, make_user, price="20.00")
    first, second = await make_user(), await make_user()
    await _join(client, first, event["id"])
    await _join(client, second, event["id"])
    ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]
    await client.post(f"/bookings/{ref}/cancel", headers=holder.headers)
    offered = (await client.get(f"/events/{event['id']}/waitlist/me", headers=first.headers)).json()[
        "booking_reference"
    ]

    frozen_clock.advance(minutes=16)
    from app.tasks.expiry import sweep_once

    assert await sweep_once() == 1
    lapsed = (await client.get(f"/events/{event['id']}/waitlist/me", headers=first.refresh().headers)).json()
    assert lapsed["status"] == "expired"
    assert (await client.get(f"/bookings/{offered}", headers=first.headers)).json()["cancel_reason"] == "expired"
    passed = (await client.get(f"/events/{event['id']}/waitlist/me", headers=second.refresh().headers)).json()
    assert passed["status"] == "promoted"


async def test_free_event_promotion_confirms_directly(client, make_event, make_user, book):
    event, holder = await _full_event(make_event, book, make_user, price="0.00")
    waiting = await make_user()
    await _join(client, waiting, event["id"])
    ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]
    await client.post(f"/bookings/{ref}/cancel", headers=holder.headers)
    entry = (await client.get(f"/events/{event['id']}/waitlist/me", headers=waiting.headers)).json()
    booking = (await client.get(f"/bookings/{entry['booking_reference']}", headers=waiting.headers)).json()
    assert (booking["status"], booking["payment_status"]) == ("confirmed", "not_required")


async def test_strict_fifo_a_large_party_is_not_skipped(client, make_event, make_user, book):
    event, holder = await _full_event(make_event, book, make_user, capacity=3, price="0.00")
    big, small = await make_user(), await make_user()
    await _join(client, big, event["id"], 3)
    await _join(client, small, event["id"], 1)
    ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]
    # Release only part of the capacity: holder had 3 seats, so cancelling frees all 3 -> big fits first.
    await client.post(f"/bookings/{ref}/cancel", headers=holder.headers)
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=big.headers)).json()["status"] == "promoted"
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=small.headers)).json()["status"] == "waiting"


async def test_small_release_does_not_serve_later_small_entries_past_a_big_one(client, make_event, make_user, book):
    event = await make_event(capacity=4, price="0.00")
    a, b = await make_user(), await make_user()
    await book(a, event["id"], 2)
    await book(b, event["id"], 2)
    big, small = await make_user(), await make_user()
    await _join(client, big, event["id"], 3)
    await _join(client, small, event["id"], 1)
    ref = (await client.get("/bookings/me", headers=a.headers)).json()["items"][0]["reference"]
    await client.post(f"/bookings/{ref}/cancel", headers=a.headers)  # frees 2: not enough for the big party
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=big.headers)).json()["status"] == "waiting"
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=small.headers)).json()["status"] == "waiting"
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 2


async def test_capacity_increase_promotes(client, organizer, make_event, make_user, book):
    event, _ = await _full_event(make_event, book, make_user, price="0.00")
    waiting = await make_user()
    await _join(client, waiting, event["id"])
    await client.patch(f"/events/{event['id']}", json={"capacity": 2}, headers=organizer.headers)
    entry = (await client.get(f"/events/{event['id']}/waitlist/me", headers=waiting.headers)).json()
    assert entry["status"] == "promoted"


async def test_leaving_the_waitlist(client, make_event, make_user, book):
    event, holder = await _full_event(make_event, book, make_user, price="0.00")
    first, second = await make_user(), await make_user()
    await _join(client, first, event["id"])
    await _join(client, second, event["id"])
    assert (await client.delete(f"/events/{event['id']}/waitlist", headers=first.headers)).status_code == 204
    assert (await client.delete(f"/events/{event['id']}/waitlist", headers=first.headers)).status_code == 404
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=second.headers)).json()["position"] == 1
    ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]
    await client.post(f"/bookings/{ref}/cancel", headers=holder.headers)
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=first.headers)).json()["status"] == "left"
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=second.headers)).json()[
        "status"
    ] == "promoted"


async def test_booking_directly_supersedes_waitlist_spot(client, make_event, make_user, book):
    event, holder = await _full_event(make_event, book, make_user, capacity=2, price="0.00")
    user = await make_user()
    await _join(client, user, event["id"], 2)
    ref = (await client.get("/bookings/me", headers=holder.headers)).json()["items"][0]["reference"]
    # While the entry waits, seats open (and get offered to the user via promotion).
    await client.post(f"/bookings/{ref}/cancel", headers=holder.headers)
    entry = (await client.get(f"/events/{event['id']}/waitlist/me", headers=user.headers)).json()
    assert entry["status"] == "promoted"
    # They cannot also book directly: the promoted booking is already active.
    assert (await book(user, event["id"], 1)).status_code == 409


async def test_event_cancellation_closes_the_waitlist(client, organizer, make_event, make_user, book):
    event, _ = await _full_event(make_event, book, make_user)
    waiting = await make_user()
    await _join(client, waiting, event["id"])
    await client.post(f"/events/{event['id']}/cancel", headers=organizer.headers)
    assert (await client.get(f"/events/{event['id']}/waitlist/me", headers=waiting.headers)).json()[
        "status"
    ] == "expired"
    refused = await _join(client, await make_user(Role.attendee), event["id"])
    assert refused.status_code == 409


async def test_organizer_sees_the_waitlist(client, organizer, make_event, make_user, book):
    event, _ = await _full_event(make_event, book, make_user)
    for _ in range(2):
        await _join(client, await make_user(), event["id"])
    listing = (await client.get(f"/events/{event['id']}/waitlist", headers=organizer.headers)).json()
    assert listing["total"] == 2 and [e["sequence"] for e in listing["items"]] == [1, 2]
