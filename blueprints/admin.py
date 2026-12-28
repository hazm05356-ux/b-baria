import json
import os
import secrets
import uuid
from functools import wraps
from flask import (
    Blueprint,
    abort,
    flash,
    get_flashed_messages,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash
from db import (
    ensure_category_slot,
    get_brand_logo,
    get_categories_with_images,
    get_db,
    row_to_order,
    row_to_product,
    save_category_image,
    save_uploaded_image,
    set_category_image,
    slugify,
)

admin_bp = Blueprint("admin", __name__)

ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip()
_ENV_PASS_HASH = os.environ.get("ADMIN_PASSWORD_HASH", "").strip()
if _ENV_PASS_HASH:
    ADMIN_PASSWORD_HASH = _ENV_PASS_HASH
else:
    ADMIN_PASSWORD_HASH = generate_password_hash(
        os.environ.get("ADMIN_PASSWORD", "admin123")
    )

SOCIAL_SETTING_KEYS = (
    "social_fb_enabled",
    "social_fb_url",
    "social_wa_enabled",
    "social_wa_float_enabled",
    "social_wa_url",
    "social_ig_enabled",
    "social_ig_url",
    "social_yt_enabled",
    "social_yt_url",
)

POLICY_SETTING_KEYS = ("custom_policies",)

STORE_SETTING_KEYS = (
    "brand_logo_enabled",
    "marquee_enabled",
    "marquee_text",
    "hero_banner_url",
    "store_name",
    "store_phone",
    "store_email",
    "store_address",
    "footer_note",
) + SOCIAL_SETTING_KEYS + POLICY_SETTING_KEYS


def _parse_csv_options(raw_value: str) -> list[str]:
    seen = set()
    items = []
    for part in (raw_value or "").split(","):
        cleaned = part.strip()
        if cleaned and cleaned.lower() not in seen:
            seen.add(cleaned.lower())
            items.append(cleaned)
    return items


def _parse_optional_non_negative_int(raw_value: str) -> int | None:
    cleaned = (raw_value or "").strip()
    if not cleaned:
        return None
    val = int(cleaned)
    if val < 0:
        raise ValueError
    return val


def _read_category_images_map(conn) -> dict[str, str]:
    row = conn.execute(
        "SELECT value FROM settings WHERE key = 'category_images_json'"
    ).fetchone()
    if not row or not row["value"]:
        return {}
    try:
        parsed = json.loads(row["value"])
        if isinstance(parsed, dict):
            return {
                str(k).strip(): str(v).strip()
                for k, v in parsed.items()
                if str(k).strip() and str(v).strip()
            }
    except Exception:
        pass
    return {}


def _write_category_images_map(conn, mapping: dict[str, str]) -> None:
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES ('category_images_json', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (json.dumps(mapping, ensure_ascii=False),),
    )


def _load_store_settings() -> dict[str, str]:
    placeholders = ",".join("?" for _ in STORE_SETTING_KEYS)
    with get_db() as conn:
        rows = conn.execute(
            f"SELECT key, value FROM settings WHERE key IN ({placeholders})",
            STORE_SETTING_KEYS,
        ).fetchall()
    data = {key: "" for key in STORE_SETTING_KEYS}
    for r in rows:
        data[r["key"]] = r["value"] or ""
    if not data["brand_logo_enabled"]:
        data["brand_logo_enabled"] = "1"
    if not data["marquee_enabled"]:
        data["marquee_enabled"] = "0"
    return data


def _load_custom_policies() -> list[dict]:
    settings_map = _load_store_settings()
    raw = (settings_map.get("custom_policies") or "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []

    cleaned_list = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or "").strip() or uuid.uuid4().hex[:8]
        title = str(item.get("title") or "").strip()
        content = str(item.get("content") or "").strip()
        enabled = bool(item.get("enabled", True))
        if title:
            cleaned_list.append(
                {
                    "id": pid,
                    "title": title,
                    "content": content,
                    "enabled": enabled,
                }
            )
    return cleaned_list


def _save_custom_policies(policies: list[dict]) -> None:
    payload = json.dumps(policies, ensure_ascii=False)
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('custom_policies', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (payload,),
        )


def admin_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not session.get("is_admin"):
            return redirect(url_for("admin.admin_login"))
        return view_func(*args, **kwargs)

    return wrapped_view


@admin_bp.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if session.get("is_admin"):
        return redirect(url_for("admin.admin"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user_match = secrets.compare_digest(username, ADMIN_USERNAME)
        pass_match = check_password_hash(ADMIN_PASSWORD_HASH, password)
        if user_match and pass_match:
            get_flashed_messages()
            session["is_admin"] = True
            session.modified = True
            flash("Logged in to admin panel.", "success")
            return redirect(url_for("admin.admin"))

        flash("Invalid username or password.", "error")
        return redirect(url_for("admin.admin_login"))

    return render_template("admin_login.html")


@admin_bp.route("/admin/logout", methods=["POST"])
@admin_required
def admin_logout():
    session.pop("is_admin", None)
    session.modified = True
    flash("Logged out.", "success")
    return redirect(url_for("admin.admin_login"))


@admin_bp.route("/dashboard")
@admin_required
def dashboard():
    with get_db() as conn:
        order_rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
        prod_rows = conn.execute(
            "SELECT id, slug, title, category, sku, image_url, stock FROM products"
        ).fetchall()
        summary = conn.execute(
            """
            SELECT
                COUNT(*) AS total_orders,
                COALESCE(SUM(CASE WHEN status != 'cancelled' THEN total ELSE 0 END), 0) AS total_sell,
                COUNT(CASE WHEN status = 'delivered' THEN 1 END) AS delivered_orders,
                COALESCE(SUM(CASE WHEN status = 'delivered' THEN total ELSE 0 END), 0) AS delivered_sell,
                COALESCE(SUM(CASE WHEN status != 'cancelled' AND date(created_at, '+6 hours') = date('now', '+6 hours') THEN total ELSE 0 END), 0) AS today_sell,
                COALESCE(SUM(CASE WHEN status != 'cancelled' AND datetime(created_at) >= datetime('now', '-7 days') THEN total ELSE 0 END), 0) AS last_7_days_sell,
                COALESCE(SUM(CASE WHEN status != 'cancelled' AND datetime(created_at) >= datetime('now', '-30 days') THEN total ELSE 0 END), 0) AS last_30_days_sell
            FROM orders
            """
        ).fetchone()

    by_id = {int(r["id"]): dict(r) for r in prod_rows}
    by_slug = {str(r["slug"]): dict(r) for r in prod_rows if r["slug"]}

    orders_data = []
    for r in order_rows:
        od = row_to_order(r)
        enriched_items = []
        for it in od.get("items") or []:
            if not isinstance(it, dict):
                continue
            item = dict(it)
            raw_pid = item.get("product_id") if item.get("product_id") is not None else item.get("id")
            pid = int(raw_pid) if str(raw_pid or "").isdigit() else None
            slug = str(item.get("slug") or "").strip()
            prod = (by_id.get(pid) if pid is not None else None) or by_slug.get(slug)
            if prod:
                if not item.get("slug"):
                    item["slug"] = prod["slug"]
                if not item.get("sku"):
                    item["sku"] = prod["sku"]
                if not item.get("category"):
                    item["category"] = prod["category"]
                if not item.get("image_url") and not item.get("image"):
                    item["image_url"] = prod["image_url"]
                item["stock"] = prod["stock"]
            enriched_items.append(item)
        od["items"] = enriched_items
        orders_data.append(od)

    stats = {
        "total_orders": summary["total_orders"] if summary else 0,
        "total_sell": summary["total_sell"] if summary else 0,
        "delivered_orders": summary["delivered_orders"] if summary else 0,
        "delivered_sell": summary["delivered_sell"] if summary else 0,
        "today_sell": summary["today_sell"] if summary else 0,
        "last_7_days_sell": summary["last_7_days_sell"] if summary else 0,
        "last_30_days_sell": summary["last_30_days_sell"] if summary else 0,
    }
    return render_template(
        "dashboard.html",
        stats=stats,
        orders=orders_data,
    )


@admin_bp.route("/admin")
@admin_required
def admin():
    with get_db() as conn:
        prod_rows = conn.execute("SELECT * FROM products ORDER BY id DESC").fetchall()
        order_rows = conn.execute("SELECT * FROM orders ORDER BY id DESC").fetchall()
    settings_map = _load_store_settings()
    return render_template(
        "admin.html",
        products=[row_to_product(r) for r in prod_rows],
        orders=[row_to_order(r) for r in order_rows],
        categories=get_categories_with_images(),
        marquee_enabled=settings_map["marquee_enabled"],
        marquee_text=settings_map["marquee_text"],
        hero_banner_url=settings_map["hero_banner_url"],
        policies=_load_custom_policies(),
    )


@admin_bp.route("/admin/settings/categories/delete", methods=["POST"])
@admin_required
def admin_delete_category():
    category_name = " ".join(request.form.get("category_name", "").split())
    if not category_name:
        flash("Category name is required.", "error")
        return redirect(url_for("admin.home_sec"))

    with get_db() as conn:
        conn.execute(
            "DELETE FROM categories WHERE lower(name) = lower(?)",
            (category_name,),
        )
        conn.execute(
            "UPDATE products SET category = '' WHERE lower(TRIM(category)) = lower(?)",
            (category_name,),
        )
        mapping = _read_category_images_map(conn)
        removed_keys = [
            k for k in mapping.keys() if k.strip().lower() == category_name.lower()
        ]
        for k in removed_keys:
            mapping.pop(k, None)
        _write_category_images_map(conn, mapping)

    flash(f"Deleted category {category_name}.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/home-sec")
@admin_required
def home_sec():
    settings_map = _load_store_settings()
    return render_template(
        "home_sec.html",
        categories=get_categories_with_images(),
        brand_logo_url=get_brand_logo(),
        brand_logo_enabled=settings_map["brand_logo_enabled"],
        marquee_enabled=settings_map["marquee_enabled"],
        marquee_text=settings_map["marquee_text"],
        hero_banner_url=settings_map["hero_banner_url"],
        store_name=settings_map["store_name"],
        store_phone=settings_map["store_phone"],
        store_email=settings_map["store_email"],
        store_address=settings_map["store_address"],
        footer_note=settings_map["footer_note"],
        social_fb_enabled=settings_map["social_fb_enabled"],
        social_fb_url=settings_map["social_fb_url"],
        social_wa_enabled=settings_map["social_wa_enabled"],
        social_wa_float_enabled=settings_map["social_wa_float_enabled"],
        social_wa_url=settings_map["social_wa_url"],
        social_ig_enabled=settings_map["social_ig_enabled"],
        social_ig_url=settings_map["social_ig_url"],
        social_yt_enabled=settings_map["social_yt_enabled"],
        social_yt_url=settings_map["social_yt_url"],
        policies=_load_custom_policies(),
    )


@admin_bp.route("/admin/settings/categories/add", methods=["POST"])
@admin_required
def admin_add_category():
    category_name = " ".join(request.form.get("category_name", "").split())
    if not category_name:
        flash("Category name is required.", "error")
        return redirect(url_for("admin.home_sec"))

    slot = ensure_category_slot(category_name)
    uploaded = save_category_image(request.files.get("category_file"), category_name)
    if uploaded:
        set_category_image(slot.get("name") or category_name, uploaded)
        flash("Category added with image.", "success")
    else:
        flash("Category slot added.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/categories/image", methods=["POST"])
@admin_required
def admin_update_category_image():
    category_name = " ".join(request.form.get("category_name", "").split())
    if not category_name:
        flash("Please select or enter a category name.", "error")
        return redirect(url_for("admin.home_sec"))

    uploaded_url = save_category_image(
        request.files.get("category_file"), category_name
    )
    if not uploaded_url:
        flash("Please upload a valid image file.", "error")
        return redirect(url_for("admin.home_sec"))

    set_category_image(category_name, uploaded_url)
    flash(f"Updated image for {category_name}.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/marquee", methods=["POST"])
@admin_required
def admin_update_marquee():
    enabled = "1" if request.form.get("marquee_enabled") == "1" else "0"
    text = (request.form.get("marquee_text") or "").strip()

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('marquee_enabled', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (enabled,),
        )
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('marquee_text', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (text,),
        )

    flash("Top ticker updated.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/appearance", methods=["POST"])
@admin_required
def admin_update_appearance():
    uploaded_banner = save_uploaded_image(request.files.get("banner_file"), "banner")
    if not uploaded_banner:
        flash("Please choose a valid banner image file.", "error")
        return redirect(url_for("admin.home_sec"))

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('hero_banner_url', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (uploaded_banner,),
        )

    flash("Banner updated.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/logo", methods=["POST"])
@admin_required
def admin_update_logo():
    enabled = "1" if request.form.get("brand_logo_enabled") == "1" else "0"
    logo_url = save_uploaded_image(request.files.get("logo_file"), "logo")

    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value) VALUES ('brand_logo_enabled', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (enabled,),
        )
        if logo_url:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES ('brand_logo_url', ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (logo_url,),
            )

    if logo_url:
        flash("DP updated and homepage visibility saved.", "success")
    else:
        flash("Homepage DP visibility saved.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/store-info", methods=["POST"])
@admin_required
def admin_update_store_info():
    pairs = {
        "store_name": request.form.get("store_name", "").strip(),
        "store_phone": request.form.get("store_phone", "").strip(),
        "store_email": request.form.get("store_email", "").strip(),
        "store_address": request.form.get("store_address", "").strip(),
        "footer_note": request.form.get("footer_note", "").strip(),
        "social_fb_enabled": "1" if request.form.get("social_fb_enabled") == "1" else "0",
        "social_fb_url": request.form.get("social_fb_url", "").strip(),
        "social_wa_enabled": "1" if request.form.get("social_wa_enabled") == "1" else "0",
        "social_wa_float_enabled": "1" if request.form.get("social_wa_float_enabled") == "1" else "0",
        "social_wa_url": request.form.get("social_wa_url", "").strip(),
        "social_ig_enabled": "1" if request.form.get("social_ig_enabled") == "1" else "0",
        "social_ig_url": request.form.get("social_ig_url", "").strip(),
        "social_yt_enabled": "1" if request.form.get("social_yt_enabled") == "1" else "0",
        "social_yt_url": request.form.get("social_yt_url", "").strip(),
    }
    with get_db() as conn:
        for key, value in pairs.items():
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
    flash("Store info updated.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/policies/save", methods=["POST"])
@admin_required
def admin_save_policy():
    pid = (request.form.get("policy_id") or request.form.get("id") or "").strip()
    title = " ".join((request.form.get("title") or "").split())
    content = (request.form.get("content") or "").strip()
    enabled = request.form.get("enabled") == "1"

    if not title:
        flash("Policy title is required.", "error")
        return redirect(url_for("admin.home_sec"))

    policies = _load_custom_policies()
    if pid:
        updated = False
        for pol in policies:
            if pol["id"] == pid:
                pol["title"] = title
                pol["content"] = content
                pol["enabled"] = enabled
                updated = True
                break
        if not updated:
            policies.append(
                {"id": pid, "title": title, "content": content, "enabled": enabled}
            )
    else:
        policies.append(
            {
                "id": uuid.uuid4().hex[:8],
                "title": title,
                "content": content,
                "enabled": enabled,
            }
        )

    _save_custom_policies(policies)
    flash("Policy saved.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/settings/policies/delete", methods=["POST"])
@admin_required
def admin_delete_policy():
    pid = (request.form.get("policy_id") or request.form.get("id") or "").strip()
    policies = [pol for pol in _load_custom_policies() if pol["id"] != pid]
    _save_custom_policies(policies)
    flash("Policy deleted.", "success")
    return redirect(url_for("admin.home_sec"))


@admin_bp.route("/admin/products/add", methods=["POST"])
@admin_required
def admin_add_product():
    title = request.form.get("title", "").strip()
    category = " ".join(request.form.get("category", "").split())
    description = request.form.get("description", "").strip()
    raw_selling = request.form.get("selling_price", "").strip()
    raw_discount_price = request.form.get("discount_price", "").strip()
    discount_enabled = request.form.get("discount_enabled") == "1"
    countdown_end = request.form.get("countdown_end", "").strip()
    raw_stock = request.form.get("stock", "10").strip()
    featured = 1 if request.form.get("featured") == "1" else 0

    colors = _parse_csv_options(request.form.get("colors", ""))
    sizes = _parse_csv_options(request.form.get("sizes", ""))
    material = request.form.get("material", "").strip()
    sku = request.form.get("sku", "").strip()
    sport_type = request.form.get("sport_type", "").strip()
    weight_spec = request.form.get("weight_spec", "").strip()
    sole_spec = request.form.get("sole_spec", "").strip()
    handedness = request.form.get("handedness", "").strip()
    free_delivery = 1 if request.form.get("free_delivery") == "1" else 0

    uploaded_files = request.files.getlist("image_files")
    if not uploaded_files and request.files.get("image_file"):
        uploaded_files = [request.files.get("image_file")]

    saved_urls = []
    for f in uploaded_files:
        url = save_uploaded_image(f, "prod")
        if url:
            saved_urls.append(url)

    if not title or not saved_urls:
        flash("Title and at least one valid image file are required.", "error")
        return redirect(url_for("admin.admin"))

    try:
        selling_price = int(raw_selling)
        stock = int(raw_stock)
        if selling_price <= 0 or stock < 0:
            raise ValueError
        discount_price = int(raw_discount_price) if raw_discount_price else None
        delivery_inside_dhaka = _parse_optional_non_negative_int(
            request.form.get("delivery_inside_dhaka", "")
        )
        delivery_outside_dhaka = _parse_optional_non_negative_int(
            request.form.get("delivery_outside_dhaka", "")
        )
    except ValueError:
        flash("Invalid price, stock, or delivery charge value.", "error")
        return redirect(url_for("admin.admin"))

    if free_delivery:
        delivery_inside_dhaka = 0
        delivery_outside_dhaka = 0

    has_discount = bool(
        discount_enabled and discount_price and 0 < discount_price < selling_price
    )
    final_price = discount_price if has_discount else selling_price
    compare_price = selling_price if has_discount else None
    discount_percent = (
        round(((selling_price - discount_price) / selling_price) * 100)
        if has_discount
        else None
    )

    with get_db() as conn:
        if category:
            ensure_category_slot(category, conn=conn)

        existing_slugs = {
            r["slug"] for r in conn.execute("SELECT slug FROM products").fetchall()
        }
        next_id_row = conn.execute(
            "SELECT COALESCE(MAX(id), 0) + 1 AS next_id FROM products"
        ).fetchone()
        next_id = next_id_row["next_id"]
        base_slug = slugify(title)
        final_slug = (
            base_slug if base_slug not in existing_slugs else f"{base_slug}-{next_id}"
        )

        conn.execute(
            """
            INSERT INTO products (
                slug, title, category, description, price, compare_price,
                discount_enabled, discount_percent, countdown_end, image_url,
                images_json, colors_json, sizes_json, material, sku,
                sport_type, weight_spec, sole_spec, handedness,
                free_delivery, delivery_inside_dhaka, delivery_outside_dhaka,
                stock, featured, active
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                final_slug,
                title,
                category,
                description,
                final_price,
                compare_price,
                1 if has_discount else 0,
                discount_percent,
                countdown_end if has_discount else "",
                saved_urls[0],
                json.dumps(saved_urls),
                json.dumps(colors),
                json.dumps(sizes),
                material,
                sku,
                sport_type,
                weight_spec,
                sole_spec,
                handedness,
                free_delivery,
                delivery_inside_dhaka,
                delivery_outside_dhaka,
                stock,
                featured,
            ),
        )

    flash("Product published.", "success")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/products/<int:product_id>/edit", methods=["GET", "POST"])
@admin_required
def admin_edit_product(product_id: int):
    with get_db() as conn:
        row = conn.execute(
            "SELECT * FROM products WHERE id = ?", (product_id,)
        ).fetchone()
        if not row:
            abort(404)
        existing = row_to_product(row)

        if request.method == "GET":
            return render_template(
                "edit_product.html",
                product=existing,
                categories=get_categories_with_images(),
            )

        title = request.form.get("title", "").strip()
        category = " ".join(request.form.get("category", "").split())
        description = request.form.get("description", "").strip()
        raw_selling = request.form.get("selling_price", "").strip()
        raw_discount_price = request.form.get("discount_price", "").strip()
        discount_enabled = request.form.get("discount_enabled") == "1"
        countdown_end = request.form.get("countdown_end", "").strip()
        raw_stock = request.form.get("stock", "0").strip()
        featured = 1 if request.form.get("featured") == "1" else 0
        active = 1 if request.form.get("active") == "1" else 0

        colors = _parse_csv_options(request.form.get("colors", ""))
        sizes = _parse_csv_options(request.form.get("sizes", ""))
        material = request.form.get("material", "").strip()
        sku = request.form.get("sku", "").strip()
        sport_type = request.form.get("sport_type", "").strip()
        weight_spec = request.form.get("weight_spec", "").strip()
        sole_spec = request.form.get("sole_spec", "").strip()
        handedness = request.form.get("handedness", "").strip()
        free_delivery = 1 if request.form.get("free_delivery") == "1" else 0

        if not title:
            flash("Product title is required.", "error")
            return redirect(url_for("admin.admin_edit_product", product_id=product_id))

        try:
            selling_price = int(raw_selling)
            stock = int(raw_stock)
            if selling_price <= 0 or stock < 0:
                raise ValueError
            discount_price = int(raw_discount_price) if raw_discount_price else None
            delivery_inside_dhaka = _parse_optional_non_negative_int(
                request.form.get("delivery_inside_dhaka", "")
            )
            delivery_outside_dhaka = _parse_optional_non_negative_int(
                request.form.get("delivery_outside_dhaka", "")
            )
        except ValueError:
            flash("Invalid price, stock, or delivery charge value.", "error")
            return redirect(url_for("admin.admin_edit_product", product_id=product_id))

        if free_delivery:
            delivery_inside_dhaka = 0
            delivery_outside_dhaka = 0

        has_discount = bool(
            discount_enabled and discount_price and 0 < discount_price < selling_price
        )
        final_price = discount_price if has_discount else selling_price
        compare_price = selling_price if has_discount else None
        discount_percent = (
            round(((selling_price - discount_price) / selling_price) * 100)
            if has_discount
            else None
        )

        allowed_existing = set(existing.get("images") or [])
        if existing.get("image_url"):
            allowed_existing.add(existing["image_url"])

        kept_images = []
        for u in request.form.getlist("keep_images"):
            clean_u = (u or "").strip()
            if clean_u in allowed_existing and clean_u not in kept_images:
                kept_images.append(clean_u)

        uploaded_files = request.files.getlist("image_files")
        if not uploaded_files and request.files.get("image_file"):
            uploaded_files = [request.files.get("image_file")]

        for f in uploaded_files:
            url = save_uploaded_image(f, "prod")
            if url and url not in kept_images:
                kept_images.append(url)

        if not kept_images:
            fallback = existing.get("image_url") or ""
            kept_images = [fallback] if fallback else []

        if not kept_images:
            flash("At least one product image is required.", "error")
            return redirect(url_for("admin.admin_edit_product", product_id=product_id))

        if category:
            ensure_category_slot(category, conn=conn)

        conn.execute(
            """
            UPDATE products SET
                title = ?,
                category = ?,
                description = ?,
                price = ?,
                compare_price = ?,
                discount_enabled = ?,
                discount_percent = ?,
                countdown_end = ?,
                image_url = ?,
                images_json = ?,
                colors_json = ?,
                sizes_json = ?,
                material = ?,
                sku = ?,
                sport_type = ?,
                weight_spec = ?,
                sole_spec = ?,
                handedness = ?,
                free_delivery = ?,
                delivery_inside_dhaka = ?,
                delivery_outside_dhaka = ?,
                stock = ?,
                featured = ?,
                active = ?
            WHERE id = ?
            """,
            (
                title,
                category,
                description,
                final_price,
                compare_price,
                1 if has_discount else 0,
                discount_percent,
                countdown_end if has_discount else "",
                kept_images[0],
                json.dumps(kept_images),
                json.dumps(colors),
                json.dumps(sizes),
                material,
                sku,
                sport_type,
                weight_spec,
                sole_spec,
                handedness,
                free_delivery,
                delivery_inside_dhaka,
                delivery_outside_dhaka,
                stock,
                featured,
                active,
                product_id,
            ),
        )

    flash("Product updated.", "success")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/products/<int:product_id>/delete", methods=["POST"])
@admin_required
def admin_delete_product(product_id: int):
    with get_db() as conn:
        conn.execute("DELETE FROM products WHERE id = ?", (product_id,))
    flash("Product removed.", "success")
    return redirect(url_for("admin.admin"))


@admin_bp.route("/admin/orders/<int:order_id>/status", methods=["POST"])
@admin_required
def admin_update_order_status(order_id: int):
    new_status = request.form.get("status", "").strip()
    allowed_statuses = {"pending", "confirmed", "shipped", "delivered", "cancelled"}
    if new_status not in allowed_statuses:
        flash("Invalid order status.", "error")
        return redirect(url_for("admin.admin"))

    with get_db() as conn:
        conn.execute(
            "UPDATE orders SET status = ? WHERE id = ?", (new_status, order_id)
        )
    flash(f"Order #{order_id} updated to {new_status}.", "success")
    return redirect(request.referrer or url_for("admin.dashboard"))
