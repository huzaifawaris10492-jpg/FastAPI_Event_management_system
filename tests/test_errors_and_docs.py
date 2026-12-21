import re
from datetime import timedelta

import httpx
import pytest

from app.main import create_app
from tests.conftest import NOW, iso

TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?Z$")


def _assert_error_shape(body, code=None):
    assert set(body) == {"error", "timestamp"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert TIMESTAMP.match(body["timestamp"])
    if code:
        assert body["error"]["code"] == code


async def test_every_error_uses_the_same_format(client, attendee, make_event):
    event = await make_event()
    responses = {
        400: await client.get("/events?nope=1"),
        401: await client.get("/users/me"),
        403: await client.get("/admin/users", headers=attendee.headers),
        404: await client.get("/events/9999"),
        405: await client.delete("/events"),
        409: await client.post(f"/events/{event['id']}/publish", headers=(await _owner(client, event)).headers),
        422: await client.post("/auth/register", json={}),
    }
    for status, response in responses.items():
        assert response.status_code == status, (status, response.text)
        _assert_error_shape(response.json())
    assert responses[401].headers["WWW-Authenticate"] == "Bearer"
    assert responses[422].json()["error"]["details"][0].keys() == {"field", "message"}


async def _owner(client, event):
    from tests.conftest import Actor

    return Actor(event["organizer_id"], "", {}).refresh()


async def test_unexpected_errors_never_leak_internals(db):
    app = create_app()

    @app.get("/boom")
    async def boom():
        raise RuntimeError("secret connection string postgres://user:hunter2@db")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        response = await http.get("/boom")
    assert response.status_code == 500
    _assert_error_shape(response.json(), "internal_error")
    assert "hunter2" not in response.text and "Traceback" not in response.text


async def test_validation_errors_do_not_echo_submitted_values(client):
    response = await client.post("/auth/login", json={"email": "not-an-email", "password": "S3cretValue!"})
    assert response.status_code == 422
    assert "S3cretValue" not in response.text


async def test_utc_datetimes_are_normalised(client, organizer, category):
    from tests.conftest import event_payload

    payload = event_payload(
        category,
        start_at="2030-06-11T17:00:00+05:00",
        end_at="2030-06-11T20:00:00+05:00",
        registration_deadline="2030-06-10T17:00:00+05:00",
    )
    response = await client.post("/events", json=payload, headers=organizer.headers)
    assert response.status_code == 201
    assert response.json()["start_at"] == "2030-06-11T12:00:00Z"
    assert response.json()["registration_deadline"] == "2030-06-10T12:00:00Z"


async def test_cors_only_allows_configured_origins(client):
    allowed = await client.options(
        "/events", headers={"Origin": "http://localhost:3000", "Access-Control-Request-Method": "GET"}
    )
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    denied = await client.options(
        "/events", headers={"Origin": "https://evil.example.org", "Access-Control-Request-Method": "GET"}
    )
    assert "access-control-allow-origin" not in denied.headers


async def test_health_endpoint(client):
    response = await client.get("http://test/health")
    assert response.status_code == 200 and response.json() == {"status": "ok"}


BRIEF_ENDPOINTS = [
    ("post", "/auth/register"),
    ("post", "/auth/login"),
    ("get", "/users/me"),
    ("patch", "/users/me"),
    ("get", "/events"),
    ("post", "/events"),
    ("get", "/events/{event_id}"),
    ("patch", "/events/{event_id}"),
    ("post", "/events/{event_id}/publish"),
    ("post", "/events/{event_id}/bookings"),
    ("get", "/bookings/me"),
    ("get", "/bookings/{reference}"),
    ("post", "/bookings/{reference}/cancel"),
    ("post", "/events/{event_id}/waitlist"),
    ("get", "/events/{event_id}/attendees"),
    ("post", "/bookings/{reference}/payments"),
    ("get", "/payments/me"),
    ("post", "/coupons/validate"),
    ("get", "/notifications"),
    ("patch", "/notifications/{notification_id}/read"),
    ("post", "/events/{event_id}/reviews"),
    ("get", "/events/{event_id}/reviews"),
    ("get", "/organizer/dashboard"),
    ("get", "/admin/reports/summary"),
]


async def test_openapi_documents_the_brief_endpoints_and_errors(client):
    schema = (await client.get("http://test/openapi.json")).json()
    for method, path in BRIEF_ENDPOINTS:
        assert method in schema["paths"][f"/api/v1{path}"], (method, path)
    operation = schema["paths"]["/api/v1/events/{event_id}/bookings"]["post"]
    assert {"201", "400", "401", "403", "404", "409", "422", "429"} <= set(operation["responses"])
    assert operation["responses"]["409"]["content"]["application/json"]["schema"]["$ref"].endswith("ErrorResponse")
    params = {p["name"] for p in schema["paths"]["/api/v1/events"]["get"]["parameters"]}
    assert {
        "q",
        "category_id",
        "start_from",
        "start_to",
        "city",
        "min_price",
        "max_price",
        "available_only",
        "sort",
        "order",
        "page",
        "page_size",
    } <= params
    assert "Idempotency-Key" in {p["name"] for p in operation["parameters"]}


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
async def test_interactive_docs_are_served(client, path):
    response = await client.get(f"http://test{path}")
    assert response.status_code == 200 and "text/html" in response.headers["content-type"]


async def test_event_start_must_be_future_boundary(client, organizer, category):
    from tests.conftest import event_payload

    now_payload = event_payload(
        category,
        start_at=iso(NOW),
        end_at=iso(NOW + timedelta(hours=1)),
        registration_deadline=iso(NOW - timedelta(hours=1)),
    )
    assert (await client.post("/events", json=now_payload, headers=organizer.headers)).status_code == 400
    soon = event_payload(
        category,
        start_at=iso(NOW + timedelta(seconds=1)),
        end_at=iso(NOW + timedelta(hours=1)),
        registration_deadline=iso(NOW),
    )
    assert (await client.post("/events", json=soon, headers=organizer.headers)).status_code == 201
