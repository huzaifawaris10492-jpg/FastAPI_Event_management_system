import re

from sqlalchemy import select

from app.core.config import get_settings
from app.database import session as db_session
from app.models import User
from app.models.enums import Role
from app.tasks import email as email_tasks
from tests.conftest import PASSWORD


async def _register(client, email="user@example.com", password=PASSWORD, name="Test User"):
    return await client.post("/auth/register", json={"name": name, "email": email, "password": password})


async def _login(client, email="user@example.com", password=PASSWORD):
    return await client.post("/auth/login", json={"email": email, "password": password})


async def test_register_creates_attendee_and_hashes_password(client):
    response = await _register(client)
    assert response.status_code == 201
    body = response.json()
    assert body["role"] == "attendee" and body["is_active"] is True
    assert "password" not in body and "password_hash" not in body
    async with db_session.get_sessionmaker()() as session:
        user = (await session.execute(select(User).where(User.email == "user@example.com"))).scalar_one()
    assert user.password_hash != PASSWORD and user.password_hash.startswith("$2")


async def test_register_duplicate_email_is_case_insensitive(client):
    assert (await _register(client, "dup@example.com")).status_code == 201
    response = await _register(client, "DUP@Example.com")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "email_already_registered"


async def test_register_rejects_bad_input_without_echoing_password(client):
    weak = await _register(client, password="weakweakweak")
    assert weak.status_code == 422
    assert "weakweakweak" not in weak.text
    assert weak.json()["error"]["code"] == "validation_error"
    assert (await _register(client, password="a1")).status_code == 422
    assert (await _register(client, email="not-an-email")).status_code == 422
    assert (await _register(client, name=" ")).status_code == 422
    assert (await _register(client, password="x1" * 40)).status_code == 422  # beyond bcrypt's 72 bytes


async def test_register_cannot_choose_role(client):
    response = await client.post(
        "/auth/register",
        json={"name": "Sneaky", "email": "s@example.com", "password": PASSWORD, "role": "admin"},
    )
    assert response.status_code == 422


async def test_login_success_and_failures_are_indistinguishable(client):
    await _register(client)
    ok = await _login(client)
    assert ok.status_code == 200
    assert ok.json()["token_type"] == "bearer" and ok.json()["expires_in"] == 1800
    wrong = await _login(client, password="Wrong-pass1")
    unknown = await _login(client, email="nobody@example.com")
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["error"] == unknown.json()["error"]


async def test_protected_routes_need_a_valid_token(client):
    assert (await client.get("/users/me")).status_code == 401
    assert (await client.get("/users/me", headers={"Authorization": "Bearer nonsense"})).status_code == 401
    assert (await client.get("/users/me", headers={"Authorization": "Basic abc"})).status_code == 401


async def test_token_expires(client, frozen_clock):
    await _register(client)
    token = (await _login(client)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.get("/users/me", headers=headers)).status_code == 200
    frozen_clock.advance(minutes=29)
    assert (await client.get("/users/me", headers=headers)).status_code == 200
    frozen_clock.advance(minutes=2)
    response = await client.get("/users/me", headers=headers)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "token_expired"


async def test_logout_revokes_the_token(client):
    await _register(client)
    token = (await _login(client)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert (await client.post("/auth/logout", headers=headers)).status_code == 200
    response = await client.get("/users/me", headers=headers)
    assert response.status_code == 401 and response.json()["error"]["code"] == "token_revoked"
    # Another session of the same user is unaffected.
    other = (await _login(client)).json()["access_token"]
    assert (await client.get("/users/me", headers={"Authorization": f"Bearer {other}"})).status_code == 200


async def test_logout_without_token_is_401(client):
    assert (await client.post("/auth/logout")).status_code == 401


async def test_swagger_form_login_works(client):
    await _register(client)
    response = await client.post("/auth/token", data={"username": "user@example.com", "password": PASSWORD})
    assert response.status_code == 200


async def test_profile_update_and_email_conflict(client):
    await _register(client, "a@example.com")
    await _register(client, "b@example.com")
    headers = {"Authorization": f"Bearer {(await _login(client, 'a@example.com')).json()['access_token']}"}
    updated = await client.patch("/users/me", json={"name": "New Name"}, headers=headers)
    assert updated.status_code == 200 and updated.json()["name"] == "New Name"
    clash = await client.patch("/users/me", json={"email": "B@example.com"}, headers=headers)
    assert clash.status_code == 409
    assert (await client.patch("/users/me", json={}, headers=headers)).status_code == 422
    assert (await client.patch("/users/me", json={"role": "admin"}, headers=headers)).status_code == 422
    assert (await client.patch("/users/me", json={"name": None}, headers=headers)).status_code == 422


async def test_password_reset_flow(client):
    await _register(client)
    old_headers = {"Authorization": f"Bearer {(await _login(client)).json()['access_token']}"}

    requested = await client.post("/auth/password-reset/request", json={"email": "user@example.com"})
    assert requested.status_code == 202
    assert len(email_tasks.outbox) == 1
    token = re.search(r": (\S+)$", email_tasks.outbox[0].body).group(1)

    bad = await client.post("/auth/password-reset/confirm", json={"token": "x" * 30, "new_password": "NewPassw0rd"})
    assert bad.status_code == 400
    done = await client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "NewPassw0rd"})
    assert done.status_code == 200
    again = await client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "Another1pass"})
    assert again.status_code == 400 and again.json()["error"]["code"] == "invalid_reset_token"

    assert (await _login(client)).status_code == 401  # old password no longer works
    assert (await _login(client, password="NewPassw0rd")).status_code == 200
    assert (await client.get("/users/me", headers=old_headers)).status_code == 401  # old tokens invalidated


async def test_password_reset_request_does_not_reveal_accounts(client):
    known = await client.post("/auth/password-reset/request", json={"email": "ghost@example.com"})
    assert known.status_code == 202 and email_tasks.outbox == []


async def test_password_reset_token_expires(client, frozen_clock):
    await _register(client)
    await client.post("/auth/password-reset/request", json={"email": "user@example.com"})
    token = re.search(r": (\S+)$", email_tasks.outbox[0].body).group(1)
    frozen_clock.advance(minutes=31)
    response = await client.post("/auth/password-reset/confirm", json={"token": token, "new_password": "NewPassw0rd"})
    assert response.status_code == 400


async def test_deactivated_account_cannot_use_old_token_or_log_in(client, admin, make_user):
    victim = await make_user(Role.attendee)
    assert (await client.get("/users/me", headers=victim.headers)).status_code == 200
    changed = await client.patch(f"/admin/users/{victim.user_id}", json={"is_active": False}, headers=admin.headers)
    assert changed.status_code == 200
    response = await client.get("/users/me", headers=victim.headers)
    assert response.status_code == 403 and response.json()["error"]["code"] == "account_deactivated"
    login = await client.post("/auth/login", json={"email": victim.email, "password": PASSWORD})
    assert login.status_code == 403


async def test_login_is_rate_limited(client, monkeypatch):
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("RATE_LIMIT_AUTH_PER_WINDOW", "3")
    get_settings.cache_clear()
    for _ in range(3):
        assert (await _login(client, password="Wrong-pass1")).status_code == 401
    blocked = await _login(client, password="Wrong-pass1")
    assert blocked.status_code == 429
    assert int(blocked.headers["Retry-After"]) >= 1
    assert blocked.json()["error"]["code"] == "rate_limited"
