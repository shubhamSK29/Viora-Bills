"""
test_production_readiness_transactions.py – Isolated MongoDB Replica-Set Transaction,
Fenced Concurrency, Durable Webhook Lifecycle, and GSTIN Mod-36 Checksum Tests.

Spins up an isolated user-space mongod replica set on port 27018 in a temporary directory.
Never touches the user's local `viora_bills` database on port 27017.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
import hashlib
import hmac
import json
import os
import shutil
import subprocess
import tempfile
import time
import uuid
from unittest.mock import patch

from bson import ObjectId
from fastapi.testclient import TestClient
import pytest
from pymongo import MongoClient

import core.database as core_db
from core.gst import compute_gstin_check_digit, validate_and_normalize_gstin
import main


MONGOD_EXE = r"C:\Program Files\MongoDB\Server\9.0\bin\mongod.exe"
ISOLATED_PORT = 27018
ISOLATED_REPL_SET = "rs_viora_test"


@pytest.fixture(scope="module")
def isolated_replica_set():
    if not os.path.exists(MONGOD_EXE):
        pytest.skip(f"mongod.exe not found at {MONGOD_EXE}")

    tmp_dir = tempfile.mkdtemp(prefix="viora_rs_test_")
    log_path = os.path.join(tmp_dir, "mongod.log")
    proc = subprocess.Popen(
        [
            MONGOD_EXE,
            "--replSet", ISOLATED_REPL_SET,
            "--port", str(ISOLATED_PORT),
            "--bind_ip", "127.0.0.1",
            "--dbpath", tmp_dir,
            "--logpath", log_path,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    rs_client = None
    orig_refs = {}
    try:
        # Wait for mongod to accept direct connections and initiate single-node replica set
        init_client = MongoClient(f"mongodb://127.0.0.1:{ISOLATED_PORT}/", directConnection=True, serverSelectionTimeoutMS=5000)
        for _ in range(30):
            try:
                init_client.admin.command("ping")
                break
            except Exception:
                time.sleep(0.25)
        init_client.admin.command(
            "replSetInitiate",
            {"_id": ISOLATED_REPL_SET, "members": [{"_id": 0, "host": f"127.0.0.1:{ISOLATED_PORT}"}]},
        )

        # Wait until primary is elected
        rs_client = MongoClient(
            f"mongodb://127.0.0.1:{ISOLATED_PORT}/?replicaSet={ISOLATED_REPL_SET}",
            serverSelectionTimeoutMS=5000,
        )
        for _ in range(40):
            try:
                hello = rs_client.admin.command("hello")
                if hello.get("isWritablePrimary") and hello.get("setName") == ISOLATED_REPL_SET:
                    break
            except Exception:
                pass
            time.sleep(0.25)
        init_client.close()

        test_db = rs_client["viora_bills_isolated_test"]

        # Swap collection bindings in core_db and main cleanly for the duration of this module
        coll_names = [
            "customers_collection", "products_collection", "invoices_collection",
            "payments_collection", "company_settings_collection", "counters_collection",
            "users_collection", "customer_invitations_collection", "notifications_collection",
            "audit_logs_collection", "orders_collection", "carts_collection",
            "otps_collection", "payment_schedules_collection", "payment_idempotency_collection",
            "email_delivery_logs_collection", "webhook_events_collection",
        ]
        orig_refs["core_client"] = core_db.client
        orig_refs["core_db"] = core_db.db
        orig_refs["main_client"] = main.client
        orig_refs["main_db"] = main.db

        core_db.client = rs_client
        core_db.db = test_db
        main.client = rs_client
        main.db = test_db

        for attr in coll_names:
            orig_refs[attr] = getattr(main, attr)
            coll_obj = test_db[attr.replace("_collection", "")]
            if attr == "otps_collection":
                coll_obj = test_db["email_otps"]
            setattr(core_db, attr, coll_obj)
            setattr(main, attr, coll_obj)

        main.setup_database_indexes()
        main.bootstrap_users()

        # Ensure an active admin user exists in the isolated DB for API tests
        admin_email = "rs_admin@viorabills.com"
        if not main.users_collection.find_one({"email": admin_email}):
            main.users_collection.insert_one({
                "email": admin_email,
                "password_hash": main.password_hasher.hash("RsAdmin@12345"),
                "role": "admin",
                "full_name": "RS Test Admin",
                "is_active": True,
                "token_version": 1,
            })

        yield TestClient(main.app), admin_email, "RsAdmin@12345"
    finally:
        # Restore original DB references
        if orig_refs:
            core_db.client = orig_refs["core_client"]
            core_db.db = orig_refs["core_db"]
            main.client = orig_refs["main_client"]
            main.db = orig_refs["main_db"]
            for k, v in orig_refs.items():
                if k.endswith("_collection"):
                    setattr(core_db, k, v)
                    setattr(main, k, v)
        if rs_client:
            rs_client.close()
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _auth_headers(client: TestClient, email: str, password: str) -> dict:
    res = client.post("/auth/login", json={"email": email, "password": password})
    assert res.status_code == 200, res.text
    return {"Authorization": f"Bearer {res.json()['access_token']}"}


def _create_invoice(client: TestClient, headers: dict, price: float = 1000.0) -> str:
    uid = uuid.uuid4().hex[:6]
    c = client.post("/customers", headers=headers, json={"name": f"RS Cust {uid}", "state": "Maharashtra"}).json()
    p = client.post("/products", headers=headers, json={"name": f"RS Prod {uid}", "price": price, "unit": "PCS", "gst_rate": 18.0}).json()
    inv = client.post("/invoices", headers=headers, json={"customer_id": c["id"], "items": [{"product_id": p["id"], "quantity": 1}]}).json()
    return inv["id"]


def test_replica_set_health_and_transaction_support(isolated_replica_set):
    client, _, _ = isolated_replica_set
    assert core_db.supports_transactions() is True
    h = client.get("/health").json()
    assert h["status"] == "healthy"
    assert h["replica_set"] == ISOLATED_REPL_SET
    assert h["transactions_supported"] is True


def test_acid_transaction_rollback_leaves_zero_orphaned_payments(isolated_replica_set):
    client, email, pwd = isolated_replica_set
    headers = _auth_headers(client, email, pwd)
    inv_id = _create_invoice(client, headers, price=1000.0)

    # Simulate DB failure inside recalculate_invoice_payment_status after payment insert
    with patch.object(main, "recalculate_invoice_payment_status", side_effect=RuntimeError("Simulated mid-tx DB failure")):
        with pytest.raises(RuntimeError):
            client.post("/payments", headers=headers, json={"invoice_id": inv_id, "amount": 500.0, "payment_method": "Cash"})

    # Transaction must have rolled back completely: 0 payments recorded, balance untouched
    assert main.payments_collection.count_documents({"invoice_id": inv_id}) == 0
    inv = client.get(f"/invoices/{inv_id}", headers=headers).json()
    assert inv["balance_due"] == 1180.0
    assert inv["amount_paid"] == 0.0
    assert inv["status"] == "UNPAID"


def test_fenced_lock_rejects_stale_worker_after_lease_expiry(isolated_replica_set):
    client, email, pwd = isolated_replica_set
    headers = _auth_headers(client, email, pwd)
    inv_id = _create_invoice(client, headers, price=500.0)
    inv_oid = ObjectId(inv_id)

    # Worker A acquires lease 1
    lease_a = main.acquire_invoice_db_lock(inv_oid, lease_seconds=10.0)
    # Simulate Worker A pausing past lease expiration
    main.invoices_collection.update_one(
        {"_id": inv_oid},
        {"$set": {"payment_lock_until": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat()}},
    )
    # Worker B acquires newer lease 2
    lease_b = main.acquire_invoice_db_lock(inv_oid, lease_seconds=10.0)
    assert lease_b.seq > lease_a.seq

    # Stale Worker A attempts fenced verification -> rejected with HTTP 409
    with pytest.raises(main.HTTPException) as exc:
        main.verify_and_renew_invoice_db_lock(inv_oid, lease_a)
    assert exc.value.status_code == 409

    # Stale Worker A attempts fenced invoice recalculation -> rejected with HTTP 409
    with pytest.raises(main.HTTPException) as exc2:
        main.recalculate_invoice_payment_status(inv_oid, lock_lease=lease_a)
    assert exc2.value.status_code == 409

    # Stale Worker A cannot release Worker B's lock
    main.release_invoice_db_lock(inv_oid, lease_a)
    doc = main.invoices_collection.find_one({"_id": inv_oid})
    assert doc.get("payment_lock_owner") == lease_b.token

    # Cleanup Worker B's lock
    main.release_invoice_db_lock(inv_oid, lease_b)


def test_concurrent_cheque_clearances_in_replica_set(isolated_replica_set):
    client, email, pwd = isolated_replica_set
    headers = _auth_headers(client, email, pwd)
    inv_id = _create_invoice(client, headers, price=1000.0)

    # Insert 2 legacy-style PENDING cheques for ₹1180 each directly to test concurrent clearing guard
    now_iso = datetime.now(timezone.utc).isoformat()
    c1_id = str(main.payments_collection.insert_one({
        "invoice_id": inv_id, "amount": 1180.0, "payment_method": "Cheque", "status": "PENDING", "created_at": now_iso
    }).inserted_id)
    c2_id = str(main.payments_collection.insert_one({
        "invoice_id": inv_id, "amount": 1180.0, "payment_method": "Cheque", "status": "PENDING", "created_at": now_iso
    }).inserted_id)

    def _clear(pid):
        return client.patch(f"/payments/{pid}/status", headers=headers, json={"new_status": "CLEARED"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_clear, [c1_id, c2_id]))

    ok = [r for r in results if r.status_code == 200]
    fail = [r for r in results if r.status_code in (400, 409)]
    assert len(ok) == 1
    assert len(fail) == 1
    inv = client.get(f"/invoices/{inv_id}", headers=headers).json()
    assert inv["amount_paid"] == 1180.0
    assert inv["balance_due"] == 0.0


def test_durable_webhook_failure_then_retry_and_duplicate_skip(isolated_replica_set, monkeypatch):
    client, email, pwd = isolated_replica_set
    headers = _auth_headers(client, email, pwd)
    inv_id = _create_invoice(client, headers, price=1000.0)

    wh_secret = "whsec_durable_test_secret"
    monkeypatch.setattr(main, "RAZORPAY_WEBHOOK_SECRET", wh_secret)

    evt_id = f"evt_dur_{uuid.uuid4().hex[:8]}"
    pay_id = f"pay_dur_{uuid.uuid4().hex[:8]}"
    payload = {
        "id": evt_id,
        "event": "payment.captured",
        "payload": {"payment": {"entity": {"id": pay_id, "order_id": "order_dur", "amount": 50000, "notes": {"invoice_id": inv_id}}}},
    }
    raw = json.dumps(payload).encode("utf-8")
    sig = hmac.new(wh_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()

    # 1. First delivery fails mid-transaction -> webhook marked FAILED (NOT COMPLETED!)
    with patch.object(main, "recalculate_invoice_payment_status", side_effect=RuntimeError("Transient outage")):
        r_fail = client.post("/payments/card/webhook", content=raw, headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig})
    assert r_fail.status_code == 500
    wh_doc = main.webhook_events_collection.find_one({"_id": evt_id})
    assert wh_doc["status"] == "FAILED"
    assert main.payments_collection.count_documents({"gateway_payment_id": pay_id}) == 0

    # 2. Retry succeeds -> payment recorded, balance updated, webhook marked COMPLETED
    r_ok = client.post("/payments/card/webhook", content=raw, headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig})
    assert r_ok.status_code == 200
    assert r_ok.json()["status"] == "ok"
    wh_doc2 = main.webhook_events_collection.find_one({"_id": evt_id})
    assert wh_doc2["status"] == "COMPLETED"
    assert client.get(f"/invoices/{inv_id}", headers=headers).json()["balance_due"] == 680.0

    # 3. Subsequent duplicate delivery -> skipped as already_processed
    r_dup = client.post("/payments/card/webhook", content=raw, headers={"Content-Type": "application/json", "X-Razorpay-Signature": sig})
    assert r_dup.status_code == 200
    assert r_dup.json()["status"] == "already_processed"
    assert client.get(f"/invoices/{inv_id}", headers=headers).json()["balance_due"] == 680.0


def test_gstin_mod36_checksum_validation():
    # Valid checksums
    assert compute_gstin_check_digit("27AABCU9603R1Z") == "N"
    g, sc, st = validate_and_normalize_gstin("27AABCU9603R1ZN")
    assert g == "27AABCU9603R1ZN" and sc == "27" and st == "Maharashtra"

    assert compute_gstin_check_digit("07AAAAA0000A1Z") == "4"
    g2, sc2, st2 = validate_and_normalize_gstin("07AAAAA0000A1Z4")
    assert g2 == "07AAAAA0000A1Z4" and sc2 == "07" and st2 == "Delhi"

    # Regex-matching but invalid checksum digit -> HTTP 422
    with pytest.raises(main.HTTPException) as exc:
        validate_and_normalize_gstin("27AABCU9603R1ZM")
    assert exc.value.status_code == 422
    assert "checksum" in exc.value.detail.lower()
