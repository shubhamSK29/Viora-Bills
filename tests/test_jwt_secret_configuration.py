"""
test_jwt_secret_configuration.py – Automated tests for Phase 2.1 JWT Secret Configuration.
Verifies:
1. Backend configuration fails when JWT_SECRET_KEY is missing.
2. Configuration rejects empty or obvious placeholder secrets.
3. Configuration rejects secrets shorter than 32 characters.
4. Actual secret values are never printed or leaked in error messages.
5. A valid configured secret allows the application to initialize.
6. JWT authentication, token generation, and verification continue to function correctly.
"""
from datetime import datetime, timezone, timedelta
import secrets
import pytest
import jwt
from fastapi.testclient import TestClient

import main
from main import (
    _resolve_jwt_secret,
    create_access_token,
    JWT_SECRET_KEY,
    JWT_ALGORITHM,
    app,
)

client = TestClient(app)


class TestJwtSecretConfigurationSafety:
    """Verifies that JWT_SECRET_KEY is strictly enforced without fallback to defaults or placeholders."""

    @pytest.mark.parametrize("env_name", ["production", "staging", "development", "local", "test", ""])
    def test_missing_jwt_secret_fails_safely(self, monkeypatch, env_name):
        """1. Backend configuration fails across all environments when JWT_SECRET_KEY is missing."""
        monkeypatch.setenv("ENVIRONMENT", env_name)
        monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_jwt_secret()
        msg = str(exc_info.value)
        assert "JWT_SECRET_KEY is missing or empty" in msg

    @pytest.mark.parametrize("empty_val", ["", "   ", "\t", "\n"])
    def test_empty_or_whitespace_secret_fails(self, monkeypatch, empty_val):
        """2. Empty or whitespace-only JWT_SECRET_KEY is rejected."""
        monkeypatch.setenv("JWT_SECRET_KEY", empty_val)
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_jwt_secret()
        msg = str(exc_info.value)
        assert "JWT_SECRET_KEY is missing or empty" in msg

    @pytest.mark.parametrize(
        "placeholder",
        [
            "REPLACE_WITH_A_RANDOM_SECRET_AT_LEAST_32_CHARACTERS",
            "replace_with_a_random_secret_at_least_32_characters",
            "replace_with_another_placeholder_secret_min32chars",
            "your_jwt_secret_key_here_minimum_32_characters_long",
            "change_me_to_a_secure_random_key_at_least_32_chars",
            "default_jwt_secret_key_change_in_production",
            "placeholder_secret_key_for_testing_123",
            "changeme",
            "secret",
            "jwt_secret_key",
        ],
    )
    def test_placeholder_secrets_rejected(self, monkeypatch, placeholder):
        """3. Obvious placeholder and default secrets are strictly rejected."""
        monkeypatch.setenv("JWT_SECRET_KEY", placeholder)
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_jwt_secret()
        msg = str(exc_info.value)
        assert "insecure default or placeholder" in msg or "too short" in msg

    def test_secret_shorter_than_32_chars_rejected(self, monkeypatch):
        """4. Secrets shorter than 32 characters are rejected."""
        short_secret = "short_secret_under_32_chars!"
        monkeypatch.setenv("JWT_SECRET_KEY", short_secret)
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_jwt_secret()
        msg = str(exc_info.value)
        assert "too short" in msg
        assert f"({len(short_secret)} characters)" in msg
        # Confidentiality check: the raw secret string itself must NOT appear in the exception text
        assert short_secret not in msg

    def test_valid_strong_secret_accepted(self, monkeypatch):
        """5. A valid cryptographically strong secret (>= 32 chars) is accepted without error."""
        valid_secret = secrets.token_urlsafe(48)
        monkeypatch.setenv("JWT_SECRET_KEY", valid_secret)
        resolved = _resolve_jwt_secret()
        assert resolved == valid_secret
        assert len(resolved) >= 32

    def test_error_messages_never_leak_actual_secret(self, monkeypatch):
        """6. Exception messages must never log or leak actual secret content."""
        sensitive_probe = "sensitive_short_probe_123"
        monkeypatch.setenv("JWT_SECRET_KEY", sensitive_probe)
        with pytest.raises(RuntimeError) as exc_info:
            _resolve_jwt_secret()
        error_text = str(exc_info.value)
        assert sensitive_probe not in error_text


class TestJwtAuthenticationFunctionality:
    """Verifies that JWT generation, decoding, expiry and authentication continue to function properly."""

    def test_token_generation_and_decoding(self):
        """JWT access token can be encoded and decoded correctly using the active JWT_SECRET_KEY."""
        user_mock = {
            "id": "usr_test_123",
            "email": "testuser@viorabills.com",
            "role": "staff",
            "full_name": "Test User",
            "token_version": 1,
        }
        token = create_access_token(user_mock)
        assert isinstance(token, str) and len(token) > 20

        decoded = jwt.decode(token, JWT_SECRET_KEY, algorithms=[JWT_ALGORITHM])
        assert decoded["sub"] == "usr_test_123"
        assert decoded["email"] == "testuser@viorabills.com"
        assert decoded["role"] == "staff"
        assert decoded["token_version"] == 1

    def test_expired_token_rejected(self):
        """Expired JWT tokens are rejected with 401 Unauthorized."""
        user_mock = {
            "id": "usr_expired_123",
            "email": "expired@viorabills.com",
            "role": "staff",
        }
        token = create_access_token(user_mock, expires_delta=timedelta(seconds=-10))
        res = client.get("/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert res.status_code == 401
        assert "expired" in res.json()["detail"].lower()

    def test_tampered_token_rejected(self):
        """Tokens signed with a different key or altered payload are rejected with 401 Unauthorized."""
        fake_secret = "different_secret_key_used_to_forge_token_min_32_chars!"
        forged_token = jwt.encode(
            {"sub": "attacker", "email": "admin@viorabills.com", "role": "admin", "exp": datetime.now(timezone.utc) + timedelta(hours=1)},
            fake_secret,
            algorithm="HS256",
        )
        res = client.get("/auth/me", headers={"Authorization": f"Bearer {forged_token}"})
        assert res.status_code == 401
        assert "invalid" in res.json()["detail"].lower()

    def test_active_environment_jwt_secret_is_valid(self):
        """The currently loaded runtime JWT_SECRET_KEY must meet all security requirements."""
        assert JWT_SECRET_KEY is not None
        assert len(JWT_SECRET_KEY) >= 32
        assert JWT_SECRET_KEY.lower() not in main.INSECURE_JWT_PLACEHOLDERS
