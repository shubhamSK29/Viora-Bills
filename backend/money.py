"""
Monetary, Quantity, Rounding, and GST Calculation Utilities for Viora Bills.

Rounding Policy:
- All monetary values are computed using Python `decimal.Decimal` (never binary floats).
- Intermediate line-item and tax amounts are rounded to 2 decimal places (paise) using
  `ROUND_HALF_UP` (e.g., 2.675 -> 2.68).
- Quantities support up to 3 decimal places (e.g., 1, 2.5, 2.75, 1.125, 0.250) and
  reject <= 0, NaN/Infinity, or precision > 3 decimal places.
- Intra-state GST is computed as total line GST rounded with `ROUND_HALF_UP`, then
  split into CGST = round_money(line_gst / 2) and SGST = line_gst - CGST so that
  CGST + SGST == line_gst exactly (eliminating 1-paisa discrepancies).
"""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

MONEY_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.001")
HUNDRED = Decimal("100")
TWO = Decimal("2")
ZERO = Decimal("0.00")


def to_decimal(value: Any, field_name: str = "value") -> Decimal:
    """Safely convert an int, str, float, or Decimal to a finite Decimal via str()."""
    if isinstance(value, bool):
        raise ValueError(f"Invalid numeric {field_name}: boolean is not allowed.")
    if isinstance(value, Decimal):
        d = value
    elif isinstance(value, (int, float)):
        s = str(value)
        try:
            d = Decimal(s)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid numeric {field_name}: {value}") from exc
    elif isinstance(value, str):
        s = value.strip()
        if not s:
            raise ValueError(f"{field_name} cannot be empty.")
        try:
            d = Decimal(s)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid numeric {field_name}: {value}") from exc
    else:
        raise ValueError(f"Unsupported type for {field_name}: {type(value).__name__}")

    if not d.is_finite():
        raise ValueError(f"{field_name} must be a finite number (NaN/Infinity not allowed).")
    return d


def round_money(value: Any) -> Decimal:
    """Round any numeric value to 2 decimal places using ROUND_HALF_UP."""
    d = value if isinstance(value, Decimal) else to_decimal(value, "amount")
    if not d.is_finite():
        raise ValueError("Monetary value must be finite.")
    return d.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def money_float(value: Any) -> float:
    """Round monetary value with ROUND_HALF_UP and return float for JSON/MongoDB compatibility."""
    return float(round_money(value))


def parse_quantity(value: Any) -> Decimal:
    """
    Validate and parse a quantity supporting up to 3 decimal places.
    Rejects <= 0, NaN/Infinity, non-numeric values, and > 3 decimal places.
    """
    d = to_decimal(value, "quantity")
    if d <= 0:
        raise ValueError("Quantity must be greater than 0.")
    if d != d.quantize(QTY_QUANT):
        raise ValueError("Quantity supports at most 3 decimal places.")
    return d


def qty_float(value: Any) -> float:
    """Parse quantity and return float representation preserving up to 3 decimal places."""
    return float(parse_quantity(value))


def calculate_invoice_taxes_decimal(
    items_raw: list[dict],
    discount: Any,
    place_of_supply: str,
    company_state: str,
) -> dict:
    """
    Centralized Decimal-based GST calculation engine with ROUND_HALF_UP and exact
    CGST/SGST reconciliation.
    """
    pos_clean = (place_of_supply or "").strip()
    c_state_clean = (company_state or "").strip()
    is_intra_state = (pos_clean.lower() == c_state_clean.lower()) if (pos_clean and c_state_clean) else True
    supply_type = "Intra-State" if is_intra_state else "Inter-State"

    parsed_items = []
    subtotal_dec = ZERO
    for it in items_raw:
        qty_dec = parse_quantity(it["quantity"])
        price_dec = round_money(it["unit_price"])
        gst_rate_dec = to_decimal(it["gst_rate"], "gst_rate")
        line_sub_dec = round_money(price_dec * qty_dec)
        subtotal_dec += line_sub_dec
        parsed_items.append({
            **it,
            "_qty_dec": qty_dec,
            "_price_dec": price_dec,
            "_gst_rate_dec": gst_rate_dec,
            "_line_sub_dec": line_sub_dec,
        })

    subtotal_dec = round_money(subtotal_dec)
    discount_dec = min(round_money(discount), subtotal_dec)
    if discount_dec < ZERO:
        discount_dec = ZERO
    taxable_amount_dec = round_money(subtotal_dec - discount_dec)

    invoice_items = []
    accumulated_discount = ZERO
    num_items = len(parsed_items)

    total_cgst_dec = ZERO
    total_sgst_dec = ZERO
    total_igst_dec = ZERO
    rate_map: dict[float, dict[str, Decimal]] = {}

    for i, it in enumerate(parsed_items):
        line_sub_dec = it["_line_sub_dec"]
        if subtotal_dec > ZERO and discount_dec > ZERO:
            if i == num_items - 1:
                line_disc_dec = round_money(discount_dec - accumulated_discount)
            else:
                line_disc_dec = round_money((discount_dec * line_sub_dec) / subtotal_dec)
                accumulated_discount += line_disc_dec
        else:
            line_disc_dec = ZERO

        line_taxable_dec = round_money(line_sub_dec - line_disc_dec)
        gst_rate_dec = it["_gst_rate_dec"]

        if is_intra_state:
            cgst_rate_dec = (gst_rate_dec / TWO).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            sgst_rate_dec = (gst_rate_dec - cgst_rate_dec).quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)
            igst_rate_dec = ZERO

            # Compute total line GST once, then split into CGST + SGST so CGST + SGST == line_gst exactly
            line_gst_dec = round_money((line_taxable_dec * gst_rate_dec) / HUNDRED)
            line_cgst_dec = round_money(line_gst_dec / TWO)
            line_sgst_dec = round_money(line_gst_dec - line_cgst_dec)
            line_igst_dec = ZERO
        else:
            cgst_rate_dec = ZERO
            sgst_rate_dec = ZERO
            igst_rate_dec = gst_rate_dec.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)

            line_cgst_dec = ZERO
            line_sgst_dec = ZERO
            line_igst_dec = round_money((line_taxable_dec * igst_rate_dec) / HUNDRED)
            line_gst_dec = line_igst_dec

        line_total_dec = round_money(line_taxable_dec + line_gst_dec)

        total_cgst_dec += line_cgst_dec
        total_sgst_dec += line_sgst_dec
        total_igst_dec += line_igst_dec

        rate_key = float(gst_rate_dec)
        if rate_key not in rate_map:
            rate_map[rate_key] = {
                "taxable_amount": ZERO,
                "cgst_amount": ZERO,
                "sgst_amount": ZERO,
                "igst_amount": ZERO,
                "tax_amount": ZERO,
            }
        rate_map[rate_key]["taxable_amount"] += line_taxable_dec
        rate_map[rate_key]["cgst_amount"] += line_cgst_dec
        rate_map[rate_key]["sgst_amount"] += line_sgst_dec
        rate_map[rate_key]["igst_amount"] += line_igst_dec
        rate_map[rate_key]["tax_amount"] += line_gst_dec

        invoice_items.append({
            "product_id": it["product_id"],
            "product_name": it["product_name"],
            "unit": it["unit"],
            "quantity": float(it["_qty_dec"]),
            "unit_price": float(it["_price_dec"]),
            "gst_rate": rate_key,
            "subtotal": float(line_sub_dec),
            "discount": float(line_disc_dec),
            "taxable_amount": float(line_taxable_dec),
            "cgst_rate": float(cgst_rate_dec),
            "cgst_amount": float(line_cgst_dec),
            "sgst_rate": float(sgst_rate_dec),
            "sgst_amount": float(line_sgst_dec),
            "igst_rate": float(igst_rate_dec),
            "igst_amount": float(line_igst_dec),
            "gst_amount": float(line_gst_dec),
            "total": float(line_total_dec),
        })

    total_cgst_dec = round_money(total_cgst_dec)
    total_sgst_dec = round_money(total_sgst_dec)
    total_igst_dec = round_money(total_igst_dec)
    total_gst_dec = round_money(total_cgst_dec + total_sgst_dec + total_igst_dec)
    total_amount_dec = round_money(taxable_amount_dec + total_gst_dec)

    rate_summary = [
        {
            "gst_rate": r_val,
            "taxable_amount": float(round_money(vals["taxable_amount"])),
            "cgst_amount": float(round_money(vals["cgst_amount"])),
            "sgst_amount": float(round_money(vals["sgst_amount"])),
            "igst_amount": float(round_money(vals["igst_amount"])),
            "tax_amount": float(round_money(vals["tax_amount"])),
        }
        for r_val, vals in sorted(rate_map.items(), key=lambda x: x[0])
    ]

    tax_breakdown = {
        "supply_type": supply_type,
        "place_of_supply": pos_clean,
        "company_state": c_state_clean,
        "is_intra_state": is_intra_state,
        "subtotal": float(subtotal_dec),
        "discount": float(discount_dec),
        "taxable_amount": float(taxable_amount_dec),
        "cgst_amount": float(total_cgst_dec),
        "sgst_amount": float(total_sgst_dec),
        "igst_amount": float(total_igst_dec),
        "total_gst": float(total_gst_dec),
        "total_amount": float(total_amount_dec),
        "rate_summary": rate_summary,
    }

    return {
        "items": invoice_items,
        "subtotal": float(subtotal_dec),
        "discount": float(discount_dec),
        "taxable_amount": float(taxable_amount_dec),
        "cgst_amount": float(total_cgst_dec),
        "sgst_amount": float(total_sgst_dec),
        "igst_amount": float(total_igst_dec),
        "gst_amount": float(total_gst_dec),
        "total_amount": float(total_amount_dec),
        "tax_breakdown": tax_breakdown,
    }
