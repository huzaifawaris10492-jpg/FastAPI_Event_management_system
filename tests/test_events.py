from datetime import timedelta

import pytest

from tests.conftest import NOW, event_payload, iso


async def _create(client, organizer, category, **overrides):
    return await client.post("/events", json=event_payload(category, **overrides), headers=organizer.headers)


async def test_create_event_starts_as_draft_and_is_not_listed(client, organizer, category):
    response = await _create(client, organizer, category)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "draft" and body["seats_available"] == 10 and body["sold_out"] is False
    assert body["price"] == "50.00" and body["organizer_id"] == organizer.user_id
    assert (await client.get("/events")).json()["total"] == 0


@pytest.mark.parametrize(
    "overrides",
    [
        {"title": "ab"},
        {"capacity": 0},
        {"capacity": -5},
        {"capacity": 100_001},
        {"price": "-1.00"},
        {"price": "10.999"},
        {"price": "abc"},
        {"end_at": iso(NOW + timedelta(days=10))},  # end == start
        {"end_at": iso(NOW + timedelta(days=9))},  # end before start
        {"registration_deadline": iso(NOW + timedelta(days=11))},  # after start
        {"start_at": "2030-06-11T12:00:00"},  # naive datetime
        {"venue": None},  # in-person needs venue
        {"city": None},
        {"is_online": True},  # online needs a URL
        {"banner_url": "javascript:alert(1)"},
        {"status": "published"},  # unknown field
        {"organizer_id": 1},
    ],
)
async def test_create_event_validation(client, organizer, category, overrides):
    response = await _create(client, organizer, category, **overrides)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["code"] == "validation_error"


async def test_event_in_the_past_and_unknown_category(client, organizer, category):
    past = await _create(
        client,
        organizer,
        category,
        start_at=iso(NOW - timedelta(days=1)),
        end_at=iso(NOW + timedelta(hours=1)),
        registration_deadline=iso(NOW - timedelta(days=2)),
    )
    assert past.status_code == 400 and past.json()["error"]["code"] == "event_in_past"
    missing = await _create(client, organizer, 9999)
    assert missing.status_code == 400 and missing.json()["error"]["code"] == "category_not_found"


async def test_online_event_needs_only_url(client, organizer, category):
    response = await _create(
        client, organizer, category, is_online=True, venue=None, city=None, online_url="https://meet.example.com/x"
    )
    assert response.status_code == 201 and response.json()["online_url"] == "https://meet.example.com/x"


async def test_publish_lifecycle(client, organizer, category):
    event = (await _create(client, organizer, category)).json()
    published = await client.post(f"/events/{event['id']}/publish", headers=organizer.headers)
    assert published.status_code == 200
    assert published.json()["status"] == "published" and published.json()["published_at"] is not None
    again = await client.post(f"/events/{event['id']}/publish", headers=organizer.headers)
    assert again.status_code == 409 and again.json()["error"]["code"] == "invalid_event_state"
    assert (await client.get("/events")).json()["total"] == 1


async def test_cancelled_event_leaves_public_listing_and_cannot_be_edited(client, organizer, make_event):
    event = await make_event()
    cancelled = await client.post(f"/events/{event['id']}/cancel", headers=organizer.headers)
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancelled"
    assert (await client.get("/events")).json()["total"] == 0
    assert (await client.post(f"/events/{event['id']}/cancel", headers=organizer.headers)).status_code == 409
    edit = await client.patch(f"/events/{event['id']}", json={"title": "Edited"}, headers=organizer.headers)
    assert edit.status_code == 409 and edit.json()["error"]["code"] == "event_not_editable"
    assert (await client.post(f"/events/{event['id']}/publish", headers=organizer.headers)).status_code == 409


async def test_update_event_rules(client, organizer, make_event, book, attendee):
    event = await make_event(capacity=5)
    eid = event["id"]
    ok = await client.patch(f"/events/{eid}", json={"title": "Renamed", "price": "40.00"}, headers=organizer.headers)
    assert ok.status_code == 200 and ok.json()["price"] == "40.00"
    # Cross-field rules are re-checked on the merged event.
    bad = await client.patch(
        f"/events/{eid}", json={"registration_deadline": iso(NOW + timedelta(days=30))}, headers=organizer.headers
    )
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "invalid_event"
    assert (await client.patch(f"/events/{eid}", json={"capacity": 0}, headers=organizer.headers)).status_code == 422
    assert (await client.patch(f"/events/{eid}", json={"title": None}, headers=organizer.headers)).status_code == 422

    assert (await book(attendee, eid, 3)).status_code == 201
    low = await client.patch(f"/events/{eid}", json={"capacity": 2}, headers=organizer.headers)
    assert low.status_code == 409 and low.json()["error"]["code"] == "capacity_below_booked_seats"
    exact = await client.patch(f"/events/{eid}", json={"capacity": 3}, headers=organizer.headers)
    assert exact.status_code == 200 and exact.json()["sold_out"] is True
    locked = await client.patch(f"/events/{eid}", json={"price": "10.00"}, headers=organizer.headers)
    assert locked.status_code == 409 and locked.json()["error"]["code"] == "price_locked"
    same_price = await client.patch(f"/events/{eid}", json={"price": "40.00"}, headers=organizer.headers)
    assert same_price.status_code == 200
    assert (await client.get(f"/events/{eid}")).json()["capacity"] == 3


async def test_complete_requires_event_to_have_ended(client, organizer, make_event, frozen_clock):
    event = await make_event()
    early = await client.post(f"/events/{event['id']}/complete", headers=organizer.headers)
    assert early.status_code == 409 and early.json()["error"]["code"] == "event_not_ended"
    frozen_clock.advance(days=11)
    done = await client.post(f"/events/{event['id']}/complete", headers=organizer.refresh().headers)
    assert done.status_code == 200 and done.json()["status"] == "completed"


async def test_announcements(client, organizer, make_event, attendee, book):
    event = await make_event(price="0.00")
    await book(attendee, event["id"])
    posted = await client.post(
        f"/events/{event['id']}/announcements",
        json={"title": "Venue change", "body": "Room 2"},
        headers=organizer.headers,
    )
    assert posted.status_code == 201
    listing = await client.get(f"/events/{event['id']}/announcements")
    assert listing.json()["total"] == 1 and listing.json()["items"][0]["title"] == "Venue change"
    from tests.conftest import settle

    await settle()
    notes = (await client.get("/notifications", headers=attendee.headers)).json()["items"]
    assert {n["type"] for n in notes} == {"booking_confirmed", "announcement"}
    draft = await make_event(publish=False)
    refused = await client.post(
        f"/events/{draft['id']}/announcements", json={"title": "Nope", "body": "x"}, headers=organizer.headers
    )
    assert refused.status_code == 409


async def test_cancelling_event_cancels_and_refunds_bookings(client, organizer, make_event, make_user, book, pay):
    event = await make_event(capacity=5)
    paid_user, unpaid_user = await make_user(), await make_user()
    paid_ref = (await book(paid_user, event["id"])).json()["reference"]
    await pay(paid_user, paid_ref)
    unpaid_ref = (await book(unpaid_user, event["id"], 2)).json()["reference"]

    assert (await client.post(f"/events/{event['id']}/cancel", headers=organizer.headers)).status_code == 200
    paid = (await client.get(f"/bookings/{paid_ref}", headers=paid_user.headers)).json()
    unpaid = (await client.get(f"/bookings/{unpaid_ref}", headers=unpaid_user.headers)).json()
    assert (paid["status"], paid["payment_status"], paid["cancel_reason"]) == (
        "cancelled",
        "refunded",
        "event_cancelled",
    )
    assert (unpaid["status"], unpaid["payment_status"]) == ("cancelled", "unpaid")
    payments = (await client.get("/payments/me", headers=paid_user.headers)).json()["items"]
    assert [p["status"] for p in payments] == ["refunded"]
    assert (await client.get(f"/events/{event['id']}")).json()["seats_available"] == 5
    from tests.conftest import settle

    await settle()
    notes = (await client.get("/notifications", headers=paid_user.headers)).json()["items"]
    assert any(n["type"] == "event_cancelled" for n in notes)


# --- discovery --------------------------------------------------------------------------------


async def _seed_catalogue(client, organizer, make_event, admin, category):
    other = (await client.post("/categories", json={"name": "Conferences"}, headers=admin.headers)).json()["id"]
    await make_event(
        title="Python Bootcamp",
        description="Learn 100% python",
        price="100.00",
        city="Lahore",
        start_at=iso(NOW + timedelta(days=5)),
        end_at=iso(NOW + timedelta(days=5, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=4)),
        capacity=1,
    )
    await make_event(
        title="Rust Meetup",
        description="Systems talk",
        price="0.00",
        city="Karachi",
        category_id=other,
        start_at=iso(NOW + timedelta(days=20)),
        end_at=iso(NOW + timedelta(days=20, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=19)),
    )
    await make_event(
        title="Data Workshop",
        description="pandas_basics",
        price="30.00",
        city="Lahore",
        start_at=iso(NOW + timedelta(days=10)),
        end_at=iso(NOW + timedelta(days=10, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=9)),
    )
    await make_event(title="Hidden draft", publish=False)
    return other


async def _titles(client, query):
    response = await client.get(f"/events?{query}")
    assert response.status_code == 200, response.text
    return [e["title"] for e in response.json()["items"]]


async def test_search_filter_sort(client, organizer, make_event, admin, category):
    other = await _seed_catalogue(client, organizer, make_event, admin, category)
    assert await _titles(client, "") == ["Python Bootcamp", "Data Workshop", "Rust Meetup"]  # default: soonest first
    assert await _titles(client, "sort=start_at&order=desc") == ["Rust Meetup", "Data Workshop", "Python Bootcamp"]
    assert await _titles(client, "sort=price&order=asc") == ["Rust Meetup", "Data Workshop", "Python Bootcamp"]
    assert await _titles(client, "sort=price&order=desc") == ["Python Bootcamp", "Data Workshop", "Rust Meetup"]
    assert await _titles(client, "sort=published_at&order=asc") == ["Python Bootcamp", "Rust Meetup", "Data Workshop"]
    assert await _titles(client, "q=PYTHON") == ["Python Bootcamp"]
    assert await _titles(client, "q=systems") == ["Rust Meetup"]  # description search
    assert await _titles(client, "q=100%25") == ["Python Bootcamp"]  # '%' is literal
    assert await _titles(client, "q=_") == ["Data Workshop"]  # '_' is literal, not a wildcard
    assert await _titles(client, f"category_id={other}") == ["Rust Meetup"]
    assert await _titles(client, "category=conferences") == ["Rust Meetup"]
    assert await _titles(client, "city=lahore") == ["Python Bootcamp", "Data Workshop"]
    assert await _titles(client, "venue=main") == ["Python Bootcamp", "Data Workshop", "Rust Meetup"]
    assert await _titles(client, "min_price=30&max_price=100") == ["Python Bootcamp", "Data Workshop"]
    assert await _titles(client, "min_price=30.01") == ["Python Bootcamp"]
    start_from = iso(NOW + timedelta(days=6)).replace("+", "%2B")
    start_to = iso(NOW + timedelta(days=15))
    assert await _titles(client, f"start_from={start_from}&start_to={start_to}") == ["Data Workshop"]


async def test_availability_filter_and_flags(client, organizer, make_event, admin, category, attendee, book):
    await _seed_catalogue(client, organizer, make_event, admin, category)
    python_id = (await client.get("/events?q=Python")).json()["items"][0]["id"]
    assert (await book(attendee, python_id)).status_code == 201
    assert "Python Bootcamp" not in await _titles(client, "available_only=true")
    sold = (await client.get(f"/events/{python_id}")).json()
    assert sold["sold_out"] is True and sold["seats_available"] == 0


async def test_pagination(client, organizer, make_event):
    for i in range(5):
        await make_event(
            title=f"Event {i}",
            start_at=iso(NOW + timedelta(days=10 + i)),
            end_at=iso(NOW + timedelta(days=10 + i, hours=1)),
            registration_deadline=iso(NOW + timedelta(days=9)),
        )
    first = (await client.get("/events?page_size=2&page=1")).json()
    third = (await client.get("/events?page_size=2&page=3")).json()
    assert (first["total"], first["pages"], first["page"], first["page_size"]) == (5, 3, 1, 2)
    assert [e["title"] for e in first["items"]] == ["Event 0", "Event 1"]
    assert [e["title"] for e in third["items"]] == ["Event 4"]
    assert (await client.get("/events?page=99")).json()["items"] == []


@pytest.mark.parametrize(
    "query",
    [
        "page=0",
        "page_size=0",
        "page_size=101",
        "sort=title",
        "order=up",
        "min_price=-1",
        "min_price=1.234",
        "available_only=maybe",
        "category_id=abc",
    ],
)
async def test_listing_rejects_bad_parameters(client, query):
    assert (await client.get(f"/events?{query}")).status_code == 422


async def test_listing_rejects_unknown_or_inconsistent_filters(client):
    unknown = await client.get("/events?cty=Lahore")
    assert unknown.status_code == 400 and unknown.json()["error"]["code"] == "unknown_query_parameter"
    assert (await client.get("/events?min_price=10&max_price=5")).status_code == 400
    assert (await client.get("/events?start_from=2030-02-01&start_to=2030-01-01")).status_code == 400


async def test_organizer_sees_own_drafts_in_my_events(client, organizer, make_event, make_user):
    await make_event(publish=False)
    await make_event()
    other = await make_user(role=__import__("app.models.enums", fromlist=["Role"]).Role.organizer)
    mine = (await client.get("/organizer/events", headers=organizer.headers)).json()
    assert mine["total"] == 2
    assert (await client.get("/organizer/events?status=draft", headers=organizer.headers)).json()["total"] == 1
    assert (await client.get("/organizer/events", headers=other.headers)).json()["total"] == 0
