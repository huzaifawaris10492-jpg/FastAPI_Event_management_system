"""The Alembic migrations must build exactly the schema the models describe."""

import sqlalchemy as sa
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext

import app.models  # noqa: F401
from alembic import command
from app.core.config import get_settings
from app.database.base import Base


def _config(monkeypatch, tmp_path):
    path = tmp_path / "migrated.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    get_settings.cache_clear()
    return Config("alembic.ini"), sa.create_engine(f"sqlite:///{path}")


def test_upgrade_creates_the_model_schema(monkeypatch, tmp_path):
    config, engine = _config(monkeypatch, tmp_path)
    command.upgrade(config, "head")
    with engine.connect() as connection:
        tables = set(sa.inspect(connection).get_table_names())
        assert set(Base.metadata.tables) <= tables
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        assert compare_metadata(context, Base.metadata) == []  # no drift between models and migration
        index_sql = " ".join(
            row[0]
            for row in connection.execute(
                sa.text("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL")
            )
        )
    assert "uq_bookings_one_active_per_attendee" in index_sql and "WHERE status IN" in index_sql
    assert "uq_waitlist_one_waiting_per_attendee" in index_sql


def test_downgrade_removes_everything(monkeypatch, tmp_path):
    config, engine = _config(monkeypatch, tmp_path)
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    with engine.connect() as connection:
        assert set(sa.inspect(connection).get_table_names()) == {"alembic_version"}


def test_migrated_database_enforces_the_capacity_check(monkeypatch, tmp_path):
    config, engine = _config(monkeypatch, tmp_path)
    command.upgrade(config, "head")
    with engine.begin() as connection:
        connection.execute(
            sa.text(
                "INSERT INTO users (name,email,password_hash,role,is_active,token_version,created_at,updated_at) "
                "VALUES ('a','a@example.com','x','organizer',1,0,'2030-01-01','2030-01-01')"
            )
        )
        connection.execute(sa.text("INSERT INTO categories (name,slug,created_at) VALUES ('c','c','2030-01-01')"))
    insert = (
        "INSERT INTO events (organizer_id,category_id,title,description,is_online,start_at,end_at,"
        "registration_deadline,"
        "capacity,seats_taken,price_cents,status,waitlist_seq,created_at,updated_at) VALUES "
        "(1,1,'t','',0,'2030-02-01','2030-02-02','2030-01-31',2,3,0,'draft',0,'2030-01-01','2030-01-01')"
    )
    import pytest

    with pytest.raises(sa.exc.IntegrityError), engine.begin() as connection:
        connection.execute(sa.text(insert))
