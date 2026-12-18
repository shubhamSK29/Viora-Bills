"""
Phase 1 Financial Integrity & Payment Safety Test Suite.

Covers:
A. Cheque overpayment prevention & concurrent cheque clearing
B. Dashboard "Total Revenue (Invoiced)" vs Payments Received vs Pending Receivables
C. Fractional quantities (up to 3 decimal places)
D. Decimal arithmetic & ROUND_HALF_UP rounding policy
E. CGST / SGST splitting & GST reconciliation
F. Backend idempotency protection for payment submissions
"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
import uuid

import pytest
from fastapi.testclient import TestClient

import main
from money import (
    to_decimal,
    round_money,
    parse_quantity,
    calculate_invoice_taxes_decimal,
)


def _create_test_customer(api_client: TestClient, headers: dict, state: str = "Maharashtra") -> str:
    res = api_client.post(
        "/customers",
        headers=headers,
        json={
            "name": f"Phase1 Cust {uuid.uuid4().hex[:6]}",
            "email": f"p1_{uuid.uuid4().hex[:8]}@example.com",
            "phone": "9876543210",
            "address": "123 Business Park",
            "state": state,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _create_test_product(api_client: TestClient, headers: dict, price: float = 100.0, gst_rate: float = 18.0) -> str:
    res = api_client.post(
        "/products",
        headers=headers,
        json={
            "name": f"Phase1 Prod {uuid.uuid4().hex[:6]}",
            "sku": f"SKU-{uuid.uuid4().hex[:8].upper()}",
            "price": price,
            "gst_rate": gst_rate,
            "unit": "kg",
            "stock": 1000,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _create_test_invoice(
    api_client: TestClient,
    headers: dict,
    customer_id: str,
    product_id: str,
    quantity: float = 10,
    discount: float = 0.0,
    place_of_supply: str = "Maharashtra",
) -> dict:
    res = api_client.post(
        "/invoices",
        headers=headers,
        json={
            "customer_id": customer_id,
            "items": [{"product_id": product_id, "quantity": quantity}],
            "discount": discount,
            "place_of_supply": place_of_supply,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


# ==============================================================================
# D & E. Unit Tests: Decimal, ROUND_HALF_UP, Fractional Quantities, GST Splitting
# ==============================================================================
def test_decimal_conversion_and_round_half_up():
    assert to_decimal("12.345") == Decimal("12.345")
    assert round_money("2.675") == Decimal("2.68")
    assert round_money("2.674") == Decimal("2.67")
    assert round_money("0.005") == Decimal("0.01")
    with pytest.raises(ValueError):
        to_decimal("NaN")
    with pytest.raises(ValueError):
        to_decimal("Infinity")
    with pytest.raises(ValueError):
        to_decimal("abc")


def test_parse_quantity_validation():
    assert parse_quantity(1) == Decimal("1")
    assert parse_quantity(2.5) == Decimal("2.5")
    assert parse_quantity(2.75) == Decimal("2.75")
    assert parse_quantity(1.125) == Decimal("1.125")
    assert parse_quantity("0.250") == Decimal("0.250")

    for bad in [0, -1, -0.5, 1.1234, 0.0001, "NaN", "Infinity", "abc"]:
        with pytest.raises(ValueError):
            parse_quantity(bad)


def test_gst_cgst_sgst_reconciliation_edge_cases():
    # Odd-paisa GST case: 1 * 100.50 @ 5% GST = 5.025 -> 5.03
    # CGST = round_half_up(5.03 / 2) = 2.52; SGST = 5.03 - 2.52 = 2.51 => 2.52 + 2.51 == 5.03 exactly!
    calc = calculate_invoice_taxes_decimal(
        items_raw=[{
            "product_id": "p1",
            "product_name": "Item",
            "unit": "kg",
            "quantity": 1,
            "unit_price": 100.50,
            "gst_rate": 5,
        }],
        discount=0,
        place_of_supply="Maharashtra",
        company_state="Maharashtra",
    )
    assert calc["gst_amount"] == 5.03
    assert calc["cgst_amount"] == 2.52
    assert calc["sgst_amount"] == 2.51
    assert round_money(Decimal(str(calc["cgst_amount"])) + Decimal(str(calc["sgst_amount"]))) == Decimal("5.03")
    assert calc["igst_amount"] == 0.0
    assert calc["total_amount"] == 105.53

    # Inter-state IGST with fractional quantity & discount
    calc_igst = calculate_invoice_taxes_decimal(
        items_raw=[{
            "product_id": "p1",
            "product_name": "Item",
            "unit": "kg",
            "quantity": 2.75,
            "unit_price": 100.00,
            "gst_rate": 18,
        }],
        discount=25.00,
        place_of_supply="Karnataka",
        company_state="Maharashtra",
    )
    # 2.75 * 100 = 275.00 - 25.00 = 250.00 taxable; 18% IGST = 45.00; total = 295.00
    assert calc_igst["subtotal"] == 275.0
    assert calc_igst["taxable_amount"] == 250.0
    assert calc_igst["cgst_amount"] == 0.0
    assert calc_igst["sgst_amount"] == 0.0
    assert calc_igst["igst_amount"] == 45.0
    assert calc_igst["total_amount"] == 295.0


# ==============================================================================
# C. Fractional Quantities API Integration Tests
# ==============================================================================
def test_fractional_quantities_api(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)

    # Valid fractional quantities: 2.75, 1.125, 0.250, and integer 2
    for qty, expected_sub in [(2.75, 275.0), (1.125, 112.5), (0.250, 25.0), (2, 200.0)]:
        inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=qty)
        assert inv["subtotal"] == expected_sub
        assert inv["items"][0]["quantity"] == qty

    # Invalid quantities: 0, negative, >3 decimals
    for bad_qty in [0, -1.5, 1.1234]:
        res = api_client.post(
            "/invoices",
            headers=headers,
            json={
                "customer_id": cust_id,
                "items": [{"product_id": prod_id, "quantity": bad_qty}],
            },
        )
        assert res.status_code == 422, f"Expected 422 for qty={bad_qty}, got {res.status_code}"


# ==============================================================================
# A. Cheque Safety & Overpayment Prevention Tests
# ==============================================================================
def test_cheque_overpayment_prevented_and_clearing_revalidated(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)
    # 10 * 100 + 18% GST = 1180.00
    inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=10)
    inv_id = inv["id"]
    assert inv["total_amount"] == 1180.0

    # 1. Record first pending cheque for full 1180.00
    res1 = api_client.post(
        "/payments",
        headers=headers,
        json={
            "invoice_id": inv_id,
            "amount": 1180.0,
            "payment_method": "Cheque",
            "cheque_number": f"CHQ-{uuid.uuid4().hex[:6]}",
            "bank_name": "HDFC Bank",
        },
    )
    assert res1.status_code == 201, res1.text
    chq1_id = res1.json()["payment"]["id"]
    assert res1.json()["payment"]["status"] == "PENDING"
    assert res1.json()["invoice"]["balance_due"] == 1180.0
    assert res1.json()["invoice"]["status"] == "UNPAID"

    # 2. Attempt a second cheque (or cash payment) exceeding remaining available commitment (0.00)
    res2 = api_client.post(
        "/payments",
        headers=headers,
        json={
            "invoice_id": inv_id,
            "amount": 1180.0,
            "payment_method": "Cheque",
            "cheque_number": f"CHQ-{uuid.uuid4().hex[:6]}",
            "bank_name": "ICICI Bank",
        },
    )
    assert res2.status_code == 400, f"Second cheque should be rejected: {res2.text}"

    # 3. Clear cheque 1 -> balance becomes 0, status becomes PAID
    clr1 = api_client.patch(
        f"/payments/{chq1_id}/status",
        headers=headers,
        json={"new_status": "CLEARED", "reason": "Bank cleared"},
    )
    assert clr1.status_code == 200, clr1.text
    assert clr1.json()["invoice"]["balance_due"] == 0.0
    assert clr1.json()["invoice"]["amount_paid"] == 1180.0
    assert clr1.json()["invoice"]["status"] == "PAID"

    # 4. Simulate a legacy/orphan pending payment record in DB and verify clearing it is rejected
    orphan_res = main.payments_collection.insert_one({
        "invoice_id": inv_id,
        "invoice_number": inv["invoice_number"],
        "customer_id": cust_id,
        "amount": 500.0,
        "payment_method": "Cheque",
        "status": "PENDING",
        "receipt_number": f"REC-ORPHAN-{uuid.uuid4().hex[:6]}",
    })
    clr_orphan = api_client.patch(
        f"/payments/{str(orphan_res.inserted_id)}/status",
        headers=headers,
        json={"new_status": "CLEARED", "reason": "Should fail overpayment"},
    )
    assert clr_orphan.status_code == 400
    inv_after = api_client.get(f"/invoices/{inv_id}", headers=headers).json()
    assert inv_after["amount_paid"] == 1180.0
    assert inv_after["balance_due"] == 0.0


def test_concurrent_payment_attempts_cannot_overpay(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)
    inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=10)
    inv_id = inv["id"]

    def _pay_full(idx: int):
        return api_client.post(
            "/payments",
            headers=headers,
            json={
                "invoice_id": inv_id,
                "amount": 1180.0,
                "payment_method": "Cheque",
                "cheque_number": f"CONC-{idx}-{uuid.uuid4().hex[:4]}",
                "bank_name": "SBI",
            },
        )

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_pay_full, range(4)))

    created = [r for r in results if r.status_code == 201]
    rejected = [r for r in results if r.status_code in (400, 409)]
    assert len(created) == 1, f"Expected exactly 1 created, got {len(created)}: {[r.status_code for r in results]}"
    assert len(rejected) == 3


# ==============================================================================
# F. Backend Idempotency Protection Tests
# ==============================================================================
def test_payment_idempotency_and_conflict(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)
    inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=10)
    inv_id = inv["id"]

    idem_key = f"idem-{uuid.uuid4()}"
    pay_headers = {**headers, "Idempotency-Key": idem_key}
    payload = {
        "invoice_id": inv_id,
        "amount": 500.0,
        "payment_method": "Cash",
        "notes": "First installment",
    }

    r1 = api_client.post("/payments", headers=pay_headers, json=payload)
    assert r1.status_code == 201, r1.text

    # Retry with exact same key & payload -> returns same receipt & does NOT create second payment
    r2 = api_client.post("/payments", headers=pay_headers, json=payload)
    assert r2.status_code in (200, 201), r2.text
    assert r2.json()["payment"]["id"] == r1.json()["payment"]["id"]
    assert r2.json()["payment"]["receipt_number"] == r1.json()["payment"]["receipt_number"]

    count = main.payments_collection.count_documents({"invoice_id": inv_id})
    assert count == 1

    # Reuse same key with conflicting amount -> 409 Conflict
    r_conflict = api_client.post(
        "/payments",
        headers=pay_headers,
        json={**payload, "amount": 600.0},
    )
    assert r_conflict.status_code == 409

    # New key for remaining balance -> succeeds
    r_next = api_client.post(
        "/payments",
        headers={**headers, "Idempotency-Key": f"idem-{uuid.uuid4()}"},
        json={**payload, "amount": 680.0},
    )
    assert r_next.status_code == 201
    assert main.payments_collection.count_documents({"invoice_id": inv_id}) == 2


def test_concurrent_idempotent_payment_requests(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)
    inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=5)
    inv_id = inv["id"]

    idem_key = f"conc-idem-{uuid.uuid4()}"
    pay_headers = {**headers, "Idempotency-Key": idem_key}
    payload = {"invoice_id": inv_id, "amount": 200.0, "payment_method": "Cash"}

    def _submit(_):
        return api_client.post("/payments", headers=pay_headers, json=payload)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_submit, range(4)))

    assert all(r.status_code in (200, 201) for r in results), [r.status_code for r in results]
    receipt_ids = {r.json()["payment"]["id"] for r in results}
    assert len(receipt_ids) == 1
    assert main.payments_collection.count_documents({"invoice_id": inv_id}) == 1


# ==============================================================================
# B. Dashboard Revenue & Receivables Reconciliation Tests
# ==============================================================================
def test_admin_dashboard_revenue_reconciliation(api_client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    dash_before = api_client.get("/admin/dashboard", headers=headers).json()["stats"]

    cust_id = _create_test_customer(api_client, headers)
    prod_id = _create_test_product(api_client, headers, price=100.0, gst_rate=18.0)
    inv = _create_test_invoice(api_client, headers, cust_id, prod_id, quantity=10)
    inv_id = inv["id"]

    # Record a PENDING cheque (must NOT count as Payments Received!)
    chq_res = api_client.post(
        "/payments",
        headers=headers,
        json={
            "invoice_id": inv_id,
            "amount": 500.0,
            "payment_method": "Cheque",
            "cheque_number": f"DASH-{uuid.uuid4().hex[:6]}",
            "bank_name": "Axis Bank",
        },
    )
    assert chq_res.status_code == 201

    dash_mid = api_client.get("/admin/dashboard", headers=headers).json()["stats"]
    assert round(dash_mid["total_revenue"] - dash_before["total_revenue"], 2) == 1180.0
    assert dash_mid["total_revenue"] == dash_mid["total_invoiced_amount"]
    assert round(dash_mid["total_payments_received"] - dash_before["total_payments_received"], 2) == 0.0
    assert round(dash_mid["pending_payments"] - dash_before["pending_payments"], 2) == 1180.0

    # Record a Cash payment for the remaining 680.00 -> Payments Received increases by 680.00
    cash_res = api_client.post(
        "/payments",
        headers=headers,
        json={"invoice_id": inv_id, "amount": 680.0, "payment_method": "Cash"},
    )
    assert cash_res.status_code == 201

    dash_after = api_client.get("/admin/dashboard", headers=headers).json()["stats"]
    assert round(dash_after["total_payments_received"] - dash_before["total_payments_received"], 2) == 680.0
    assert round(dash_after["pending_payments"] - dash_before["pending_payments"], 2) == 500.0
