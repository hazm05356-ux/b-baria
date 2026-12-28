import json
import re
from flask import (
    Blueprint,
    abort,
    flash,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from db import get_brand_logo, get_categories_with_images, get_db, row_to_product

storefront_bp = Blueprint("storefront", __name__)

STOREFRONT_SETTING_KEYS = (
    "brand_logo_enabled",
    "marquee_text",
    "hero_banner_url",
    "store_name",
    "store_phone",
    "store_email",
    "store_address",
    "footer_note",
    "social_fb_enabled",
    "social_fb_url",
    "social_wa_enabled",
    "social_wa_float_enabled",
    "social_wa_url",
    "social_ig_enabled",
    "social_ig_url",
    "social_yt_enabled",
    "social_yt_url",
    "custom_policies",
)


def _normalize_wa_href(raw_val: str) -> str:
    cleaned = (raw_val or "").strip()
    if not cleaned:
        return ""
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    digits = re.sub(r"\D+", "", cleaned)
    if digits.startswith("01") and len(digits) == 11:
        digits = "88" + digits
    return f"https://wa.me/{digits}" if digits else ""


def _load_custom_policies(raw_val: str) -> list[dict]:
    raw = (raw_val or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []

    active = []
    for idx, item in enumerate(parsed):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        if not bool(item.get("enabled", True)):
            continue
        active.append(
            {
                "id": str(item.get("id") or f"pol_{idx}"),
                "title": title,
                "content": str(item.get("content") or "").strip(),
                "enabled": True,
            }
        )
    return active


def _storefront_context() -> dict:
    placeholders = ",".join("?" for _ in STOREFRONT_SETTING_KEYS)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
            STOREFRONT_SETTING_KEYS,
        ).fetchall()
    data = {k: "" for k in STOREFRONT_SETTING_KEYS}
    for r in rows:
        data[r["key"]] = r["value"] or ""

    logo_enabled = data["brand_logo_enabled"] != "0"
    cart = session.get("cart", [])
    cart_count = (
        sum(max(0, int(i.get("qty", 1))) for i in cart if isinstance(i, dict))
        if isinstance(cart, list)
        else 0
    )

    return {
        "brand_logo_url": get_brand_logo() if logo_enabled else "",
        "brand_logo_enabled": "1" if logo_enabled else "0",
        "marquee_text": data["marquee_text"],
        "hero_banner_url": data["hero_banner_url"],
        "store_name": data["store_name"],
        "store_phone": data["store_phone"],
        "store_email": data["store_email"],
        "store_address": data["store_address"],
        "footer_note": data["footer_note"],
        "social_fb_enabled": data["social_fb_enabled"],
        "social_fb_url": data["social_fb_url"],
        "social_wa_enabled": data["social_wa_enabled"],
        "social_wa_float_enabled": data["social_wa_float_enabled"],
        "social_wa_url": _normalize_wa_href(data["social_wa_url"]),
        "social_ig_enabled": data["social_ig_enabled"],
        "social_ig_url": data["social_ig_url"],
        "social_yt_enabled": data["social_yt_enabled"],
        "social_yt_url": data["social_yt_url"],
        "policies": _load_custom_policies(data["custom_policies"]),
        "cart_count": cart_count,
    }


def _build_categories_payload(all_products: list[dict]) -> list[dict]:
    cat_rows = get_categories_with_images()
    product_cats = {
        (p.get("category") or "").strip()
        for p in all_products
        if (p.get("category") or "").strip()
    }
    known_names = {
        (c.get("name") or "").strip().lower()
        for c in cat_rows
        if (c.get("name") or "").strip()
    }
    categories = [dict(c) for c in cat_rows if (c.get("name") or "").strip()]
    for name in sorted(product_cats):
        if name.lower() not in known_names:
            categories.append(
                {
                    "name": name,
                    "slug": name.lower().replace(" ", "-"),
                    "image_url": "",
                }
            )
    return categories


@storefront_bp.route("/lang/<lang_code>")
def set_lang(lang_code: str):
    if lang_code in {"en", "bn"}:
        session["lang"] = lang_code
        session.modified = True
    return redirect(request.referrer or url_for("storefront.index"))


@storefront_bp.route("/")
def index():
    selected_category = request.args.get("category", "").strip()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE active = 1 ORDER BY id DESC"
        ).fetchall()
    all_products = [row_to_product(r) for r in rows]
    categories = _build_categories_payload(all_products)
    featured_products = [p for p in all_products if p["featured"]]

    if selected_category:
        filtered_products = [
            p
            for p in all_products
            if (p.get("category") or "").strip().lower() == selected_category.lower()
        ]
    else:
        filtered_products = all_products

    ctx = _storefront_context()
    return render_template(
        "index.html",
        featured_products=featured_products,
        products=filtered_products,
        categories=categories,
        selected_category=selected_category,
        **ctx,
    )


@storefront_bp.route("/search")
def search():
    q = request.args.get("q", "").strip().lower()
    selected_category = request.args.get("category", "").strip()
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE active = 1 ORDER BY id DESC"
        ).fetchall()
    all_products = [row_to_product(r) for r in rows]
    categories = _build_categories_payload(all_products)
    matched = all_products
    if selected_category:
        matched = [
            p
            for p in matched
            if (p.get("category") or "").strip().lower() == selected_category.lower()
        ]
    if q:
        matched = [
            p
            for p in matched
            if q in (p.get("title") or "").lower()
            or q in (p.get("category") or "").lower()
            or q in (p.get("sku") or "").lower()
            or q in (p.get("material") or "").lower()
            or q in (p.get("sport_type") or "").lower()
            or q in (p.get("weight_spec") or "").lower()
            or q in (p.get("sole_spec") or "").lower()
            or q in (p.get("handedness") or "").lower()
            or q in (p.get("description") or "").lower()
        ]
    ctx = _storefront_context()
    return render_template(
        "index.html",
        featured_products=[],
        products=matched,
        categories=categories,
        selected_category=selected_category,
        search_query=q,
        **ctx,
    )


@storefront_bp.route("/product")
def product_index():
    with get_db() as conn:
        row = conn.execute(
            "SELECT slug FROM products WHERE active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    target_slug = row["slug"] if row else "sample-product-one"
    return redirect(url_for("storefront.product_detail", slug=target_slug))


@storefront_bp.route("/product/<slug>")
def product_detail(slug: str):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM products WHERE slug = ? AND active = 1", (slug,)
        ).fetchone()
        if not row:
            abort(404)
        related_rows = conn.execute(
            "SELECT * FROM products WHERE active = 1 AND id != ? ORDER BY id DESC",
            (row["id"],),
        ).fetchall()
    ctx = _storefront_context()
    return render_template(
        "product.html",
        product=row_to_product(row),
        related_products=[row_to_product(r) for r in related_rows],
        **ctx,
    )


@storefront_bp.route("/cart")
def cart():
    session_cart = session.get("cart", [])
    if not isinstance(session_cart, list):
        session_cart = []
    ids = [
        entry["product_id"]
        for entry in session_cart
        if isinstance(entry, dict) and entry.get("product_id") is not None
    ]
    products_map = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        with get_db() as conn:
            rows = conn.execute(
                f"SELECT * FROM products WHERE id IN ({placeholders})", ids
            ).fetchall()
        products_map = {r["id"]: row_to_product(r) for r in rows}

    cart_items = []
    subtotal = 0
    for entry in session_cart:
        if not isinstance(entry, dict):
            continue
        product = products_map.get(entry.get("product_id"))
        if product:
            qty = max(1, int(entry.get("qty", 1)))
            line_total = product["price"] * qty
            subtotal += line_total
            cart_items.append(
                {
                    "product": product,
                    "qty": qty,
                    "line_total": line_total,
                    "color": entry.get("color", ""),
                    "size": entry.get("size", ""),
                }
            )
    ctx = _storefront_context()
    return render_template("cart.html", cart_items=cart_items, subtotal=subtotal, **ctx)


@storefront_bp.route("/cart/add", methods=["POST"])
def cart_add():
    is_json = request.is_json
    payload = request.get_json(silent=True) if is_json else {}
    is_ajax = is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"

    raw_id = str(payload.get("product_id", "") if is_json else request.form.get("product_id", "")).strip()
    raw_slug = str(payload.get("slug", "") if is_json else request.form.get("slug", "")).strip()
    raw_qty = str(payload.get("qty", "1") if is_json else request.form.get("qty", "1")).strip()
    selected_color = str(payload.get("selected_color", "") if is_json else request.form.get("selected_color", "")).strip()
    selected_size = str(payload.get("selected_size", "") if is_json else request.form.get("selected_size", "")).strip()

    try:
        qty = max(1, min(999, int(raw_qty)))
    except ValueError:
        if is_ajax:
            return jsonify({"ok": False, "error": "Invalid quantity."}), 400
        flash("Invalid product or quantity.", "error")
        return redirect(request.referrer or url_for("storefront.index"))

    with get_db() as conn:
        row = None
        if raw_id.isdigit():
            row = conn.execute(
                "SELECT * FROM products WHERE id = ? AND active = 1", (int(raw_id),)
            ).fetchone()
        elif raw_slug:
            row = conn.execute(
                "SELECT * FROM products WHERE slug = ? AND active = 1", (raw_slug,)
            ).fetchone()

    if not row or row["stock"] < qty:
        if is_ajax:
            return jsonify({"ok": False, "error": "Product unavailable or insufficient stock."}), 400
        flash("Product unavailable or insufficient stock.", "error")
        return redirect(request.referrer or url_for("storefront.index"))

    product_id = int(row["id"])
    cart = session.get("cart", [])
    if not isinstance(cart, list):
        cart = []
    cart = [dict(item) for item in cart if isinstance(item, dict)]

    existing = next((item for item in cart if int(item.get("product_id", -1)) == product_id), None)
    if existing:
        new_qty = int(existing.get("qty", 1)) + qty
        if new_qty > row["stock"]:
            if is_ajax:
                return jsonify({"ok": False, "error": "Requested quantity exceeds stock."}), 400
            flash("Requested quantity exceeds stock.", "error")
            return redirect(request.referrer or url_for("storefront.index"))
        existing["qty"] = new_qty
        if selected_color:
            existing["color"] = selected_color
        if selected_size:
            existing["size"] = selected_size
    else:
        cart.append(
            {
                "product_id": product_id,
                "qty": qty,
                "color": selected_color,
                "size": selected_size,
            }
        )

    session["cart"] = cart
    session.modified = True
    total_count = sum(max(0, int(item.get("qty", 1))) for item in cart)

    if is_ajax:
        resp = make_response(jsonify({"ok": True, "cart_count": total_count}))
        resp.headers["Cache-Control"] = "no-store"
        return resp

    flash("Added to cart.", "success")
    return redirect(request.referrer or url_for("storefront.index"))


@storefront_bp.route("/api/cart-count")
def api_cart_count():
    cart = session.get("cart", [])
    count = (
        sum(max(0, int(item.get("qty", 1))) for item in cart if isinstance(item, dict))
        if isinstance(cart, list)
        else 0
    )
    resp = make_response(jsonify({"cart_count": count}))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@storefront_bp.route("/api/products")
def api_products():
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM products WHERE active = 1 ORDER BY id DESC"
        ).fetchall()
    return jsonify({"products": [row_to_product(r) for r in rows]})
