from datetime import timedelta
from decimal import Decimal

import jwt
import pytest
from pydantic import ValidationError

from app.core import security
from app.core.config import Settings, get_settings
from app.core.exceptions import RateLimited, Unauthorized
from app.core.money import from_cents, to_cents
from app.core.rate_limit import RateLimiter
from app.models import Coupon
from app.models.enums import DiscountType
from app.services.coupon_service import compute_discount

GOOD = "a-perfectly-fine-secret-key-0123456789abc"


def test_password_hashing_roundtrip():
    hashed = security.hash_password("Passw0rd!x")
    assert hashed != "Passw0rd!x" and security.verify_password("Passw0rd!x", hashed)
    assert not security.verify_password("passw0rd!x", hashed)
    assert not security.verify_password("anything", "not-a-hash")
    assert security.hash_password("Passw0rd!x") != hashed  # salted


def test_access_token_roundtrip_and_tampering(frozen_clock):
    issued = security.create_access_token(7, 3)
    payload = security.decode_access_token(issued.token)
    assert (payload.user_id, payload.token_version, payload.jti) == (7, 3, issued.jti)
    assert payload.expires_at == frozen_clock.now + timedelta(minutes=30)
    with pytest.raises(Unauthorized):
        security.decode_access_token(issued.token[:-2] + "xx")
    forged = jwt.encode({"sub": "1", "jti": "x", "tv": 0, "exp": 9999999999}, "other-secret-" * 4, algorithm="HS256")
    with pytest.raises(Unauthorized):
        security.decode_access_token(forged)
    unsigned = jwt.encode({"sub": "1", "jti": "x", "tv": 0, "exp": 9999999999}, None, algorithm="none")
    with pytest.raises(Unauthorized):
        security.decode_access_token(unsigned)
    missing = jwt.encode({"sub": "1"}, get_settings().jwt_secret, algorithm="HS256")
    with pytest.raises(Unauthorized):
        security.decode_access_token(missing)
    with pytest.raises(Unauthorized):
        security.decode_access_token("")


def test_token_expiry_boundary(frozen_clock):
    token = security.create_access_token(1, 0).token
    frozen_clock.advance(minutes=29, seconds=59)
    security.decode_access_token(token)
    frozen_clock.advance(seconds=1)
    with pytest.raises(Unauthorized):
        security.decode_access_token(token)


def test_reset_tokens_are_stored_hashed():
    raw, digest = security.new_reset_token()
    assert raw != digest and security.hash_reset_token(raw) == digest and len(digest) == 64
    assert security.new_reset_token()[0] != raw


@pytest.mark.parametrize(
    "overrides",
    [
        {"jwt_secret": "short"},
        {"jwt_secret": "replace-with-a-long-random-string-0123456789"},
        {"cors_origins": "*"},
        {"cors_origins": "http://a.example.com,*"},
        {"database_url": "postgresql://user:pw@localhost/db"},  # sync driver
        {"database_url": "mysql://x"},
        {"bcrypt_rounds": 2},
        {"access_token_expire_minutes": 0},
    ],
)
def test_settings_reject_unsafe_values(overrides):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **{"jwt_secret": GOOD, **overrides})


def test_settings_require_a_secret(monkeypatch):
    monkeypatch.delenv("JWT_SECRET")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_cors_origin_list_is_parsed():
    settings = Settings(_env_file=None, jwt_secret=GOOD, cors_origins=" http://a.example.com , http://b.example.com ,")
    assert settings.cors_origin_list == ["http://a.example.com", "http://b.example.com"]


def test_money_conversion():
    assert to_cents(Decimal("12.34")) == 1234 and to_cents(Decimal("0")) == 0 and to_cents(Decimal("0.1")) == 10
    assert from_cents(1234) == Decimal("12.34") and str(from_cents(5)) == "0.05" and str(from_cents(1000)) == "10.00"


@pytest.mark.parametrize(
    ("kind", "value", "subtotal", "expected"),
    [
        (DiscountType.percentage, 10, 1005, 100),
        (DiscountType.percentage, 100, 1005, 1005),
        (DiscountType.percentage, 1, 99, 0),
        (DiscountType.fixed, 500, 1000, 500),
        (DiscountType.fixed, 5000, 1000, 1000),  # never above the subtotal
        (DiscountType.fixed, 500, 0, 0),
        (DiscountType.percentage, 50, 0, 0),
    ],
)
def test_discount_never_exceeds_subtotal(kind, value, subtotal, expected):
    assert compute_discount(Coupon(discount_type=kind, value=value), subtotal) == expected


def test_rate_limiter_window():
    limiter = RateLimiter()
    for _ in range(3):
        limiter.check("k", 3, 60)
    with pytest.raises(RateLimited) as info:
        limiter.check("k", 3, 60)
    assert int(info.value.headers["Retry-After"]) >= 1
    limiter.check("other", 3, 60)  # separate keys do not interfere
    limiter.reset()
    limiter.check("k", 3, 60)
