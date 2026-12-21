"""One happy path across the whole platform (quick canary for wiring mistakes)."""

from tests.conftest import PASSWORD


async def test_register_login_book_pay_flow(client, organizer, category, make_event, pay):
    registered = await client.post(
        "/auth/register", json={"name": "Ayesha", "email": "Ayesha@Example.com", "password": PASSWORD}
    )
    assert registered.status_code == 201
    assert registered.json()["email"] == "ayesha@example.com"
    assert registered.json()["role"] == "attendee"

    login = await client.post("/auth/login", json={"email": "ayesha@example.com", "password": PASSWORD})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    event = await make_event(capacity=2, price="25.00")
    listing = await client.get("/events")
    assert [e["id"] for e in listing.json()["items"]] == [event["id"]]

    booked = await client.post(f"/events/{event['id']}/bookings", json={"quantity": 2}, headers=headers)
    assert booked.status_code == 201, booked.text
    body = booked.json()
    assert body["status"] == "pending" and body["total"] == "50.00"

    class _A:
        headers = None

    actor = _A()
    actor.headers = headers
    paid = await pay(actor, body["reference"])
    assert paid.status_code == 201, paid.text
    assert paid.json()["amount"] == "50.00"

    detail = await client.get(f"/events/{event['id']}")
    assert detail.json()["seats_available"] == 0 and detail.json()["sold_out"] is True
    mine = await client.get("/bookings/me", headers=headers)
    assert mine.json()["items"][0]["status"] == "confirmed"
