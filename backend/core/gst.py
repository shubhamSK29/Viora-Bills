"""
backend/core/gst.py – Official Indian GSTIN format, state-code, and mod-36 checksum validation.
"""
import re
from typing import Optional
from fastapi import HTTPException

INDIAN_STATES = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
}

GSTIN_REGEX = r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$"
GSTIN_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def _clean_optional(val: Optional[str]) -> Optional[str]:
    if val is None:
        return None
    cleaned = val.strip()
    return cleaned if cleaned else None


def compute_gstin_check_digit(first_14: str) -> str:
    """
    Compute the official 15th GSTIN check digit using the Indian GSTN mod-36 algorithm.
    Input must be the first 14 uppercase alphanumeric characters of a GSTIN.
    """
    if len(first_14) != 14:
        raise ValueError("first_14 must be exactly 14 characters.")
    total = 0
    for idx, ch in enumerate(first_14.upper()):
        val = GSTIN_CHARSET.index(ch)
        factor = 1 if idx % 2 == 0 else 2
        prod = val * factor
        quotient, remainder = divmod(prod, 36)
        total += quotient + remainder
    check_val = (36 - (total % 36)) % 36
    return GSTIN_CHARSET[check_val]


def validate_and_normalize_gstin(
    gstin: Optional[str],
    state_code: Optional[str] = None,
    state: Optional[str] = None,
) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """
    Validate Indian 15-character GSTIN:
    1. Regex format (2-digit state + 10-char PAN + entity + Z + check digit)
    2. State code prefix consistency
    3. Official mod-36 checksum digit (15th character)
    """
    if not gstin:
        clean_code = _clean_optional(state_code)
        if clean_code and len(clean_code) == 1:
            clean_code = f"0{clean_code}"
        clean_st = _clean_optional(state)
        if not clean_st and clean_code:
            clean_st = INDIAN_STATES.get(clean_code)
        return None, clean_code, clean_st

    gstin = gstin.strip().upper()
    if not re.fullmatch(GSTIN_REGEX, gstin):
        raise HTTPException(
            status_code=422,
            detail="Invalid GSTIN format. Expected 15 characters (e.g. 27AABCU9603R1ZN).",
        )

    expected_check = compute_gstin_check_digit(gstin[:14])
    if gstin[14] != expected_check:
        raise HTTPException(
            status_code=422,
            detail=f"Invalid GSTIN checksum digit. Expected '{expected_check}', got '{gstin[14]}'.",
        )

    gst_prefix = gstin[:2]
    clean_code = _clean_optional(state_code)
    if clean_code:
        if len(clean_code) == 1:
            clean_code = f"0{clean_code}"
        if clean_code != gst_prefix:
            raise HTTPException(
                status_code=422,
                detail=f"State code '{clean_code}' does not match GSTIN state prefix '{gst_prefix}'.",
            )
    else:
        clean_code = gst_prefix

    clean_st = _clean_optional(state)
    if not clean_st:
        clean_st = INDIAN_STATES.get(clean_code)

    return gstin, clean_code, clean_st
