"""
test_notifications_isolation.py – Comprehensive automated test suite for notification privacy,
user-level and role-level isolation, and IDOR protection.
"""
import uuid
import pytest
from fastapi.testclient import TestClient
from main import (
    notifications_collection,
    users_collection,
    customers_collection,
    create_notification,
)
from conftest import _ensure_and_login


@pytest.fixture
def user_a_headers(api_client: TestClient):
    uid = uuid.uuid4().hex[:8]
    email = f"user_a_{uid}@notiftest.com"
    data = _ensure_and_login(api_client, email, "Pass@12345", "customer", f"Customer A {uid}")
    return {"Authorization": f"Bearer {data['access_token']}", "user_data": data["user"]}


@pytest.fixture
def user_b_headers(api_client: TestClient):
    uid = uuid.uuid4().hex[:8]
    email = f"user_b_{uid}@notiftest.com"
    data = _ensure_and_login(api_client, email, "Pass@12345", "customer", f"Customer B {uid}")
    return {"Authorization": f"Bearer {data['access_token']}", "user_data": data["user"]}


@pytest.fixture
def staff_user_headers(api_client: TestClient):
    uid = uuid.uuid4().hex[:8]
    email = f"staff_{uid}@notiftest.com"
    data = _ensure_and_login(api_client, email, "Pass@12345", "staff", f"Staff {uid}")
    return {"Authorization": f"Bearer {data['access_token']}", "user_data": data["user"]}


@pytest.fixture
def admin_user_headers(api_client: TestClient):
    uid = uuid.uuid4().hex[:8]
    email = f"admin_{uid}@notiftest.com"
    data = _ensure_and_login(api_client, email, "Pass@12345", "admin", f"Admin {uid}")
    return {"Authorization": f"Bearer {data['access_token']}", "user_data": data["user"]}


class TestNotificationIsolationAndIDOR:
    """Tests verifying privacy, role isolation, and anti-IDOR protections."""

    def test_customer_cannot_see_other_customer_notifications(
        self, api_client: TestClient, user_a_headers: dict, user_b_headers: dict
    ):
        user_a = user_a_headers["user_data"]
        user_b = user_b_headers["user_data"]

        headers_a = {"Authorization": user_a_headers["Authorization"]}
        headers_b = {"Authorization": user_b_headers["Authorization"]}

        # Create targeted notifications
        notif_a_title = f"Private Invoice for User A {uuid.uuid4().hex[:6]}"
        create_notification(
            title=notif_a_title,
            message="Your invoice is ready for download.",
            recipient_role="customer",
            customer_id=user_a.get("customer_id"),
            recipient_user_id=user_a["id"],
            notification_type="invoice",
        )

        notif_b_title = f"Private Invoice for User B {uuid.uuid4().hex[:6]}"
        create_notification(
            title=notif_b_title,
            message="Your invoice is ready for download.",
            recipient_role="customer",
            customer_id=user_b.get("customer_id"),
            recipient_user_id=user_b["id"],
            notification_type="invoice",
        )

        # User A fetches notifications
        res_a = api_client.get("/notifications", headers=headers_a)
        assert res_a.status_code == 200
        titles_a = [item["title"] for item in res_a.json()["items"]]
        assert notif_a_title in titles_a
        assert notif_b_title not in titles_a

        # User B fetches notifications
        res_b = api_client.get("/notifications", headers=headers_b)
        assert res_b.status_code == 200
        titles_b = [item["title"] for item in res_b.json()["items"]]
        assert notif_b_title in titles_b
        assert notif_a_title not in titles_b

    def test_idor_prevention_on_read_and_delete(
        self, api_client: TestClient, user_a_headers: dict, user_b_headers: dict
    ):
        user_a = user_a_headers["user_data"]
        headers_a = {"Authorization": user_a_headers["Authorization"]}
        headers_b = {"Authorization": user_b_headers["Authorization"]}

        # Create notification for User A
        create_notification(
            title=f"Secret Alert User A {uuid.uuid4().hex[:6]}",
            message="Sensitive private billing detail.",
            recipient_role="customer",
            customer_id=user_a.get("customer_id"),
            recipient_user_id=user_a["id"],
        )

        # Retrieve User A's notification ID
        res_a = api_client.get("/notifications", headers=headers_a)
        notif_a = res_a.json()["items"][0]
        notif_id = notif_a["id"]

        # 1. User B attempts to read User A's notification by ID -> 403 Forbidden
        view_res = api_client.get(f"/notifications/{notif_id}", headers=headers_b)
        assert view_res.status_code == 403
        assert "Access denied" in view_res.json()["detail"]

        # 2. User B attempts to mark User A's notification as read -> 403 Forbidden
        mark_res = api_client.put(f"/notifications/{notif_id}/read", headers=headers_b)
        assert mark_res.status_code == 403
        assert "Access denied" in mark_res.json()["detail"]

        # Verify notification remains unread
        doc = notifications_collection.find_one({"_id": notif_a["_id"] if "_id" in notif_a else None})
        # If serialized document converted _id to id, fetch by str ID
        from bson import ObjectId
        doc = notifications_collection.find_one({"_id": ObjectId(notif_id)})
        assert doc["is_read"] is False

        # 3. User B attempts to delete User A's notification -> 403 Forbidden
        del_res = api_client.delete(f"/notifications/{notif_id}", headers=headers_b)
        assert del_res.status_code == 403
        assert "Access denied" in del_res.json()["detail"]

        # 4. User A can view, mark as read, and delete their own notification
        owner_view = api_client.get(f"/notifications/{notif_id}", headers=headers_a)
        assert owner_view.status_code == 200

        owner_read = api_client.put(f"/notifications/{notif_id}/read", headers=headers_a)
        assert owner_read.status_code == 200

        owner_del = api_client.delete(f"/notifications/{notif_id}", headers=headers_a)
        assert owner_del.status_code == 200

        # After deletion, should return 404
        post_del = api_client.get(f"/notifications/{notif_id}", headers=headers_a)
        assert post_del.status_code == 404

    def test_customer_cannot_see_staff_or_admin_notifications(
        self,
        api_client: TestClient,
        user_a_headers: dict,
        staff_user_headers: dict,
        admin_user_headers: dict,
    ):
        headers_cust = {"Authorization": user_a_headers["Authorization"]}
        headers_staff = {"Authorization": staff_user_headers["Authorization"]}
        headers_admin = {"Authorization": admin_user_headers["Authorization"]}

        staff_title = f"Internal Staff Task {uuid.uuid4().hex[:6]}"
        create_notification(
            title=staff_title,
            message="Please review pending UPI receipt.",
            recipient_role="staff",
        )

        admin_title = f"Executive Admin Alert {uuid.uuid4().hex[:6]}"
        create_notification(
            title=admin_title,
            message="Critical company settings changed.",
            recipient_role="admin",
        )

        # Customer must NOT see staff or admin notifications
        res_cust = api_client.get("/notifications", headers=headers_cust)
        cust_titles = [i["title"] for i in res_cust.json()["items"]]
        assert staff_title not in cust_titles
        assert admin_title not in cust_titles

        # Staff can see staff notification, but NOT admin-only alert
        res_staff = api_client.get("/notifications", headers=headers_staff)
        staff_titles = [i["title"] for i in res_staff.json()["items"]]
        assert staff_title in staff_titles
        assert admin_title not in staff_titles

        # Admin can see both staff and admin broadcasts
        res_admin = api_client.get("/notifications", headers=headers_admin)
        admin_titles = [i["title"] for i in res_admin.json()["items"]]
        assert admin_title in admin_titles
        assert staff_title in admin_titles

    def test_unread_count_badge_is_strictly_user_scoped(
        self, api_client: TestClient, user_a_headers: dict, user_b_headers: dict
    ):
        user_a = user_a_headers["user_data"]
        user_b = user_b_headers["user_data"]

        headers_a = {"Authorization": user_a_headers["Authorization"]}
        headers_b = {"Authorization": user_b_headers["Authorization"]}

        # Mark all existing as read first for clean baseline
        api_client.put("/notifications/read-all", headers=headers_a)
        api_client.put("/notifications/read-all", headers=headers_b)

        assert api_client.get("/notifications", headers=headers_a).json()["unread_count"] == 0
        assert api_client.get("/notifications", headers=headers_b).json()["unread_count"] == 0

        # Create 2 unread notifications for User A
        create_notification(
            title=f"User A Msg 1 {uuid.uuid4().hex[:4]}",
            message="Test unread 1",
            recipient_role="customer",
            customer_id=user_a.get("customer_id"),
            recipient_user_id=user_a["id"],
        )
        create_notification(
            title=f"User A Msg 2 {uuid.uuid4().hex[:4]}",
            message="Test unread 2",
            recipient_role="customer",
            customer_id=user_a.get("customer_id"),
            recipient_user_id=user_a["id"],
        )

        # User A unread count must be 2; User B must remain 0
        assert api_client.get("/notifications", headers=headers_a).json()["unread_count"] == 2
        assert api_client.get("/notifications", headers=headers_b).json()["unread_count"] == 0

        # User B calling read-all does not affect User A
        api_client.put("/notifications/read-all", headers=headers_b)
        assert api_client.get("/notifications", headers=headers_a).json()["unread_count"] == 2

        # User A calling read-all clears only User A's unread count
        api_client.put("/notifications/read-all", headers=headers_a)
        assert api_client.get("/notifications", headers=headers_a).json()["unread_count"] == 0

    def test_untrusted_query_param_spoofing_prevented(
        self, api_client: TestClient, user_a_headers: dict, user_b_headers: dict
    ):
        user_b = user_b_headers["user_data"]
        headers_a = {"Authorization": user_a_headers["Authorization"]}

        # Create private notification for User B
        notif_b_title = f"User B Private Record {uuid.uuid4().hex[:6]}"
        create_notification(
            title=notif_b_title,
            message="Private data for User B.",
            recipient_role="customer",
            customer_id=user_b.get("customer_id"),
            recipient_user_id=user_b["id"],
        )

        # User A sends request attempting to spoof recipient_user_id and customer_id via query params
        spoofed_url = f"/notifications?recipient_user_id={user_b['id']}&customer_id={user_b.get('customer_id')}&role=admin"
        res = api_client.get(spoofed_url, headers=headers_a)
        assert res.status_code == 200
        titles = [i["title"] for i in res.json()["items"]]
        assert notif_b_title not in titles, "Spoofed query parameters leaked another user's notifications!"
