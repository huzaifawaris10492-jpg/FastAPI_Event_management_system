from datetime import timedelta

from app.models.enums import Role
from tests.conftest import NOW, iso


async def _scenario(client, admin, organizer, make_event, make_user, book, pay, frozen_clock):
    """Organizer A: Event One (10.00) and Event Two (free). Organizer B has an unrelated event."""
    e1 = await make_event(
        title="Event One",
        price="10.00",
        capacity=10,
        start_at=iso(NOW + timedelta(days=10)),
        end_at=iso(NOW + timedelta(days=10, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=9)),
    )
    e2 = await make_event(
        title="Event Two",
        price="0.00",
        capacity=10,
        start_at=iso(NOW + timedelta(days=20)),
        end_at=iso(NOW + timedelta(days=20, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=19)),
    )
    e3 = await make_event(
        title="Event Three",
        price="5.00",
        start_at=iso(NOW + timedelta(days=30)),
        end_at=iso(NOW + timedelta(days=30, hours=2)),
        registration_deadline=iso(NOW + timedelta(days=29)),
    )
    other_org = await make_user(Role.organizer)
    foreign = await make_event(owner=other_org, title="Foreign Event", price="99.00")
    users = [await make_user() for _ in range(4)]
    await client.post(
        "/coupons", json={"code": "FIX1", "discount_type": "fixed", "value": "1.00"}, headers=admin.headers
    )

    # Day 0: u0 pays 19.00 (coupon) for 2 seats of E1 and joins free E2; u1 reserves 1 seat but never pays,
    # so that hold lapses (it is released when the next E1 booking arrives).
    ref_u0 = (await book(users[0], e1["id"], 2, coupon_code="FIX1")).json()["reference"]
    await pay(users[0], ref_u0)
    await book(users[0], e2["id"], 1)
    await book(users[1], e1["id"], 1)
    await book(await make_user(), foreign["id"], 1)
    # Day 1: u2 pays then cancels (refund); u3 pays and later attends.
    frozen_clock.advance(days=1)
    for actor in (users[2], users[3], admin, organizer, other_org):
        actor.refresh()
    ref_u2 = (await book(users[2], e1["id"], 1)).json()["reference"]
    await pay(users[2], ref_u2)
    await client.post(f"/bookings/{ref_u2}/cancel", headers=users[2].headers)
    ref_u3 = (await book(users[3], e1["id"], 1)).json()["reference"]
    await pay(users[3], ref_u3)
    frozen_clock.advance(days=9, hours=1)  # E1 has started
    organizer.refresh()
    assert (await client.post(f"/bookings/{ref_u3}/attend", headers=organizer.headers)).status_code == 200
    return {"e1": e1, "e2": e2, "e3": e3, "foreign": foreign, "other_org": other_org}


async def test_organizer_dashboard_figures(client, admin, organizer, make_event, make_user, book, pay, frozen_clock):
    ctx = await _scenario(client, admin, organizer, make_event, make_user, book, pay, frozen_clock)
    body = (await client.get("/organizer/dashboard", headers=organizer.headers)).json()
    assert body["summary"] == {
        "registrations": 5,
        "confirmed_seats": 4,  # u0 x2 + u3 (attended) + free E2
        "pending_seats": 0,
        "cancelled_bookings": 2,  # u1 (hold expired) and u2 (cancelled after paying)
        "attended_seats": 1,
        "revenue": "29.00",  # u0 19.00 + u3 10.00; the refunded and the expired booking earn nothing
    }
    rows = {row["title"]: row for row in body["events"]["items"]}
    assert set(rows) == {"Event One", "Event Two", "Event Three"}  # foreign event is excluded
    assert [r["title"] for r in body["events"]["items"]] == [
        "Event Three",
        "Event Two",
        "Event One",
    ]  # latest start first
    assert rows["Event One"] == {
        "event_id": ctx["e1"]["id"],
        "title": "Event One",
        "status": "published",
        "start_at": rows["Event One"]["start_at"],
        "capacity": 10,
        "registrations": 4,
        "confirmed_seats": 3,
        "pending_seats": 0,
        "cancelled_bookings": 2,
        "attended_seats": 1,
        "revenue": "29.00",
    }
    assert (rows["Event Two"]["registrations"], rows["Event Two"]["confirmed_seats"], rows["Event Two"]["revenue"]) == (
        1,
        1,
        "0.00",
    )
    assert (rows["Event Three"]["registrations"], rows["Event Three"]["revenue"]) == (0, "0.00")


async def test_dashboard_date_filters_and_pagination(
    client, admin, organizer, make_event, make_user, book, pay, frozen_clock
):
    await _scenario(client, admin, organizer, make_event, make_user, book, pay, frozen_clock)
    day0 = (
        await client.get(f"/organizer/dashboard?date_to={iso(NOW + timedelta(hours=12))}", headers=organizer.headers)
    ).json()
    assert day0["summary"]["registrations"] == 3 and day0["summary"]["revenue"] == "19.00"
    day1 = (
        await client.get(f"/organizer/dashboard?date_from={iso(NOW + timedelta(days=1))}", headers=organizer.headers)
    ).json()
    assert day1["summary"]["registrations"] == 2 and day1["summary"]["cancelled_bookings"] == 1
    assert day1["summary"]["revenue"] == "10.00"
    empty = (
        await client.get(f"/organizer/dashboard?date_from={iso(NOW + timedelta(days=5))}", headers=organizer.headers)
    ).json()
    assert empty["summary"]["registrations"] == 0 and empty["events"]["total"] == 3  # events still listed, with zeros
    paged = (await client.get("/organizer/dashboard?page_size=1&page=2", headers=organizer.headers)).json()
    assert (
        paged["events"]["total"] == 3
        and paged["events"]["pages"] == 3
        and paged["events"]["items"][0]["title"] == "Event Two"
    )
    assert (
        await client.get(
            f"/organizer/dashboard?date_from={iso(NOW + timedelta(days=2))}&date_to={iso(NOW)}",
            headers=organizer.headers,
        )
    ).status_code == 400
    assert (await client.get("/organizer/dashboard?bogus=1", headers=organizer.headers)).status_code == 400
    assert (await client.get("/organizer/dashboard?date_from=yesterday", headers=organizer.headers)).status_code == 422


async def test_dashboard_scopes_to_the_organizer(
    client, admin, organizer, make_event, make_user, book, pay, frozen_clock
):
    ctx = await _scenario(client, admin, organizer, make_event, make_user, book, pay, frozen_clock)
    other = ctx["other_org"].refresh()
    theirs = (await client.get("/organizer/dashboard", headers=other.headers)).json()
    assert theirs["summary"]["registrations"] == 1 and theirs["summary"]["revenue"] == "0.00"
    assert [r["title"] for r in theirs["events"]["items"]] == ["Foreign Event"]
    everything = (await client.get("/organizer/dashboard", headers=admin.refresh().headers)).json()
    assert everything["summary"]["registrations"] == 6
    one = (await client.get(f"/organizer/dashboard?organizer_id={organizer.user_id}", headers=admin.headers)).json()
    assert one["summary"]["registrations"] == 5


async def test_organizer_with_no_events_gets_zeros(client, make_user):
    newbie = await make_user(Role.organizer)
    body = (await client.get("/organizer/dashboard", headers=newbie.headers)).json()
    assert body["summary"] == {
        "registrations": 0,
        "confirmed_seats": 0,
        "pending_seats": 0,
        "cancelled_bookings": 0,
        "attended_seats": 0,
        "revenue": "0.00",
    }
    assert body["events"]["items"] == [] and body["events"]["total"] == 0


async def test_admin_summary(client, admin, organizer, make_event, make_user, book, pay, frozen_clock):
    await _scenario(client, admin, organizer, make_event, make_user, book, pay, frozen_clock)
    admin.refresh()
    body = (await client.get("/admin/reports/summary", headers=admin.headers)).json()
    assert body["users_by_role"] == {"admin": 1, "organizer": 2, "attendee": 5}
    assert body["inactive_users"] == 0
    assert body["events_by_status"] == {"published": 4}
    # The foreign event's reservation is still pending: nobody has touched that event since.
    assert body["bookings_by_status"] == {"confirmed": 2, "pending": 1, "cancelled": 2, "attended": 1}
    assert body["seats_by_booking_status"] == {"confirmed": 3, "pending": 1, "cancelled": 2, "attended": 1}
    assert body["payments_by_status"] == {
        "successful": {"count": 2, "amount": "29.00"},
        "refunded": {"count": 1, "amount": "10.00"},
    }
    assert body["net_revenue"] == "29.00" and body["refunded_total"] == "10.00"
    assert (body["coupon_redemptions"], body["coupon_discount_total"]) == (1, "1.00")
    assert body["period_from"] is None
    period = (
        await client.get(f"/admin/reports/summary?date_to={iso(NOW + timedelta(hours=12))}", headers=admin.headers)
    ).json()
    assert period["bookings_by_status"] == {"confirmed": 2, "cancelled": 1, "pending": 1}
    assert (
        await client.get(
            f"/admin/reports/summary?date_from={iso(NOW + timedelta(days=3))}&date_to={iso(NOW)}", headers=admin.headers
        )
    ).status_code == 400


async def test_admin_user_management_listing(client, admin, make_user):
    for _ in range(3):
        await make_user()
    await make_user(active=False)
    everyone = (await client.get("/admin/users", headers=admin.headers)).json()
    assert everyone["total"] == 5
    assert (await client.get("/admin/users?is_active=false", headers=admin.headers)).json()["total"] == 1
    assert (await client.get("/admin/users?role=admin", headers=admin.headers)).json()["total"] == 1
    assert (await client.get("/admin/users?q=ATTENDEE", headers=admin.headers)).json()["total"] == 4
    assert (await client.get("/admin/users?page_size=2&page=3", headers=admin.headers)).json()["items"][0]["id"] == 5
    assert "password_hash" not in (await client.get("/admin/users", headers=admin.headers)).text
    assert (await client.get("/admin/users/9999", headers=admin.headers)).status_code == 404
    summary = (await client.get("/admin/reports/summary", headers=admin.headers)).json()
    assert summary["inactive_users"] == 1


async def test_audit_log_records_sensitive_actions(client, admin, organizer, category, make_event, attendee):
    event = await make_event()
    await client.patch(f"/events/{event['id']}", json={"title": "Edited title"}, headers=organizer.headers)
    await client.post(f"/events/{event['id']}/cancel", headers=organizer.headers)
    await client.patch(f"/admin/users/{attendee.user_id}", json={"role": "organizer"}, headers=admin.headers)
    await client.post("/categories", json={"name": "Extra"}, headers=admin.headers)

    logs = (await client.get("/admin/audit-logs", headers=admin.headers)).json()
    actions = [entry["action"] for entry in logs["items"]]
    assert actions == [
        "category.create",
        "user.update",
        "event.cancel",
        "event.update",
        "event.publish",
        "event.create",
    ]  # newest first
    update = next(e for e in logs["items"] if e["action"] == "user.update")
    assert update["actor_id"] == admin.user_id and update["resource_type"] == "user"
    assert update["metadata"] == {"role": {"from": "attendee", "to": "organizer"}}
    assert (await client.get("/admin/audit-logs?action=event.update", headers=admin.headers)).json()["items"][0][
        "metadata"
    ] == {"fields": ["title"]}
    assert (await client.get(f"/admin/audit-logs?actor_id={organizer.user_id}", headers=admin.headers)).json()[
        "total"
    ] == 4
    assert (await client.get("/admin/audit-logs?resource_type=category", headers=admin.headers)).json()["total"] == 1
    assert (await client.get("/admin/audit-logs?page_size=2", headers=admin.headers)).json()["pages"] == 3
    assert (
        await client.get(f"/admin/audit-logs?date_from={iso(NOW + timedelta(days=1))}", headers=admin.headers)
    ).json()["total"] == 0
