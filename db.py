import json
import os
import re
import secrets
import sqlite3
import uuid
from pathlib import Path
from werkzeug.utils import secure_filename

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
UPLOAD_DIR = BASE_DIR / "static" / "uploads"
CATEGORY_UPLOAD_DIR = UPLOAD_DIR / "categories"
DB_PATH = DATA_DIR / "store.db"

DATA_DIR.mkdir(exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
CATEGORY_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

PHONE_PATTERN = re.compile(r"^(?:\+?88)?01[3-9]\d{8}$")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
DEFAULT_LOGO = ""
DEFAULT_MARQUEE = ""


def slugify(text: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return cleaned or "product"


def normalize_phone(raw_phone: str) -> str:
    return re.sub(r"[\s-]", "", raw_phone.strip())


def save_uploaded_image(file_storage, prefix: str) -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    ext = (
        file_storage.filename.rsplit(".", 1)[-1].lower()
        if "." in file_storage.filename
        else ""
    )
    if ext not in ALLOWED_EXTENSIONS:
        return None
    safe_prefix = re.sub(r"[^a-zA-Z0-9_-]", "", prefix) or "img"
    filename = secure_filename(f"{safe_prefix}_{secrets.token_hex(8)}.{ext}")
    if not filename:
        return None
    target = (UPLOAD_DIR / filename).resolve()
    if UPLOAD_DIR.resolve() not in target.parents:
        return None
    file_storage.save(target)
    return f"/static/uploads/{filename}"


def _parse_json_list(raw_value: str | None) -> list[str]:
    if not raw_value:
        return []
    try:
        parsed = json.loads(raw_value)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
        return []
    except json.JSONDecodeError:
        return []


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _ensure_categories_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            slug TEXT NOT NULL UNIQUE,
            image_url TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
        """
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(categories)").fetchall()}
    if "slug" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN slug TEXT NOT NULL DEFAULT ''")
    if "image_url" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN image_url TEXT NOT NULL DEFAULT ''")
    if "updated_at" not in cols:
        conn.execute("ALTER TABLE categories ADD COLUMN updated_at TEXT NOT NULL DEFAULT ''")


def _read_category_images_map(conn: sqlite3.Connection) -> dict[str, str]:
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
    except json.JSONDecodeError:
        pass
    return {}


def _write_category_images_map(conn: sqlite3.Connection, mapping: dict[str, str]) -> None:
    conn.execute(
        """
        INSERT INTO settings (key, value) VALUES ('category_images_json', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (json.dumps(mapping, ensure_ascii=False),),
    )


def ensure_category_slot(name: str, conn: sqlite3.Connection | None = None) -> dict:
    clean_name = " ".join((name or "").split())
    base_slug = slugify(clean_name) if clean_name else "category"
    owns_conn = conn is None
    db_conn = conn or get_db()
    try:
        _ensure_categories_table(db_conn)
        existing = db_conn.execute(
            "SELECT id, name, slug, image_url FROM categories WHERE lower(name) = lower(?) OR slug = ? LIMIT 1",
            (clean_name, base_slug),
        ).fetchone()
        if existing:
            return {
                "id": existing["id"],
                "name": existing["name"],
                "slug": existing["slug"] or base_slug,
                "image_url": existing["image_url"] or "",
            }

        slug = base_slug
        suffix = 2
        while db_conn.execute("SELECT 1 FROM categories WHERE slug = ?", (slug,)).fetchone():
            slug = f"{base_slug}-{suffix}"
            suffix += 1

        db_conn.execute(
            """
            INSERT INTO categories (name, slug, image_url, updated_at)
            VALUES (?, ?, '', datetime('now'))
            """,
            (clean_name, slug),
        )
        row = db_conn.execute(
            "SELECT id, name, slug, image_url FROM categories WHERE slug = ? LIMIT 1",
            (slug,),
        ).fetchone()
        if owns_conn:
            db_conn.commit()
        return {
            "id": row["id"] if row else 0,
            "name": row["name"] if row else clean_name,
            "slug": row["slug"] if row else slug,
            "image_url": row["image_url"] if row else "",
        }
    finally:
        if owns_conn:
            db_conn.close()


def save_category_image(file_storage, category_name: str = "") -> str | None:
    if not file_storage or not getattr(file_storage, "filename", ""):
        return None
    ext = (
        file_storage.filename.rsplit(".", 1)[-1].lower()
        if "." in file_storage.filename
        else ""
    )
    if ext not in ALLOWED_EXTENSIONS:
        return None
    CATEGORY_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    prefix = slugify(category_name) if category_name else "cat"
    filename = secure_filename(f"{prefix}_{uuid.uuid4().hex[:10]}.{ext}")
    if not filename:
        return None
    target = (CATEGORY_UPLOAD_DIR / filename).resolve()
    if CATEGORY_UPLOAD_DIR.resolve() not in target.parents:
        return None
    file_storage.save(target)
    return f"/static/uploads/categories/{filename}"


def set_category_image(name: str, image_url: str, conn: sqlite3.Connection | None = None) -> dict:
    clean_name = " ".join((name or "").split())
    clean_url = (image_url or "").strip()
    owns_conn = conn is None
    db_conn = conn or get_db()
    try:
        slot = ensure_category_slot(clean_name, conn=db_conn)
        db_conn.execute(
            """
            UPDATE categories
            SET image_url = ?, updated_at = datetime('now')
            WHERE id = ?
            """,
            (clean_url, slot["id"]),
        )
        mapping = _read_category_images_map(db_conn)
        if clean_url:
            mapping[slot["name"]] = clean_url
        else:
            mapping.pop(slot["name"], None)
        _write_category_images_map(db_conn, mapping)
        if owns_conn:
            db_conn.commit()
        slot["image_url"] = clean_url
        return slot
    finally:
        if owns_conn:
            db_conn.close()


def get_categories_with_images() -> list[dict]:
    with get_db() as conn:
        _ensure_categories_table(conn)
        mapping = _read_category_images_map(conn)

        stock_by_cat: dict[str, int] = {}
        try:
            prod_rows = conn.execute(
                """
                SELECT LOWER(TRIM(category)) AS cat_key,
                       TRIM(category) AS cat_name,
                       COALESCE(SUM(CASE WHEN stock > 0 THEN stock ELSE 0 END), 0) AS in_stock_qty
                FROM products
                WHERE active = 1 AND TRIM(COALESCE(category, '')) != ''
                GROUP BY LOWER(TRIM(category))
                """
            ).fetchall()
            for r in prod_rows:
                cat_name = (r["cat_name"] or "").strip()
                cat_key = (r["cat_key"] or "").strip()
                if cat_name:
                    ensure_category_slot(cat_name, conn=conn)
                if cat_key:
                    stock_by_cat[cat_key] = int(r["in_stock_qty"] or 0)
        except sqlite3.Error:
            pass

        rows = conn.execute(
            "SELECT id, name, slug, image_url FROM categories ORDER BY id ASC"
        ).fetchall()

        results = []
        changed = False
        for r in rows:
            name = (r["name"] or "").strip()
            if not name:
                continue
            img = (r["image_url"] or "").strip() or mapping.get(name, "")
            if img and not (r["image_url"] or "").strip():
                conn.execute(
                    "UPDATE categories SET image_url = ? WHERE id = ?",
                    (img, r["id"]),
                )
                changed = True
            in_stock_count = stock_by_cat.get(name.lower(), 0)
            results.append(
                {
                    "id": r["id"],
                    "name": name,
                    "slug": r["slug"] or slugify(name),
                    "image_url": img,
                    "in_stock_count": in_stock_count,
                    "has_stock": in_stock_count > 0,
                }
            )
        if changed:
            conn.commit()
        return results


def init_db() -> None:
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slug TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT '',
                description TEXT NOT NULL DEFAULT '',
                price INTEGER NOT NULL,
                compare_price INTEGER,
                discount_enabled INTEGER NOT NULL DEFAULT 0,
                discount_percent INTEGER,
                countdown_end TEXT NOT NULL DEFAULT '',
                image_url TEXT NOT NULL,
                images_json TEXT NOT NULL,
                colors_json TEXT NOT NULL DEFAULT '[]',
                sizes_json TEXT NOT NULL DEFAULT '[]',
                material TEXT NOT NULL DEFAULT '',
                sku TEXT NOT NULL DEFAULT '',
                sport_type TEXT NOT NULL DEFAULT '',
                weight_spec TEXT NOT NULL DEFAULT '',
                sole_spec TEXT NOT NULL DEFAULT '',
                handedness TEXT NOT NULL DEFAULT '',
                free_delivery INTEGER NOT NULL DEFAULT 0,
                delivery_inside_dhaka INTEGER,
                delivery_outside_dhaka INTEGER,
                stock INTEGER NOT NULL DEFAULT 0,
                featured INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1
            );

            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                status TEXT NOT NULL DEFAULT 'pending',
                customer_name TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                shipping_address TEXT NOT NULL,
                note TEXT NOT NULL DEFAULT '',
                items_json TEXT NOT NULL,
                total INTEGER NOT NULL,
                currency TEXT NOT NULL DEFAULT 'BDT',
                courier_name TEXT NOT NULL DEFAULT '',
                consignment_id TEXT NOT NULL DEFAULT '',
                tracking_code TEXT NOT NULL DEFAULT '',
                courier_status TEXT NOT NULL DEFAULT '',
                courier_error TEXT NOT NULL DEFAULT '',
                courier_booked_at TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            """
        )
        _ensure_categories_table(conn)

        product_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(products)").fetchall()
        }
        product_migrations = {
            "colors_json": "ALTER TABLE products ADD COLUMN colors_json TEXT NOT NULL DEFAULT '[]'",
            "sizes_json": "ALTER TABLE products ADD COLUMN sizes_json TEXT NOT NULL DEFAULT '[]'",
            "material": "ALTER TABLE products ADD COLUMN material TEXT NOT NULL DEFAULT ''",
            "sku": "ALTER TABLE products ADD COLUMN sku TEXT NOT NULL DEFAULT ''",
            "sport_type": "ALTER TABLE products ADD COLUMN sport_type TEXT NOT NULL DEFAULT ''",
            "weight_spec": "ALTER TABLE products ADD COLUMN weight_spec TEXT NOT NULL DEFAULT ''",
            "sole_spec": "ALTER TABLE products ADD COLUMN sole_spec TEXT NOT NULL DEFAULT ''",
            "handedness": "ALTER TABLE products ADD COLUMN handedness TEXT NOT NULL DEFAULT ''",
            "free_delivery": "ALTER TABLE products ADD COLUMN free_delivery INTEGER NOT NULL DEFAULT 0",
            "delivery_inside_dhaka": "ALTER TABLE products ADD COLUMN delivery_inside_dhaka INTEGER",
            "delivery_outside_dhaka": "ALTER TABLE products ADD COLUMN delivery_outside_dhaka INTEGER",
        }
        for col_name, ddl in product_migrations.items():
            if col_name not in product_cols:
                conn.execute(ddl)

        order_cols = {
            r["name"] for r in conn.execute("PRAGMA table_info(orders)").fetchall()
        }
        order_migrations = {
            "note": "ALTER TABLE orders ADD COLUMN note TEXT NOT NULL DEFAULT ''",
            "courier_name": "ALTER TABLE orders ADD COLUMN courier_name TEXT NOT NULL DEFAULT ''",
            "consignment_id": "ALTER TABLE orders ADD COLUMN consignment_id TEXT NOT NULL DEFAULT ''",
            "tracking_code": "ALTER TABLE orders ADD COLUMN tracking_code TEXT NOT NULL DEFAULT ''",
            "courier_status": "ALTER TABLE orders ADD COLUMN courier_status TEXT NOT NULL DEFAULT ''",
            "courier_error": "ALTER TABLE orders ADD COLUMN courier_error TEXT NOT NULL DEFAULT ''",
            "courier_booked_at": "ALTER TABLE orders ADD COLUMN courier_booked_at TEXT NOT NULL DEFAULT ''",
            "created_at": "ALTER TABLE orders ADD COLUMN created_at TEXT NOT NULL DEFAULT (datetime('now'))",
        }
        for col_name, ddl in order_migrations.items():
            if col_name not in order_cols:
                conn.execute(ddl)

        default_settings = [
            ("brand_logo_url", os.environ.get("BRAND_LOGO_URL", DEFAULT_LOGO)),
            ("marquee_text", os.environ.get("MARQUEE_TEXT", DEFAULT_MARQUEE)),
            ("hero_banner_url", os.environ.get("HERO_BANNER_URL", "")),
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
            default_settings,
        )


def row_to_product(row: sqlite3.Row) -> dict:
    data = dict(row)
    data["discount_enabled"] = bool(data.get("discount_enabled"))
    data["featured"] = bool(data.get("featured"))
    data["active"] = bool(data.get("active"))
    data["images"] = _parse_json_list(data.get("images_json")) or [data["image_url"]]
    data["colors"] = _parse_json_list(data.get("colors_json"))
    data["sizes"] = _parse_json_list(data.get("sizes_json"))
    data["material"] = data.get("material") or ""
    data["sku"] = data.get("sku") or ""
    data["sport_type"] = data.get("sport_type") or ""
    data["weight_spec"] = data.get("weight_spec") or ""
    data["sole_spec"] = data.get("sole_spec") or ""
    data["handedness"] = data.get("handedness") or ""
    data["free_delivery"] = bool(data.get("free_delivery"))
    data["delivery_inside_dhaka"] = data.get("delivery_inside_dhaka")
    data["delivery_outside_dhaka"] = data.get("delivery_outside_dhaka")
    return data


def row_to_order(row: sqlite3.Row) -> dict:
    data = dict(row)
    try:
        items = json.loads(data.get("items_json") or "[]")
    except json.JSONDecodeError:
        items = []
    note_val = str(
        data.get("note")
        or data.get("order_note")
        or data.get("customer_note")
        or ""
    ).strip()
    return {
        "id": data["id"],
        "status": data["status"],
        "customer": {
            "name": data["customer_name"],
            "phone": data["customer_phone"],
            "address": data["shipping_address"],
            "note": note_val,
        },
        "note": note_val,
        "order_note": note_val,
        "items": items,
        "total": data["total"],
        "currency": data["currency"],
        "courier_name": data.get("courier_name") or "",
        "consignment_id": data.get("consignment_id") or "",
        "tracking_code": data.get("tracking_code") or "",
        "courier_status": data.get("courier_status") or "",
        "courier_error": data.get("courier_error") or "",
        "courier_booked_at": data.get("courier_booked_at") or "",
        "created_at": data.get("created_at", ""),
    }


def get_setting(key: str, default: str = "") -> str:
    with get_db() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row and row["value"] is not None else default


def get_brand_logo() -> str:
    return get_setting("brand_logo_url", DEFAULT_LOGO) or DEFAULT_LOGO
