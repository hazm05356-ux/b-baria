import logging
import os
import secrets
from pathlib import Path
from flask import Flask, abort, request, session

BASE_DIR = Path(__file__).resolve().parent


def load_env_file(env_path: Path) -> None:
    if not env_path.exists():
        return
    try:
        from dotenv import load_dotenv
        load_dotenv(env_path, override=False)
        return
    except ImportError:
        pass

    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


load_env_file(BASE_DIR / "env.txt")

from blueprints import admin_bp, orders_bp, storefront_bp
from blueprints.courier import courier_bp
import db as db_module
from db import get_brand_logo, init_db


def _safe_get_setting(key: str, default: str = "") -> str:
    getter = getattr(db_module, "get_setting", None)
    if callable(getter):
        try:
            val = getter(key, default)
            return val if val is not None else default
        except Exception:
            return default
    try:
        with db_module.get_db() as conn:
            row = conn.execute(
                "SELECT value FROM settings WHERE key = ?", (key,)
            ).fetchone()
        if row and row["value"] is not None:
            return str(row["value"])
    except Exception:
        pass
    return default


def create_app() -> Flask:
    app = Flask(__name__)
    logging.basicConfig(level=logging.INFO)

    env_secret = os.environ.get("SECRET_KEY", "").strip()
    if not env_secret:
        app.logger.warning("SECRET_KEY is not set; using an ephemeral runtime secret.")
    app.config["SECRET_KEY"] = env_secret or secrets.token_hex(32)
    app.config["MAX_CONTENT_LENGTH"] = 8 * 1024 * 1024
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    if (
        os.environ.get("SESSION_COOKIE_SECURE") == "1"
        or os.environ.get("FLASK_ENV") == "production"
    ):
        app.config["SESSION_COOKIE_SECURE"] = True

    init_db()

    def get_csrf_token() -> str:
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_hex(32)
            session["csrf_token"] = token
        return token

    def validate_csrf() -> None:
        session_token = session.get("csrf_token")
        submitted_token = (
            request.form.get("csrf_token")
            or request.headers.get("X-CSRF-Token")
            or ""
        )
        if not session_token or not submitted_token:
            abort(403)
        if not secrets.compare_digest(session_token, submitted_token):
            abort(403)

    @app.context_processor
    def inject_globals() -> dict:
        lang = session.get("lang", "en")
        return {
            "csrf_token": get_csrf_token(),
            "cart_count": sum(item["qty"] for item in session.get("cart", [])),
            "lang": lang,
            "brand_logo_url": get_brand_logo(),
            "marquee_text": _safe_get_setting("marquee_text", ""),
            "hero_banner_url": _safe_get_setting("hero_banner_url", ""),
            "store_name": _safe_get_setting("store_name", "Store Name"),
            "store_phone": _safe_get_setting("store_phone", "+880 1XXX-XXXXXX"),
            "store_email": _safe_get_setting("store_email", "support@yourdomain.com"),
            "store_address": _safe_get_setting("store_address", "Dhaka, Bangladesh"),
            "footer_note": _safe_get_setting("footer_note", "Secure Order & Delivery"),
            "social_fb_enabled": _safe_get_setting("social_fb_enabled", "0"),
            "social_fb_url": _safe_get_setting("social_fb_url", ""),
            "social_wa_enabled": _safe_get_setting("social_wa_enabled", "0"),
            "social_wa_float_enabled": _safe_get_setting("social_wa_float_enabled", "0"),
            "social_wa_url": _safe_get_setting("social_wa_url", ""),
            "social_ig_enabled": _safe_get_setting("social_ig_enabled", "0"),
            "social_ig_url": _safe_get_setting("social_ig_url", ""),
            "social_yt_enabled": _safe_get_setting("social_yt_enabled", "0"),
            "social_yt_url": _safe_get_setting("social_yt_url", ""),
        }

    @app.before_request
    def csrf_protect() -> None:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            validate_csrf()

    app.register_blueprint(storefront_bp)
    app.register_blueprint(orders_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(courier_bp)

    return app


app = create_app()

if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
