"""
test_razorpay_integration.py – Comprehensive automated tests for Razorpay gateway
test/live mode detection, signature verification, idempotency, overpayment protection,
and webhook lifecycle (captured, authorized/delayed, failed, duplicate).
"""
import hmac
import hashlib
import json
import uuid
import pytest

import main
from test_payment_module import create_sample_invoice


def _sign_checkout(secret: str, order_id: str, payment_id: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _sign_webhook(secret: str, raw_body: bytes) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()


class TestRazorpayModeAndConfig:
    """Tests test/live mode detection and secret protection."""

    def test_missing_or_placeholder_credentials_disables_gateway(self, api_client, staff_headers, admin_headers, monkeypatch):
        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]

        for key_id, key_sec in [
            ("", ""),
            ("rzp_test_REPLACE_WITH_TEST_KEY_ID", "replace_secret"),
        ]:
            monkeypatch.setattr(main, "RAZORPAY_KEY_ID", key_id)
            monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", key_sec)

            cfg = api_client.get("/payments/card/config", headers=staff_headers)
            assert cfg.status_code == 200
            data = cfg.json()
            assert data["is_configured"] is False
            assert data["mode"] == "unconfigured"
            assert data["is_test_mode"] is False
            assert data["key_id"] is None
            assert "key_secret" not in data

            order_res = api_client.post(
                "/payments/card/create-order",
                json={"invoice_id": inv_id, "amount": 50.0},
                headers=staff_headers,
            )
            assert order_res.status_code == 503

    def test_test_mode_detection(self, api_client, staff_headers, admin_headers, monkeypatch):
        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        test_secret = "rzp_test_secret_never_exposed_12345"

        monkeypatch.setattr(main, "RAZORPAY_KEY_ID", "rzp_test_abc123xyz")
        monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", test_secret)

        cfg = api_client.get("/payments/card/config", headers=staff_headers)
        assert cfg.status_code == 200
        cfg_data = cfg.json()
        assert cfg_data["is_configured"] is True
        assert cfg_data["mode"] == "test"
        assert cfg_data["is_test_mode"] is True
        assert cfg_data["key_id"] == "rzp_test_abc123xyz"
        assert test_secret not in json.dumps(cfg_data)

        order_res = api_client.post(
            "/payments/card/create-order",
            json={"invoice_id": inv_id, "amount": 100.0},
            headers=staff_headers,
        )
        assert order_res.status_code == 200
        order_data = order_res.json()
        assert order_data["mode"] == "test"
        assert order_data["is_test_mode"] is True
        assert order_data["amount_paise"] == 10000
        assert test_secret not in json.dumps(order_data)

    def test_live_mode_detection(self, api_client, staff_headers, admin_headers, monkeypatch):
        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        live_secret = "rzp_live_secret_never_exposed_99999"

        monkeypatch.setattr(main, "RAZORPAY_KEY_ID", "rzp_live_prod987xyz")
        monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", live_secret)

        cfg = api_client.get("/payments/card/config", headers=staff_headers)
        assert cfg.status_code == 200
        cfg_data = cfg.json()
        assert cfg_data["is_configured"] is True
        assert cfg_data["mode"] == "live"
        assert cfg_data["is_test_mode"] is False
        assert live_secret not in json.dumps(cfg_data)

        order_res = api_client.post(
            "/payments/card/create-order",
            json={"invoice_id": inv_id, "amount": 100.0},
            headers=staff_headers,
        )
        assert order_res.status_code == 200
        order_data = order_res.json()
        assert order_data["mode"] == "live"
        assert order_data["is_test_mode"] is False
        assert live_secret not in json.dumps(order_data)


class TestRazorpayVerificationAndOverpayment:
    """Tests checkout verification, signature rejection, duplicate prevention, and overpayment guards."""

    def test_invalid_signature_rejected(self, api_client, staff_headers, admin_headers, monkeypatch):
        monkeypatch.setattr(main, "RAZORPAY_KEY_ID", "rzp_test_sig_check")
        monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", "secret_for_sig_test_only")

        inv = create_sample_invoice(api_client, admin_headers)
        res = api_client.post(
            "/payments/card/verify",
            json={
                "invoice_id": inv["invoice_id"],
                "order_id": "order_rzp_fake",
                "payment_id": f"pay_fake_{uuid.uuid4().hex[:6]}",
                "signature": "0000deadbeef",
                "amount": 50.0,
            },
            headers=staff_headers,
        )
        assert res.status_code == 400
        assert "Invalid payment gateway signature" in res.json()["detail"]

    def test_successful_verification_and_duplicate_idempotency(self, api_client, staff_headers, admin_headers, monkeypatch):
        secret = "secret_verify_dup_test_123"
        monkeypatch.setattr(main, "RAZORPAY_KEY_ID", "rzp_test_verify_123")
        monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", secret)

        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        bal_before = api_client.get(f"/invoices/{inv_id}", headers=staff_headers).json()["balance_due"]

        order = api_client.post(
            "/payments/card/create-order",
            json={"invoice_id": inv_id, "amount": 200.0},
            headers=staff_headers,
        ).json()
        pay_id = f"pay_ok_{uuid.uuid4().hex[:8]}"
        sig = _sign_checkout(secret, order["order_id"], pay_id)

        payload = {
            "invoice_id": inv_id,
            "order_id": order["order_id"],
            "payment_id": pay_id,
            "signature": sig,
            "amount": 200.0,
            "idempotency_key": f"card-idem-{uuid.uuid4().hex[:8]}",
        }
        r1 = api_client.post("/payments/card/verify", json=payload, headers=staff_headers)
        assert r1.status_code == 200
        assert r1.json()["payment"]["status"] == "SUCCESS"
        assert r1.json()["invoice"]["balance_due"] == round(bal_before - 200.0, 2)

        # Replay exact same idempotency_key and payment_id -> must not double charge
        r2 = api_client.post("/payments/card/verify", json=payload, headers=staff_headers)
        assert r2.status_code == 200
        inv_after = api_client.get(f"/invoices/{inv_id}", headers=staff_headers).json()
        assert inv_after["balance_due"] == round(bal_before - 200.0, 2)

        # Replay with NEW idempotency_key but SAME gateway payment_id -> gateway_payment_id deduplication catches it
        payload2 = dict(payload)
        payload2["idempotency_key"] = f"card-idem-{uuid.uuid4().hex[:8]}"
        r3 = api_client.post("/payments/card/verify", json=payload2, headers=staff_headers)
        assert r3.status_code == 200
        assert "idempotent" in r3.json()["message"].lower()
        inv_after2 = api_client.get(f"/invoices/{inv_id}", headers=staff_headers).json()
        assert inv_after2["balance_due"] == round(bal_before - 200.0, 2)

    def test_overpayment_blocked_with_pending_cheque_commitments(self, api_client, staff_headers, admin_headers, monkeypatch):
        secret = "secret_overpay_test_123"
        monkeypatch.setattr(main, "RAZORPAY_KEY_ID", "rzp_test_overpay_123")
        monkeypatch.setattr(main, "RAZORPAY_KEY_SECRET", secret)

        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        total = api_client.get(f"/invoices/{inv_id}", headers=staff_headers).json()["total_amount"]

        # Record a PENDING cheque for half the invoice
        half = round(total / 2.0, 2)
        cheque_res = api_client.post(
            "/payments",
            json={
                "invoice_id": inv_id,
                "amount": half,
                "payment_method": "Cheque",
                "cheque_number": "998877",
                "bank_name": "SBI",
                "cheque_date": "2026-12-25",
            },
            headers=staff_headers,
        )
        assert cheque_res.status_code == 201

        # Creating a card order for the FULL total must be rejected because half is committed
        order_fail = api_client.post(
            "/payments/card/create-order",
            json={"invoice_id": inv_id, "amount": total},
            headers=staff_headers,
        )
        assert order_fail.status_code == 400
        assert "exceeds available balance" in order_fail.json()["detail"]

        # Verifying a forged-amount card payment for FULL total must also be rejected
        pay_id = f"pay_over_{uuid.uuid4().hex[:8]}"
        sig = _sign_checkout(secret, "order_over", pay_id)
        verify_fail = api_client.post(
            "/payments/card/verify",
            json={
                "invoice_id": inv_id,
                "order_id": "order_over",
                "payment_id": pay_id,
                "signature": sig,
                "amount": total,
            },
            headers=staff_headers,
        )
        assert verify_fail.status_code == 400
        assert "exceeds available balance" in verify_fail.json()["detail"]


class TestRazorpayWebhooks:
    """Tests webhook signature verification, duplicate events, failed payments, and delayed capture."""

    def test_webhook_failed_payment_does_not_reduce_balance(self, api_client, admin_headers, monkeypatch):
        wh_secret = "whsec_fail_test_123"
        monkeypatch.setattr(main, "RAZORPAY_WEBHOOK_SECRET", wh_secret)

        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        bal_before = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()["balance_due"]

        pay_id = f"pay_fail_{uuid.uuid4().hex[:8]}"
        evt = {
            "id": f"evt_fail_{uuid.uuid4().hex[:8]}",
            "event": "payment.failed",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": f"order_fail_{uuid.uuid4().hex[:6]}",
                        "amount": 50000,
                        "notes": {"invoice_id": inv_id},
                    }
                }
            },
        }
        raw = json.dumps(evt).encode("utf-8")
        sig = _sign_webhook(wh_secret, raw)

        res = api_client.post(
            "/payments/card/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig},
        )
        assert res.status_code == 200
        assert res.json()["status"] == "ok"

        # Balance must remain completely unchanged
        inv_after = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()
        assert inv_after["balance_due"] == bal_before
        assert inv_after["status"] == "UNPAID"

        # Failed payment record is stored with status FAILED
        rec = main.payments_collection.find_one({"gateway_payment_id": pay_id})
        assert rec is not None
        assert rec["status"] == "FAILED"

    def test_webhook_delayed_capture_authorized_then_captured_and_duplicate(self, api_client, admin_headers, monkeypatch):
        wh_secret = "whsec_delay_test_123"
        monkeypatch.setattr(main, "RAZORPAY_WEBHOOK_SECRET", wh_secret)

        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        bal_before = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()["balance_due"]

        pay_id = f"pay_delay_{uuid.uuid4().hex[:8]}"
        order_id = f"order_delay_{uuid.uuid4().hex[:6]}"

        # 1. payment.authorized -> PENDING_VERIFICATION (balance not yet marked paid)
        evt_auth = {
            "id": f"evt_auth_{uuid.uuid4().hex[:8]}",
            "event": "payment.authorized",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": order_id,
                        "amount": 15000,  # ₹150.00
                        "notes": {"invoice_id": inv_id},
                    }
                }
            },
        }
        raw_auth = json.dumps(evt_auth).encode("utf-8")
        res_auth = api_client.post(
            "/payments/card/webhook",
            content=raw_auth,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": _sign_webhook(wh_secret, raw_auth)},
        )
        assert res_auth.status_code == 200
        rec_auth = main.payments_collection.find_one({"gateway_payment_id": pay_id})
        assert rec_auth is not None
        assert rec_auth["status"] == "PENDING_VERIFICATION"
        inv_mid = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()
        assert inv_mid["balance_due"] == bal_before

        # 2. payment.captured -> transitions existing payment to SUCCESS and reduces balance by ₹150.00
        evt_cap = {
            "id": f"evt_cap_{uuid.uuid4().hex[:8]}",
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": order_id,
                        "amount": 15000,
                        "notes": {"invoice_id": inv_id},
                    }
                }
            },
        }
        raw_cap = json.dumps(evt_cap).encode("utf-8")
        sig_cap = _sign_webhook(wh_secret, raw_cap)
        res_cap = api_client.post(
            "/payments/card/webhook",
            content=raw_cap,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig_cap},
        )
        assert res_cap.status_code == 200
        assert res_cap.json()["status"] == "ok"

        rec_cap = main.payments_collection.find_one({"gateway_payment_id": pay_id})
        assert rec_cap["status"] == "SUCCESS"
        inv_after = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()
        assert inv_after["balance_due"] == round(bal_before - 150.0, 2)

        # 3. Duplicate webhook delivery -> already_processed, balance unchanged
        res_dup = api_client.post(
            "/payments/card/webhook",
            content=raw_cap,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig_cap},
        )
        assert res_dup.status_code == 200
        assert res_dup.json()["status"] == "already_processed"
        assert api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()["balance_due"] == round(bal_before - 150.0, 2)

    def test_webhook_overpayment_rejected(self, api_client, admin_headers, monkeypatch):
        wh_secret = "whsec_overpay_123"
        monkeypatch.setattr(main, "RAZORPAY_WEBHOOK_SECRET", wh_secret)

        inv = create_sample_invoice(api_client, admin_headers)
        inv_id = inv["invoice_id"]
        bal_before = api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()["balance_due"]

        pay_id = f"pay_wh_over_{uuid.uuid4().hex[:8]}"
        evt_over = {
            "id": f"evt_over_{uuid.uuid4().hex[:8]}",
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": pay_id,
                        "order_id": "order_wh_over",
                        "amount": int((bal_before + 500.0) * 100),
                        "notes": {"invoice_id": inv_id},
                    }
                }
            },
        }
        raw = json.dumps(evt_over).encode("utf-8")
        res = api_client.post(
            "/payments/card/webhook",
            content=raw,
            headers={"Content-Type": "application/json", "X-Razorpay-Signature": _sign_webhook(wh_secret, raw)},
        )
        assert res.status_code == 200
        assert main.payments_collection.find_one({"gateway_payment_id": pay_id}) is None
        assert api_client.get(f"/invoices/{inv_id}", headers=admin_headers).json()["balance_due"] == bal_before
