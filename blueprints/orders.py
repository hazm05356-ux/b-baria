import json
from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from db import PHONE_PATTERN, get_db, normalize_phone, row_to_order

orders_bp = Blueprint("orders", __name__)


def remember_order(order_id: int) -> None:
    saved = [int(x) for x in session.get("my_order_ids", []) if str(x).isdigit()]
    if order_id not in saved:
        saved.insert(0, int(order_id))
    session["my_order_ids"] = saved[:25]
    session.modified = True


def _redirect_cart_target():
    for endpoint in ("storefront.cart", "orders.cart_view"):
        try:
            return redirect(url_for(endpoint))
        except Exception:
            continue
    return redirect("/cart")


def _find_cart_index(cart: list[dict], raw_index: str, raw_product_id: str) -> int | None:
    if raw_index.isdigit():
        idx = int(raw_index)
        if 0 <= idx < len(cart):
            return idx
    if raw_product_id.isdigit():
        pid = int(raw_product_id)
        for i, item in enumerate(cart):
            if int(item.get("product_id", -1)) == pid:
                return i
    return None


def _cart_total_qty(cart: list[dict]) -> int:
    total = 0
    for item in cart:
        try:
            total += max(0, int(item.get("qty", 1)))
        except (TypeError, ValueError):
            total += 1
    return total


def _parse_non_negative_int(raw_val: str | None, default: int = 0) -> int:
    cleaned = "".join(ch for ch in str(raw_val or "") if ch.isdigit())
    if not cleaned:
        return default
    return max(0, int(cleaned))


def _resolve_delivery_charge(product_row, zone: str, raw_charge: str | None) -> tuple[str, int]:
    if int(product_row["free_delivery"] or 0) == 1:
        return "free", 0

    clean_zone = (zone or "").strip().lower()
    inside = product_row["delivery_inside_dhaka"]
    outside = product_row["delivery_outside_dhaka"]

    if clean_zone == "outside_dhaka":
        if outside is not None:
            return "outside_dhaka", max(0, int(outside))
        return "outside_dhaka", _parse_non_negative_int(raw_charge, 0)

    if inside is not None:
        return "inside_dhaka", max(0, int(inside))
    return "inside_dhaka", _parse_non_negative_int(raw_charge, 0)


@orders_bp.route("/cart/update", methods=["POST"])
def cart_update():
    cart = session.get("cart", [])
    if not isinstance(cart, list) or not cart:
        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return jsonify({"ok": True, "cart_count": 0, "items": []})
        return _redirect_cart_target()

    cart = [dict(i) for i in cart if isinstance(i, dict)]
    action = (request.form.get("action") or "").strip().lower()
    raw_index = (request.form.get("index") or "").strip()
    raw_product_id = (request.form.get("product_id") or "").strip()
    idx = _find_cart_index(cart, raw_index, raw_product_id)

    updated_qty = 0
    if idx is not None:
        item = dict(cart[idx])
        pid = int(item.get("product_id", 0))
        current_qty = max(1, int(item.get("qty", 1)))

        if action == "inc":
            with get_db() as conn:
                row = conn.execute(
                    "SELECT stock FROM products WHERE id = ? AND active = 1",
                    (pid,),
                ).fetchone()
            max_stock = int(row["stock"]) if row and row["stock"] is not None else current_qty + 1
            if current_qty + 1 > max_stock:
                updated_qty = current_qty
                if request.headers.get("X-Requested-With") != "XMLHttpRequest":
                    flash("Maximum available stock reached.", "error")
            else:
                item["qty"] = current_qty + 1
                cart[idx] = item
                updated_qty = item["qty"]
                session["cart"] = cart
                session.modified = True
        elif action == "dec":
            if current_qty > 1:
                item["qty"] = current_qty - 1
                cart[idx] = item
                updated_qty = item["qty"]
            else:
                cart.pop(idx)
                updated_qty = 0
            session["cart"] = cart
            session.modified = True
        elif action == "meta":
            color = (request.form.get("color") or "").strip()
            size = (request.form.get("size") or "").strip()
            if color:
                item["color"] = color
            if size:
                item["size"] = size
            cart[idx] = item
            updated_qty = current_qty
            session["cart"] = cart
            session.modified = True

    total_qty = _cart_total_qty(cart)
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({"ok": True, "cart_count": total_qty, "qty": updated_qty, "items": cart})

    return _redirect_cart_target()


@orders_bp.route("/cart/remove", methods=["POST"])
def cart_remove():
    action = (request.form.get("action") or request.form.get("mode") or "remove").strip().lower()
    is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"

    if action == "clear":
        session["cart"] = []
        session.modified = True
        if is_ajax:
            return jsonify({"ok": True, "cart_count": 0, "qty": 0, "items": []})
        flash("Cart cleared.", "success")
        return _redirect_cart_target()

    cart = session.get("cart", [])
    if not isinstance(cart, list) or not cart:
        if is_ajax:
            return jsonify({"ok": True, "cart_count": 0, "qty": 0, "items": []})
        flash("Cart is already empty.", "info")
        return _redirect_cart_target()

    cart = [dict(i) for i in cart if isinstance(i, dict)]
    raw_index = (request.form.get("index") or "").strip()
    raw_product_id = (request.form.get("product_id") or "").strip()
    target_idx = _find_cart_index(cart, raw_index, raw_product_id)

    removed = False
    if target_idx is not None:
        cart.pop(target_idx)
        removed = True
        session["cart"] = cart
        session.modified = True
        if not is_ajax:
            flash("Item removed.", "success")

    total_qty = _cart_total_qty(cart)
    if is_ajax:
        return jsonify({"ok": removed, "cart_count": total_qty, "qty": 0, "items": cart})

    return _redirect_cart_target()


@orders_bp.route("/order/quick", methods=["POST"])
def quick_order():
    raw_id = request.form.get("product_id", "").strip()
    customer_name = request.form.get("customer_name", "").strip()
    customer_phone = normalize_phone(request.form.get("customer_phone", ""))
    shipping_address = request.form.get("shipping_address", "").strip()
    order_note = (
        request.form.get("order_note")
        or request.form.get("note")
        or ""
    ).strip()
    selected_color = (request.form.get("selected_color") or "").strip()
    selected_size = (request.form.get("selected_size") or "").strip()
    raw_qty = _parse_non_negative_int(request.form.get("qty"), 1)
    qty = max(1, min(999, raw_qty))

    try:
        product_id = int(raw_id)
    except ValueError:
        flash("Invalid product.", "error")
        return redirect(url_for("storefront.index"))

    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM products WHERE id = ? AND active = 1", (product_id,)
        ).fetchone()
        if not row:
            abort(404)

        if not customer_name or not shipping_address or not PHONE_PATTERN.match(customer_phone):
            flash("Please provide valid name, phone number, and address.", "error")
            return redirect(url_for("storefront.product_detail", slug=row["slug"]))

        updated = conn.execute(
            "UPDATE products SET stock = stock - ? WHERE id = ? AND active = 1 AND stock >= ?",
            (qty, product_id, qty),
        )
        if updated.rowcount == 0:
            flash("Product is out of stock or insufficient quantity.", "error")
            return redirect(url_for("storefront.product_detail", slug=row["slug"]))

        delivery_zone, delivery_charge = _resolve_delivery_charge(
            row,
            request.form.get("delivery_zone", ""),
            request.form.get("delivery_charge", ""),
        )
        line_total = int(row["price"]) * qty
        total = line_total + delivery_charge

        items = [
            {
                "product_id": row["id"],
                "slug": row["slug"],
                "sku": row["sku"] or "",
                "category": row["category"] or "",
                "image_url": row["image_url"] or "",
                "title": row["title"],
                "selected_color": selected_color,
                "selected_size": selected_size,
                "color": selected_color,
                "size": selected_size,
                "price": int(row["price"]),
                "unit_price": int(row["price"]),
                "qty": qty,
                "line_total": line_total,
            }
        ]
        cur = conn.execute(
            """
            INSERT INTO orders (
                status, customer_name, customer_phone, shipping_address,
                note, items_json, total, currency
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pending",
                customer_name,
                customer_phone,
                shipping_address,
                order_note,
                json.dumps(items, ensure_ascii=False),
                total,
                "BDT",
            ),
        )
        next_order_id = cur.lastrowid

    remember_order(next_order_id)
    flash(f"Order #{next_order_id} confirmed.", "success")
    return redirect(url_for("orders.track_order"))


@orders_bp.route("/checkout", methods=["POST"])
def checkout():
    customer_name = request.form.get("customer_name", "").strip()
    customer_phone = normalize_phone(request.form.get("customer_phone", ""))
    shipping_address = request.form.get("shipping_address", "").strip()
    order_note = (
        request.form.get("order_note")
        or request.form.get("note")
        or ""
    ).strip()

    if not customer_name or not shipping_address or not PHONE_PATTERN.match(customer_phone):
        flash("Valid customer name, phone number, and address are required.", "error")
        return redirect(request.referrer or _redirect_cart_target().location)

    cart_items = session.get("cart", [])
    if not isinstance(cart_items, list) or not cart_items:
        flash("Cart is empty.", "error")
        return redirect(request.referrer or _redirect_cart_target().location)

    ids = [
        int(entry["product_id"])
        for entry in cart_items
        if isinstance(entry, dict) and str(entry.get("product_id", "")).isdigit()
    ]
    if not ids:
        flash("Cart is empty.", "error")
        return redirect(request.referrer or _redirect_cart_target().location)

    with get_db() as conn:
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM products WHERE id IN ({placeholders}) AND active = 1",
            ids,
        ).fetchall()
        product_map = {int(r["id"]): dict(r) for r in rows}

        order_items = []
        subtotal = 0
        delivery_charge = 0
        for entry in cart_items:
            if not isinstance(entry, dict):
                continue
            pid = int(entry["product_id"]) if str(entry.get("product_id", "")).isdigit() else -1
            product = product_map.get(pid)
            qty = max(0, int(entry.get("qty", 0)))
            if not product or qty <= 0 or product["stock"] < qty:
                flash("Stock changed during checkout.", "error")
                return redirect(request.referrer or _redirect_cart_target().location)
            line_total = int(product["price"]) * qty
            subtotal += line_total
            if int(product.get("free_delivery") or 0) == 0:
                zone_charge = _parse_non_negative_int(
                    request.form.get("delivery_charge"),
                    int(product.get("delivery_inside_dhaka") or 0),
                )
                delivery_charge = max(delivery_charge, zone_charge)

            color_val = str(entry.get("color") or entry.get("selected_color") or "").strip()
            size_val = str(entry.get("size") or entry.get("selected_size") or "").strip()
            order_items.append(
                {
                    "product_id": product["id"],
                    "slug": product["slug"],
                    "sku": product.get("sku") or "",
                    "category": product.get("category") or "",
                    "image_url": product.get("image_url") or "",
                    "title": product["title"],
                    "selected_color": color_val,
                    "selected_size": size_val,
                    "color": color_val,
                    "size": size_val,
                    "price": int(product["price"]),
                    "unit_price": int(product["price"]),
                    "qty": qty,
                    "line_total": line_total,
                }
            )

        if not order_items:
            flash("Cart is empty.", "error")
            return redirect(request.referrer or _redirect_cart_target().location)

        for item in order_items:
            updated = conn.execute(
                "UPDATE products SET stock = stock - ? WHERE id = ? AND stock >= ?",
                (item["qty"], item["product_id"], item["qty"]),
            )
            if updated.rowcount == 0:
                conn.rollback()
                flash("Stock changed during checkout.", "error")
                return redirect(request.referrer or _redirect_cart_target().location)

        total = subtotal + delivery_charge
        cur = conn.execute(
            """
            INSERT INTO orders (
                status, customer_name, customer_phone, shipping_address,
                note, items_json, total, currency
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "pending",
                customer_name,
                customer_phone,
                shipping_address,
                order_note,
                json.dumps(order_items, ensure_ascii=False),
                total,
                "BDT",
            ),
        )
        next_order_id = cur.lastrowid

    remember_order(next_order_id)
    session["cart"] = []
    session.modified = True
    flash(f"Order #{next_order_id} placed.", "success")
    return redirect(url_for("orders.track_order"))


@orders_bp.route("/orders", methods=["GET", "POST"])
@orders_bp.route("/track", methods=["GET", "POST"])
def track_order():
    orders = []
    error = None
    phone_input = ""

    if request.method == "POST":
        phone_input = normalize_phone(request.form.get("customer_phone", ""))
        if not PHONE_PATTERN.match(phone_input):
            error = (
                "সঠিক ১১ ডিজিটের মোবাইল নম্বর দিন।"
                if session.get("lang") == "bn"
                else "Please enter a valid 11-digit phone number."
            )
        else:
            with get_db() as conn:
                rows = conn.execute(
                    "SELECT * FROM orders WHERE customer_phone = ? ORDER BY id DESC",
                    (phone_input,),
                ).fetchall()
            orders = [row_to_order(r) for r in rows]
            if orders:
                session["my_order_ids"] = [o["id"] for o in orders[:25]]
                session.modified = True
            else:
                error = (
                    "এই নম্বরে কোনো অর্ডার পাওয়া যায়নি।"
                    if session.get("lang") == "bn"
                    else "No orders found for this phone number."
                )
    else:
        saved_ids = [
            int(x) for x in session.get("my_order_ids", []) if str(x).isdigit()
        ]
        if saved_ids:
            placeholders = ",".join("?" for _ in saved_ids)
            with get_db() as conn:
                rows = conn.execute(
                    f"SELECT * FROM orders WHERE id IN ({placeholders}) ORDER BY id DESC",
                    saved_ids,
                ).fetchall()
            orders = [row_to_order(r) for r in rows]

    return render_template(
        "track.html",
        orders=orders,
        error=error,
        phone_input=phone_input,
    )
