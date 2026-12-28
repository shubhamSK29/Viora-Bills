"""
backend/routers/health.py – Application & MongoDB replica-set health endpoints.
"""
from fastapi import APIRouter
from pymongo.errors import PyMongoError

from core.database import client, get_replica_set_status

router = APIRouter(tags=["Health"])


@router.get("/health")
def health_check():
    try:
        client.admin.command("ping")
        rs_status = get_replica_set_status()
        return {
            "status": "healthy",
            "application": "Viora Bills",
            "database": "connected",
            "replica_set": rs_status.get("set_name"),
            "transactions_supported": rs_status.get("transactions_supported", False),
        }
    except PyMongoError:
        return {
            "status": "unhealthy",
            "application": "Viora Bills",
            "database": "disconnected",
            "replica_set": None,
            "transactions_supported": False,
        }
