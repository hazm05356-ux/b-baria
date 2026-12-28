import json
import os
import re
import requests
from flask import Blueprint, flash, redirect, render_template, request, url_for
from blueprints.admin import admin_required
from db import get_db, get_setting, row_to_order

courier_bp = Blueprint("courier", __name__)

STEADFAST_BASE = "https://portal.packzy.com/api/v1"
FINAL_COURIER_STATES = {"delivered", "cancelled", "returned"}


def _save_setting(key: str, value: str) -> None:
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value),
        )


def _normalize_bd_phone(raw_phone: str) -> str:
    digits = re.sub(r"\D+", "", raw_phone or "")
    if digits.startswith("880") and len(digits) == 13:
        digits = "0" + digits[3:]
    return digits


def _steadfast_headers() -> dict | None:
    api_key = (
        get_setting("courier_api_key", "")
        or os.environ.get("STEADFAST_API_KEY", "")
    ).strip()
    secret_key = (
        get_setting("courier_secret_key", "")
        or os.environ.get("STEADFAST_SECRET_KEY", "")
    ).strip()
    if not api_key or not secret_key:
        return None
    return {
        "Api-Key": api_key,
        "Secret-Key": secret_key,
        "Content-Type": "application/json",
    }


def _map_steadfast_status(raw_status: str) -> str:
    st = (raw_status or "").lower().strip()
    if st in ("delivered", "delivered_approval_pending"):
        return "delivered"
    if st in ("cancelled", "cancelled_approval_pending", "returned"):
        return "cancelled"
    if st in ("in_review", "pending", "pending_pickup"):
        return "confirmed"
    if st in ("hold", "partial_delivered", "unknown", "in_transit"):
        return "shipped"
    return ""


def _classify_http_error(status_code: int, message: str) -> str:
    msg = (message or "").strip() or f"HTTP {status_code}"
    if status_code in (401, 403):
        return f"AUTH_{status_code}: {msg}"
    if status_code in (400, 422):
        return f"VALIDATION_{status_code}: {msg}"
    if status_code == 429:
        return f"RATE_LIMIT_429: {msg}"
    if status_code >= 500:
        return f"COURIER_DOWN_{status_code}: {msg}"
    return f"HTTP_{status_code}: {msg}"


@courier_bp.route("/admin/courier", methods=["GET"])
@admin_required
def courier_settings():
    api_key = (
        get_setting("courier_api_key", "")
        or os.environ.get("STEADFAST_API_KEY", "")
    ).strip()
    secret_key = (
        get_setting("courier_secret_key", "")
        or os.environ.get("STEADFAST_SECRET_KEY", "")
    ).strip()
    provider = "steadfast"
    enabled = get_setting("courier_enabled", "0") == "1"

    masked_api = f"••••••{api_key[-4:]}" if len(api_key) >= 4 else ""
    masked_secret = f"••••••{secret_key[-4:]}" if len(secret_key) >= 4 else ""

    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM orders
            WHERE consignment_id != '' OR courier_error != ''
            ORDER BY id DESC LIMIT 50
            """
        ).fetchall()

    return render_template(
        "courier.html",
        provider=provider,
        enabled=enabled,
        mock_mode=False,
        masked_api=masked_api,
        masked_secret=masked_secret,
        has_keys=bool(api_key and secret_key),
        logs=[row_to_order(r) for r in rows],
    )


@courier_bp.route("/admin/courier/settings", methods=["POST"])
@admin_required
def save_courier_settings():
    enabled = "1" if request.form.get("courier_enabled") == "1" else "0"
    new_api_key = request.form.get("courier_api_key", "").strip()
    new_secret_key = request.form.get("courier_secret_key", "").strip()

    _save_setting("courier_provider", "steadfast")
    _save_setting("courier_enabled", enabled)
    if new_api_key:
        _save_setting("courier_api_key", new_api_key)
    if new_secret_key:
        _save_setting("courier_secret_key", new_secret_key)

    flash("Production courier settings saved.", "success")
    return redirect(url_for("courier.courier_settings"))


@courier_bp.route("/admin/orders/<int:order_id>/courier/book", methods=["POST"])
@admin_required
def book_courier(order_id: int):
    if get_setting("courier_enabled", "0") != "1":
        flash("Auto-book is disabled. Enable it in Courier settings.", "error")
        return redirect(request.referrer or url_for("admin.dashboard"))

    headers = _steadfast_headers()
    if not headers:
        flash("Steadfast API Key and Secret Key are required.", "error")
        return redirect(url_for("courier.courier_settings"))

    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            flash("Order not found.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        if (row["consignment_id"] or "").strip():
            flash(
                f"Order #{order_id} already booked ({row['tracking_code']}).",
                "error",
            )
            return redirect(request.referrer or url_for("admin.dashboard"))

        phone = _normalize_bd_phone(row["customer_phone"] or "")
        address = (row["shipping_address"] or "").strip()
        name = (row["customer_name"] or "").strip()
        cod_amount = int(row["total"] or 0)

        if not name or len(phone) != 11 or not phone.startswith("01") or not address:
            err_msg = "VALIDATION_LOCAL: Invalid recipient name, 11-digit BD phone, or address"
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg[:250], order_id),
            )
            flash(f"Order #{order_id} failed validation before booking.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        items = []
        try:
            items = json.loads(row["items_json"] or "[]")
        except Exception:
            items = []
        item_summary = ", ".join(
            f"{it.get('title', 'Item')} x{it.get('qty', 1)}" for it in items
        )
        full_note = " | ".join(x for x in [row["note"] or "", item_summary] if x)[:400]

        payload = {
            "invoice": str(row["id"]),
            "recipient_name": name,
            "recipient_phone": phone,
            "recipient_address": address,
            "cod_amount": cod_amount,
            "note": full_note,
        }

        try:
            resp = requests.post(
                f"{STEADFAST_BASE}/create_order",
                headers=headers,
                json=payload,
                timeout=15,
            )
            data = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
        except requests.Timeout:
            err_msg = "TIMEOUT: Steadfast did not respond within 15s"
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg, order_id),
            )
            flash(f"Order #{order_id} timed out. Retry safe.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))
        except requests.RequestException as exc:
            err_msg = f"NETWORK: {str(exc)[:220]}"
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg[:250], order_id),
            )
            flash(f"Network error booking Order #{order_id}. Retry safe.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        consignment = data.get("consignment") if isinstance(data, dict) else None
        cid = str((consignment or {}).get("consignment_id") or "").strip()
        trk = str((consignment or {}).get("tracking_code") or "").strip()
        st = str((consignment or {}).get("status") or "in_review").strip()

        if resp.status_code == 200 and int(data.get("status") or 0) == 200 and cid and trk:
            conn.execute(
                """
                UPDATE orders SET
                    status = 'confirmed',
                    courier_name = 'steadfast',
                    consignment_id = ?,
                    tracking_code = ?,
                    courier_status = ?,
                    courier_error = '',
                    courier_booked_at = datetime('now')
                WHERE id = ?
                """,
                (cid, trk, st, order_id),
            )
            flash(f"Order #{order_id} booked on Steadfast. TRK: {trk}", "success")
        else:
            raw_msg = str(
                data.get("message")
                or data.get("errors")
                or resp.text
                or f"HTTP {resp.status_code}"
            )
            err_msg = _classify_http_error(resp.status_code, raw_msg)[:250]
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg, order_id),
            )
            flash(f"Booking failed: {err_msg}", "error")

    return redirect(request.referrer or url_for("admin.dashboard"))


@courier_bp.route("/admin/orders/<int:order_id>/courier/sync", methods=["POST"])
@admin_required
def sync_courier_status(order_id: int):
    headers = _steadfast_headers()
    if not headers:
        flash("Steadfast API keys missing.", "error")
        return redirect(request.referrer or url_for("admin.dashboard"))

    with get_db() as conn:
        row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
        if not row:
            flash("Order not found.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        tracking_code = (row["tracking_code"] or "").strip()
        if not tracking_code or tracking_code.upper().startswith("MOCK-"):
            flash("No valid live tracking code on this order.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        current_courier_status = (row["courier_status"] or "").lower().strip()
        if current_courier_status in FINAL_COURIER_STATES:
            return redirect(request.referrer or url_for("admin.dashboard"))

        try:
            resp = requests.get(
                f"{STEADFAST_BASE}/status_by_trackingcode/{tracking_code}",
                headers=headers,
                timeout=12,
            )
            data = (
                resp.json()
                if resp.headers.get("content-type", "").startswith("application/json")
                else {}
            )
        except requests.RequestException as exc:
            err_msg = f"SYNC_NETWORK: {str(exc)[:220]}"
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg[:250], order_id),
            )
            flash(f"Sync failed for Order #{order_id}.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        if resp.status_code != 200:
            err_msg = _classify_http_error(resp.status_code, str(data.get("message") or ""))[:250]
            conn.execute(
                "UPDATE orders SET courier_error = ? WHERE id = ?",
                (err_msg, order_id),
            )
            flash(f"Sync failed: {err_msg}", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        delivery_status = str(data.get("delivery_status") or "").strip()
        if not delivery_status:
            flash("Courier returned empty status.", "error")
            return redirect(request.referrer or url_for("admin.dashboard"))

        mapped = _map_steadfast_status(delivery_status)
        if mapped:
            conn.execute(
                "UPDATE orders SET courier_status = ?, status = ?, courier_error = '' WHERE id = ?",
                (delivery_status, mapped, order_id),
            )
        else:
            conn.execute(
                "UPDATE orders SET courier_status = ?, courier_error = '' WHERE id = ?",
                (delivery_status, order_id),
            )
        flash(f"Order #{order_id} synced: {delivery_status}", "success")

    return redirect(request.referrer or url_for("admin.dashboard"))
