import pytest

from app.models.enums import Role


async def _attend(client, owner, event, buyer, book, pay, frozen_clock, *, advance_days=10):
    ref = (await book(buyer, event["id"])).json()["reference"]
    await pay(buyer, ref)
    return ref


async def _review(client, actor, event_id, rating=5, comment="Great"):
    return await client.post(
        f"/events/{event_id}/reviews", json={"rating": rating, "comment": comment}, headers=actor.headers
    )


async def _finish_event(client, owner, event_id, refs, frozen_clock, actors):
    """Move time past the end of the event and check the given bookings in."""
    frozen_clock.advance(days=10, hours=3, minutes=1)
    owner.refresh()
    for actor in actors:
        actor.refresh()
    for ref in refs:
        assert (await client.post(f"/bookings/{ref}/attend", headers=owner.headers)).status_code == 200


async def test_review_eligibility(client, organizer, make_event, make_user, book, pay, frozen_clock):
    event = await make_event(price="10.00")
    attended, no_show, stranger = await make_user(), await make_user(), await make_user()
    attended_ref = await _attend(client, organizer, event, attended, book, pay, frozen_clock)
    await book(no_show, event["id"])  # booked, never checked in

    # Event has not ended: nobody may review yet.
    early = await _review(client, attended, event["id"])
    assert early.status_code == 403 and early.json()["error"]["code"] == "not_eligible_to_review"

    frozen_clock.advance(days=10, minutes=1)  # started, still running
    organizer.refresh()
    attended.refresh()
    await client.post(f"/bookings/{attended_ref}/attend", headers=organizer.headers)
    assert (await _review(client, attended, event["id"])).status_code == 403  # not over yet

    frozen_clock.advance(hours=3)
    for actor in (attended, no_show, stranger, organizer):
        actor.refresh()
    assert (await _review(client, no_show, event["id"])).status_code == 403
    assert (await _review(client, stranger, event["id"])).status_code == 403
    assert (await _review(client, organizer, event["id"])).status_code == 403
    created = await _review(client, attended, event["id"], 4, "Good")
    assert created.status_code == 201
    assert (created.json()["rating"], created.json()["status"], created.json()["attendee_id"]) == (
        4,
        "visible",
        attended.user_id,
    )


async def test_one_review_per_attendee_with_update(client, organizer, make_event, make_user, book, pay, frozen_clock):
    event = await make_event(price="10.00")
    buyer = await make_user()
    ref = await _attend(client, organizer, event, buyer, book, pay, frozen_clock)
    await _finish_event(client, organizer, event["id"], [ref], frozen_clock, [buyer])
    assert (await _review(client, buyer, event["id"], 3, "OK")).status_code == 201
    duplicate = await _review(client, buyer, event["id"], 5, "Again")
    assert duplicate.status_code == 409 and duplicate.json()["error"]["code"] == "review_exists"
    updated = await client.put(f"/events/{event['id']}/reviews/me", json={"rating": 5}, headers=buyer.headers)
    assert updated.status_code == 200 and (updated.json()["rating"], updated.json()["comment"]) == (5, "OK")
    cleared = await client.put(f"/events/{event['id']}/reviews/me", json={"comment": None}, headers=buyer.headers)
    assert cleared.json()["comment"] is None
    listing = (await client.get(f"/events/{event['id']}/reviews")).json()
    assert listing["total"] == 1 and listing["items"][0]["rating"] == 5


async def test_review_validation_and_update_without_review(
    client, organizer, make_event, make_user, book, pay, frozen_clock
):
    event = await make_event(price="10.00")
    buyer = await make_user()
    ref = await _attend(client, organizer, event, buyer, book, pay, frozen_clock)
    await _finish_event(client, organizer, event["id"], [ref], frozen_clock, [buyer])
    for body in (
        {"rating": 0},
        {"rating": 6},
        {"rating": "five"},
        {"rating": 3, "comment": "x" * 2001},
        {},
        {"rating": 3, "attendee_id": 9},
    ):
        response = await client.post(f"/events/{event['id']}/reviews", json=body, headers=buyer.headers)
        assert response.status_code == 422, body
    missing = await client.put(f"/events/{event['id']}/reviews/me", json={"rating": 2}, headers=buyer.headers)
    assert missing.status_code == 404
    assert (await client.put(f"/events/{event['id']}/reviews/me", json={}, headers=buyer.headers)).status_code == 422
    assert (
        await client.put(f"/events/{event['id']}/reviews/me", json={"rating": None}, headers=buyer.headers)
    ).status_code == 422


async def test_average_rating_count_and_moderation(
    client, admin, organizer, make_event, make_user, book, pay, frozen_clock
):
    event = await make_event(price="10.00", capacity=5)
    buyers = [await make_user() for _ in range(3)]
    refs = [await _attend(client, organizer, event, b, book, pay, frozen_clock) for b in buyers]
    empty = (await client.get(f"/events/{event['id']}/reviews")).json()
    assert (empty["average_rating"], empty["review_count"], empty["total"]) == (None, 0, 0)
    await _finish_event(client, organizer, event["id"], refs, frozen_clock, buyers)
    ids = []
    for buyer, rating in zip(buyers, (5, 4, 1), strict=True):
        ids.append((await _review(client, buyer, event["id"], rating)).json()["id"])
    summary = (await client.get(f"/events/{event['id']}/reviews")).json()
    assert (summary["average_rating"], summary["review_count"]) == (3.33, 3)
    assert (await client.get(f"/events/{event['id']}")).json()["average_rating"] == 3.33

    admin.refresh()
    hidden = await client.patch(f"/admin/reviews/{ids[2]}", json={"status": "hidden"}, headers=admin.headers)
    assert hidden.status_code == 200 and hidden.json()["status"] == "hidden"
    summary = (await client.get(f"/events/{event['id']}/reviews")).json()
    assert (summary["average_rating"], summary["review_count"], summary["total"]) == (4.5, 2, 2)
    assert ids[2] not in [r["id"] for r in summary["items"]]
    assert (await client.get("/admin/reviews?status=hidden", headers=admin.headers)).json()["total"] == 1
    restored = await client.patch(f"/admin/reviews/{ids[2]}", json={"status": "visible"}, headers=admin.headers)
    assert restored.json()["status"] == "visible"
    assert (await client.get(f"/events/{event['id']}/reviews")).json()["review_count"] == 3
    assert (
        await client.patch(f"/admin/reviews/{ids[0]}", json={"status": "hidden"}, headers=buyers[0].headers)
    ).status_code == 403
    assert (
        await client.patch("/admin/reviews/9999", json={"status": "hidden"}, headers=admin.headers)
    ).status_code == 404
    assert (
        await client.patch(f"/admin/reviews/{ids[0]}", json={"status": "deleted"}, headers=admin.headers)
    ).status_code == 422
    audit = (await client.get("/admin/audit-logs?action=review.moderate", headers=admin.headers)).json()
    assert audit["total"] == 2


async def test_completed_event_also_allows_reviews_and_draft_is_hidden(
    client, organizer, make_event, make_user, book, pay, frozen_clock
):
    event = await make_event(price="10.00")
    draft = await make_event(publish=False)  # created before the clock moves on
    buyer = await make_user()
    ref = await _attend(client, organizer, event, buyer, book, pay, frozen_clock)
    await _finish_event(client, organizer, event["id"], [ref], frozen_clock, [buyer])
    assert (await client.post(f"/events/{event['id']}/complete", headers=organizer.headers)).status_code == 200
    assert (await _review(client, buyer, event["id"])).status_code == 201
    assert (await client.get(f"/events/{draft['id']}/reviews")).status_code == 404
    assert (await _review(client, buyer, draft["id"])).status_code == 404
    assert (await _review(client, buyer, 9999)).status_code == 404
    assert (await client.get("/events/9999/reviews")).status_code == 404


@pytest.mark.parametrize("role", [Role.organizer, Role.admin])
async def test_only_attendees_write_reviews(client, make_user, make_event, role):
    event = await make_event()
    actor = await make_user(role)
    assert (await _review(client, actor, event["id"])).status_code == 403
