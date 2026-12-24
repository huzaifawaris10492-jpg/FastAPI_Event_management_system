"""Shared fixtures: isolated SQLite database per test, frozen clock, API client and factories."""

import os
import tempfile
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

# Settings must be in place before the app is imported.
os.environ["JWT_SECRET"] = "test-secret-key-that-is-long-enough-0123456789"
os.environ["ENVIRONMENT"] = "test"
os.environ["BCRYPT_ROUNDS"] = "4"
os.environ["RATE_LIMIT_ENABLED"] = "false"
os.environ["EXPIRY_SWEEPER_ENABLED"] = "false"
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{tempfile.mkdtemp()}/unused.db"

import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from app.core import clock  # noqa: E402
from app.core.config import get_settings  # noqa: E402
from app.core.rate_limit import limiter  # noqa: E402
from app.core.security import create_access_token, hash_password  # noqa: E402
from app.database import session as db_session  # noqa: E402
from app.database.base import Base  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Category, User  # noqa: E402
from app.models.enums import Role  # noqa: E402
from app.tasks import email as email_tasks  # noqa: E402
from app.tasks.notifications import drain_pending  # noqa: E402

NOW = datetime(2030, 6, 1, 12, 0, tzinfo=UTC)
PASSWORD = "Passw0rd!x"


class Clock:
    def __init__(self) -> None:
        self.now = NOW
        clock.set_override(self.now)

    def advance(self, **kwargs: float) -> datetime:
        self.now += timedelta(**kwargs)
        clock.set_override(self.now)
        return self.now

    def set(self, value: datetime) -> None:
        self.now = value
        clock.set_override(value)


@pytest.fixture(autouse=True)
def frozen_clock() -> Any:
    handle = Clock()
    yield handle
    clock.set_override(None)


@pytest.fixture(autouse=True)
def _reset_globals() -> None:
    get_settings.cache_clear()
    limiter.reset()
    email_tasks.clear_outbox()


@pytest_asyncio.fixture
async def db(tmp_path) -> AsyncIterator[None]:
    # Set TEST_DATABASE_URL to run the suite against PostgreSQL (the database is wiped before every test).
    url = os.environ.get("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path / 'test.db'}"
    engine = db_session.init_engine(url)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield
    await drain_pending()
    await db_session.dispose_engine()


@pytest_asyncio.fixture
async def client(db) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test/api/v1") as http:
        yield http


@dataclass
class Actor:
    user_id: int
    email: str
    headers: dict[str, str]

    def refresh(self) -> "Actor":
        """Re-issue the token at the current (possibly advanced) test time."""
        self.headers = {"Authorization": f"Bearer {create_access_token(self.user_id, 0).token}"}
        return self


@pytest.fixture
def make_user(db) -> Callable[..., Any]:
    counter = {"n": 0}

    async def factory(role: Role = Role.attendee, *, email: str | None = None, active: bool = True) -> Actor:
        counter["n"] += 1
        address = email or f"{role.value}{counter['n']}@example.com"
        async with db_session.get_sessionmaker()() as session:
            user = User(
                name=f"{role.value.title()} {counter['n']}",
                email=address,
                password_hash=hash_password(PASSWORD),
                role=role,
                is_active=active,
            )
            session.add(user)
            await session.commit()
            token = create_access_token(user.id, user.token_version).token
            return Actor(user.id, address, {"Authorization": f"Bearer {token}"})

    return factory


@pytest_asyncio.fixture
async def admin(make_user) -> Actor:
    return await make_user(Role.admin)


@pytest_asyncio.fixture
async def organizer(make_user) -> Actor:
    return await make_user(Role.organizer)


@pytest_asyncio.fixture
async def attendee(make_user) -> Actor:
    return await make_user(Role.attendee)


@pytest_asyncio.fixture
async def category(db) -> int:
    async with db_session.get_sessionmaker()() as session:
        cat = Category(name="Workshops", slug="workshops")
        session.add(cat)
        await session.commit()
        return cat.id


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def event_payload(default_category_id: int, /, **overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "title": "Intro to FastAPI",
        "description": "A hands-on workshop",
        "category_id": default_category_id,
        "venue": "Main Hall",
        "city": "Lahore",
        "start_at": iso(NOW + timedelta(days=10)),
        "end_at": iso(NOW + timedelta(days=10, hours=3)),
        "registration_deadline": iso(NOW + timedelta(days=9)),
        "capacity": 10,
        "price": "50.00",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def make_event(client, organizer, category) -> Callable[..., Any]:
    async def factory(*, owner: Actor | None = None, publish: bool = True, **overrides: Any) -> dict[str, Any]:
        owner = owner or organizer
        response = await client.post("/events", json=event_payload(category, **overrides), headers=owner.headers)
        assert response.status_code == 201, response.text
        event = response.json()
        if publish:
            published = await client.post(f"/events/{event['id']}/publish", headers=owner.headers)
            assert published.status_code == 200, published.text
            event = published.json()
        return event

    return factory


@pytest.fixture
def book(client) -> Callable[..., Any]:
    async def factory(actor: Actor, event_id: int, quantity: int = 1, **extra: Any) -> httpx.Response:
        headers = {**actor.headers, **extra.pop("headers", {})}
        return await client.post(f"/events/{event_id}/bookings", json={"quantity": quantity, **extra}, headers=headers)

    return factory


@pytest.fixture
def pay(client) -> Callable[..., Any]:
    async def factory(actor: Actor, reference: str, token: str = "tok_success", **kwargs: Any) -> httpx.Response:
        return await client.post(
            f"/bookings/{reference}/payments", json={"payment_token": token}, headers={**actor.headers, **kwargs}
        )

    return factory


async def settle() -> None:
    """Wait for background notification delivery."""
    await drain_pending()
