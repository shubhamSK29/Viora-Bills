"""
backend/core/database.py – Shared MongoDB client, collections, replica-set detection,
and ACID transaction helper for Viora Bills.
"""
import logging
import os
from typing import Any, Callable, Optional, TypeVar

from pymongo import MongoClient
from pymongo.client_session import ClientSession
from pymongo.errors import PyMongoError, OperationFailure

logger = logging.getLogger("viora_bills")

MONGODB_URL = os.getenv("MONGODB_URL", "mongodb://127.0.0.1:27017/")
MONGODB_DB_NAME = os.getenv("MONGODB_DB_NAME", "viora_bills")

client = MongoClient(MONGODB_URL, serverSelectionTimeoutMS=3000)
db = client[MONGODB_DB_NAME]

customers_collection = db["customers"]
products_collection = db["products"]
invoices_collection = db["invoices"]
payments_collection = db["payments"]
company_settings_collection = db["company_settings"]
counters_collection = db["counters"]
users_collection = db["users"]
customer_invitations_collection = db["customer_invitations"]
notifications_collection = db["notifications"]
audit_logs_collection = db["audit_logs"]
orders_collection = db["orders"]
carts_collection = db["carts"]
otps_collection = db["email_otps"]
payment_schedules_collection = db["payment_schedules"]
payment_idempotency_collection = db["payment_idempotency"]
email_delivery_logs_collection = db["email_delivery_logs"]
webhook_events_collection = db["webhook_events"]

T = TypeVar("T")
_standalone_warned = False


def get_replica_set_status() -> dict[str, Any]:
    """
    Query MongoDB topology to determine whether replica-set ACID transactions are supported.
    Never claims transaction support on a standalone MongoDB node.
    """
    try:
        info = db.command("hello")
        set_name = info.get("setName")
        is_primary = bool(info.get("isWritablePrimary", False))
        max_wire = int(info.get("maxWireVersion", 0) or 0)
        tx_supported = bool(set_name) and is_primary and max_wire >= 7
        return {
            "connected": True,
            "is_replica_set": bool(set_name),
            "set_name": set_name,
            "is_writable_primary": is_primary,
            "transactions_supported": tx_supported,
        }
    except PyMongoError as exc:
        return {
            "connected": False,
            "is_replica_set": False,
            "set_name": None,
            "is_writable_primary": False,
            "transactions_supported": False,
            "error": str(exc),
        }


def supports_transactions() -> bool:
    """Return True only when connected to a writable MongoDB replica-set primary."""
    return bool(get_replica_set_status().get("transactions_supported", False))


def run_in_transaction(
    operation: Callable[[Optional[ClientSession]], T],
    *,
    allow_standalone_fallback: bool = True,
) -> T:
    """
    Execute `operation(session)` inside a MongoDB ACID multi-document transaction with
    automatic PyMongo retry handling for TransientTransactionError and UnknownTransactionCommitResult
    when connected to a replica set.

    When running on standalone MongoDB (`setName: None`) and `allow_standalone_fallback=True`,
    executes `operation(None)` so callers can fall back to fenced single-document operations.
    """
    global _standalone_warned
    if supports_transactions():
        with client.start_session() as session:
            return session.with_transaction(operation)

    if not allow_standalone_fallback:
        raise RuntimeError(
            "MongoDB multi-document transactions require a replica-set deployment (setName configured)."
        )

    if not _standalone_warned:
        logger.warning(
            "[DB] MongoDB is running in standalone mode (no replica set); "
            "multi-document ACID transactions are inactive. Configure replSetName for production."
        )
        _standalone_warned = True

    try:
        return operation(None)
    except OperationFailure as exc:
        if "Transaction numbers are only allowed" in str(exc):
            raise RuntimeError("MongoDB transactions require a replica set.") from exc
        raise
