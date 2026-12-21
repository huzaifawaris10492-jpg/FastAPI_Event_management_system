"""Role and ownership boundaries (all enforced server-side)."""

from app.models.enums import Role


async def test_only_organizers_and_admins_create_events(client, attendee, organizer, admin, category):
    from tests.conftest import event_payload

    payload = event_payload(category)
    assert (await client.post("/events", json=payload, headers=attendee.headers)).status_code == 403
    assert (await client.post("/events", json=payload)).status_code == 401
    assert (await client.post("/events", json=payload, headers=organizer.headers)).status_code == 201
    assert (await client.post("/events", json=payload, headers=admin.headers)).status_code == 201


async def test_organizer_cannot_manage_another_organizers_event(client, make_user, make_event):
    owner = await make_user(Role.organizer)
    other = await make_user(Role.organizer)
    event = await make_event(owner=owner)
    eid = event["id"]
    for method, path, body in [
        ("PATCH", f"/events/{eid}", {"title": "Hijacked"}),
        ("POST", f"/events/{eid}/cancel", None),
        ("POST", f"/events/{eid}/complete", None),
        ("POST", f"/events/{eid}/announcements", {"title": "Hello", "body": "x"}),
        ("GET", f"/events/{eid}/attendees", None),
        ("GET", f"/events/{eid}/waitlist", None),
    ]:
        response = await client.request(method, path, json=body, headers=other.headers)
        assert response.status_code == 403, (method, path, response.text)
    assert (await client.get(f"/events/{eid}")).json()["title"] == event["title"]


async def test_other_organizers_drafts_are_hidden(client, make_user, make_event):
    owner = await make_user(Role.organizer)
    other = await make_user(Role.organizer)
    draft = await make_event(owner=owner, publish=False)
    assert (await client.get(f"/events/{draft['id']}")).status_code == 404
    assert (await client.get(f"/events/{draft['id']}", headers=other.headers)).status_code == 404
    assert (
        await client.patch(f"/events/{draft['id']}", json={"title": "xyz"}, headers=other.headers)
    ).status_code == 404
    assert (await client.get(f"/events/{draft['id']}", headers=owner.headers)).status_code == 200


async def test_admin_can_manage_any_event(client, admin, make_event):
    event = await make_event()
    patched = await client.patch(f"/events/{event['id']}", json={"title": "Admin edit"}, headers=admin.headers)
    assert patched.status_code == 200 and patched.json()["title"] == "Admin edit"


async def test_admin_endpoints_reject_other_roles(client, organizer, attendee, admin):
    paths = ["/admin/users", "/admin/reports/summary", "/admin/audit-logs", "/admin/events", "/admin/reviews"]
    for path in paths:
        assert (await client.get(path, headers=organizer.headers)).status_code == 403, path
        assert (await client.get(path, headers=attendee.headers)).status_code == 403, path
        assert (await client.get(path)).status_code == 401, path
        assert (await client.get(path, headers=admin.headers)).status_code == 200, path


async def test_coupon_and_category_admin_only(client, organizer, attendee):
    body = {"code": "SAVE10", "discount_type": "percentage", "value": "10"}
    assert (await client.post("/coupons", json=body, headers=organizer.headers)).status_code == 403
    assert (await client.post("/categories", json={"name": "Talks"}, headers=organizer.headers)).status_code == 403
    assert (await client.get("/coupons", headers=attendee.headers)).status_code == 403


async def test_booking_is_private_to_attendee_organizer_and_admin(client, make_user, make_event, book, admin):
    owner = await make_user(Role.organizer)
    other_organizer = await make_user(Role.organizer)
    buyer = await make_user(Role.attendee)
    stranger = await make_user(Role.attendee)
    event = await make_event(owner=owner)
    reference = (await book(buyer, event["id"])).json()["reference"]

    for allowed in (buyer, owner, admin):
        assert (await client.get(f"/bookings/{reference}", headers=allowed.headers)).status_code == 200
    for denied in (stranger, other_organizer):
        assert (await client.get(f"/bookings/{reference}", headers=denied.headers)).status_code == 404
        assert (await client.post(f"/bookings/{reference}/cancel", headers=denied.headers)).status_code == 404
    mine = await client.get("/bookings/me", headers=stranger.headers)
    assert mine.json()["total"] == 0


async def test_only_attendees_book_and_pay(client, organizer, make_event, book, pay):
    event = await make_event()
    assert (await book(organizer, event["id"])).status_code == 403


async def test_admin_cannot_demote_or_deactivate_self(client, admin):
    assert (
        await client.patch(f"/admin/users/{admin.user_id}", json={"role": "attendee"}, headers=admin.headers)
    ).status_code == 409
    assert (
        await client.patch(f"/admin/users/{admin.user_id}", json={"is_active": False}, headers=admin.headers)
    ).status_code == 409


async def test_admin_manages_roles_and_unknown_user_is_404(client, admin, attendee):
    promoted = await client.patch(f"/admin/users/{attendee.user_id}", json={"role": "organizer"}, headers=admin.headers)
    assert promoted.status_code == 200 and promoted.json()["role"] == "organizer"
    assert (
        await client.patch("/admin/users/99999", json={"role": "organizer"}, headers=admin.headers)
    ).status_code == 404
    assert (await client.patch(f"/admin/users/{attendee.user_id}", json={}, headers=admin.headers)).status_code == 422
    assert (
        await client.patch(f"/admin/users/{attendee.user_id}", json={"role": "root"}, headers=admin.headers)
    ).status_code == 422
    # The promoted user's existing token now carries organizer powers: roles are read from the DB, not the token.
    assert (await client.get("/organizer/dashboard", headers=attendee.headers)).status_code == 200


async def test_notifications_are_private(client, make_user, make_event, book):
    organizer = await make_user(Role.organizer)
    event = await make_event(owner=organizer, price="0.00")
    buyer = await make_user(Role.attendee)
    other = await make_user(Role.attendee)
    await book(buyer, event["id"])
    from tests.conftest import settle

    await settle()
    mine = (await client.get("/notifications", headers=buyer.headers)).json()
    assert mine["total"] == 1
    nid = mine["items"][0]["id"]
    assert (await client.patch(f"/notifications/{nid}/read", headers=other.headers)).status_code == 404
    assert (await client.get("/notifications", headers=other.headers)).json()["total"] == 0


async def test_dashboard_boundaries(client, make_user, admin):
    first = await make_user(Role.organizer)
    second = await make_user(Role.organizer)
    attendee = await make_user(Role.attendee)
    assert (await client.get("/organizer/dashboard", headers=attendee.headers)).status_code == 403
    assert (
        await client.get(f"/organizer/dashboard?organizer_id={second.user_id}", headers=first.headers)
    ).status_code == 403
    assert (
        await client.get(f"/organizer/dashboard?organizer_id={first.user_id}", headers=first.headers)
    ).status_code == 200
    assert (
        await client.get(f"/organizer/dashboard?organizer_id={second.user_id}", headers=admin.headers)
    ).status_code == 200
