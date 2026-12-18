"""
Regression tests for HIGH-01, HIGH-02, and HIGH-03 security remediations.
"""
from datetime import datetime, timezone, timedelta
import uuid
from unittest.mock import patch

import pytest
from bson import ObjectId
from fastapi.testclient import TestClient

import main

client = TestClient(main.app)


def test_high01_verify_otp_and_set_password_excludes_password_hash(monkeypatch):
    """HIGH-01: /auth/verify-otp-and-set-password must never return password_hash."""
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ALLOW_DEV_OTP_PREVIEW", "true")

    email = f"sec_inv_{uuid.uuid4().hex[:8]}@example.com"
    tok = f"sec-tok-{uuid.uuid4().hex}"
    cust_res = main.customers_collection.insert_one({
        "name": "Sec Invite Cust",
        "email": email,
        "state": "Maharashtra",
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    cust_id = str(cust_res.inserted_id)
    main.customer_invitations_collection.insert_one({
        "token": tok,
        "email": email,
        "customer_id": cust_id,
        "customer_name": "Sec Invite Cust",
        "status": "PENDING",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "expires_at": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
    })

    try:
        with patch.object(main, "is_smtp_configured", return_value=False):
            otp_res = client.post("/auth/send-otp", json={"email": email, "purpose": "VERIFICATION"})
        assert otp_res.status_code == 200, otp_res.text
        raw_otp = otp_res.json().get("dev_otp")
        assert raw_otp and len(raw_otp) == 6

        set_res = client.post("/auth/verify-otp-and-set-password", json={
            "email": email,
            "otp": raw_otp,
            "token": tok,
            "password": "StrongSecPassword@123",
            "full_name": "Sec Invite Cust",
        })
        assert set_res.status_code == 200, set_res.text
        body = set_res.json()
        assert "password_hash" not in body
        assert "hashed_otp" not in body
        assert body["email"] == email
        assert body["role"] == "customer"

        # Login with the newly set password must succeed and not leak password_hash
        login_res = client.post("/auth/login", json={"email": email, "password": "StrongSecPassword@123"})
        assert login_res.status_code == 200, login_res.text
        assert "password_hash" not in login_res.json().get("user", {})
    finally:
        main.users_collection.delete_many({"email": email})
        main.customers_collection.delete_many({"_id": ObjectId(cust_id)})
        main.customer_invitations_collection.delete_many({"token": tok})
        main.otps_collection.delete_many({"email": email})


def test_high03_dev_otp_preview_matrix(monkeypatch):
    """HIGH-03: Dev OTP preview is disabled by default and never enabled in production/staging/unset."""
    # 1. Both unset -> False
    monkeypatch.delenv("ALLOW_DEV_OTP_PREVIEW", raising=False)
    monkeypatch.delenv("ENVIRONMENT", raising=False)
    assert main.is_dev_otp_allowed() is False

    # 2. Staging with ALLOW_DEV_OTP_PREVIEW=true -> False
    monkeypatch.setenv("ENVIRONMENT", "staging")
    monkeypatch.setenv("ALLOW_DEV_OTP_PREVIEW", "true")
    assert main.is_dev_otp_allowed() is False

    # 3. Production with ALLOW_DEV_OTP_PREVIEW=true -> False
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOW_DEV_OTP_PREVIEW", "true")
    assert main.is_dev_otp_allowed() is False

    # 4. Development without ALLOW_DEV_OTP_PREVIEW -> False
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("ALLOW_DEV_OTP_PREVIEW", raising=False)
    assert main.is_dev_otp_allowed() is False

    # 5. Development + explicit opt-in -> True
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ALLOW_DEV_OTP_PREVIEW", "true")
    assert main.is_dev_otp_allowed() is True

    # 6. API endpoint check with production mode -> dev_otp is None
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ALLOW_DEV_OTP_PREVIEW", "false")
    test_email = f"prod_otp_{uuid.uuid4().hex[:6]}@example.com"
    try:
        with patch.object(main, "is_smtp_configured", return_value=False):
            r1 = client.post("/auth/send-registration-otp", json={"email": test_email, "full_name": "Prod Test"})
            r2 = client.post("/auth/forgot-password", json={"email": test_email})
        assert r1.status_code == 200
        assert r1.json().get("dev_otp") is None
        assert r2.status_code == 200
        assert r2.json().get("dev_otp") is None
    finally:
        main.otps_collection.delete_many({"email": test_email})


def test_high02_jwt_secret_and_bootstrap_safety(monkeypatch):
    """HIGH-02: Missing/weak JWT secret fails safely in prod; bootstrap does not overwrite existing users."""
    # Missing secret in production -> RuntimeError
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        main._resolve_jwt_secret()

    # Placeholder secret in production -> RuntimeError
    monkeypatch.setenv("JWT_SECRET_KEY", "REPLACE_WITH_A_RANDOM_SECRET_AT_LEAST_32_CHARACTERS")
    with pytest.raises(RuntimeError):
        main._resolve_jwt_secret()

    # Missing secret in development -> RuntimeError (strict requirement across all environments)
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        main._resolve_jwt_secret()

    # Bootstrap must not overwrite existing user passwords or create demo users when SEED_DEMO_USERS=false
    monkeypatch.delenv("SEED_DEMO_USERS", raising=False)
    existing_admin = main.users_collection.find_one({"role": "admin", "is_active": True})
    if existing_admin:
        orig_hash = existing_admin.get("password_hash")
        monkeypatch.setenv("ADMIN_EMAIL", existing_admin["email"])
        monkeypatch.setenv("ADMIN_PASSWORD", "DifferentAttemptedPassword@999")
        main.bootstrap_users()
        refreshed = main.users_collection.find_one({"_id": existing_admin["_id"]})
        assert refreshed.get("password_hash") == orig_hash
