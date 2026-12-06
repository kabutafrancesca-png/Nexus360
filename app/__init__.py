import importlib
import json
import logging
import os
import time
from urllib.parse import urlparse

from flask import Flask, jsonify, redirect, render_template, request, session, url_for

from config import Config

# Each module is a Flask Blueprint living in app/modules/<name>/routes.py
MODULES = [
    ("auth",         "app.modules.auth.routes",         ""),
    ("dashboard",    "app.modules.dashboard.routes",    "/dashboard"),
    ("cims",         "app.modules.cims.routes",         "/cims"),
    ("pipeline",     "app.modules.pipeline.routes",     "/pipeline"),
    ("journey",      "app.modules.journey.routes",      "/journey"),
    ("vsi",          "app.modules.vsi.routes",          "/vsi"),
    ("crosssell",    "app.modules.crosssell.routes",    "/crosssell"),
    ("contracts",    "app.modules.contracts.routes",    "/contracts"),
    ("integrations", "app.modules.integrations.routes", "/integrations"),
    ("admin",        "app.modules.admin.routes",        "/admin"),
    ("api",          "app.modules.api.routes",          "/api"),
]

_UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def create_app(overrides: dict | None = None):
    app = Flask(__name__)
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)

    if app.config["SECRET_KEY"] == "dev-secret" and not app.config.get("TESTING"):
        logging.getLogger("nexus360").warning(
            "SECRET_KEY is the insecure default — set a real one in .env before deploying.")

    from app import db
    db.init_app(app)
    os.makedirs(app.config["UPLOAD_DIR"], exist_ok=True)

    for _name, path, prefix in MODULES:
        mod = importlib.import_module(path)
        app.register_blueprint(mod.bp, url_prefix=prefix)

    _register_template_helpers(app)
    _register_hooks(app)
    _register_errors(app)
    _register_cli(app)

    @app.route("/")
    def home():
        return redirect(url_for("dashboard.index"))

    @app.route("/healthz")
    def healthz():
        return jsonify({"ok": True})

    return app


# ── Jinja helpers ─────────────────────────────────────────────────────────────

def _register_template_helpers(app):
    from app.permissions import can, money, pii
    from app.utils import parse_json

    app.jinja_env.globals.update(enumerate=enumerate, zip=zip, can=can, money=money, pii=pii,
                                 min=min, max=max)
    app.jinja_env.filters["fromjson"] = lambda v: parse_json(v, [])
    app.jinja_env.filters["d"] = lambda v: (str(v)[:10] if v else "—")          # date only
    app.jinja_env.filters["dt"] = lambda v: (str(v)[:16].replace("T", " ") if v else "—")
    app.jinja_env.filters["pretty"] = lambda v: str(v or "").replace("_", " ").title()
    app.jinja_env.filters["num"] = lambda v, n=0: f"{float(v or 0):,.{n}f}"

    @app.context_processor
    def inject_globals():
        unread = 0
        if session.get("user_id"):
            try:
                from app.db import query_one
                row = query_one("SELECT COUNT(*) AS n FROM notifications WHERE user_id = ? AND is_read = ?",
                                (session["user_id"], False))
                unread = int(row["n"]) if row else 0
            except Exception:       # never break a page over the bell
                unread = 0
        return {"unread_notifications": unread}


# ── Request hooks: CSRF origin check + opportunistic scheduled jobs ───────────

def _register_hooks(app):
    @app.before_request
    def csrf_origin_check():
        """Reject cross-site state-changing requests that carry the session cookie.

        Browsers always send Origin (or Referer) on cross-origin POSTs; SameSite=Lax is
        the second layer.  System-to-system calls (/api/*) authenticate with a bearer
        token / API key and have no ambient cookie, so they are exempt.
        """
        if request.method not in _UNSAFE or request.path.startswith("/api/"):
            return None
        origin = request.headers.get("Origin") or request.headers.get("Referer")
        if origin:
            if urlparse(origin).netloc != request.host:
                return ("Cross-site request blocked.", 403)
        return None

    @app.before_request
    def maybe_run_jobs():
        if (not app.config.get("AUTO_JOBS") or app.config.get("TESTING")
                or not session.get("user_id") or request.path.startswith("/static")):
            return None
        now = time.monotonic()
        if now - app.extensions.get("jobs_checked", 0) < 60:
            return None
        app.extensions["jobs_checked"] = now
        try:
            from app import jobs
            jobs.run_if_due()
        except Exception:
            logging.getLogger("nexus360").exception("scheduled jobs failed")
        return None

    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        return resp


# ── Error pages ───────────────────────────────────────────────────────────────

def _register_errors(app):
    def _wants_json():
        return request.path.startswith("/api/") or request.is_json

    @app.errorhandler(403)
    def e403(_e):
        if _wants_json():
            return jsonify({"ok": False, "error": "Forbidden"}), 403
        return render_template("auth/forbidden.html"), 403

    @app.errorhandler(404)
    def e404(_e):
        if _wants_json():
            return jsonify({"ok": False, "error": "Not found"}), 404
        return render_template("errors/404.html", title="Not found"), 404

    @app.errorhandler(413)
    def e413(_e):
        return ("File too large (max 16 MB).", 413)

    @app.errorhandler(500)
    def e500(_e):
        if _wants_json():
            return jsonify({"ok": False, "error": "Server error"}), 500
        return render_template("errors/500.html", title="Server error"), 500


# ── CLI ───────────────────────────────────────────────────────────────────────

def _register_cli(app):
    import click

    @app.cli.command("jobs-run")
    def jobs_run():
        """Run all scheduled jobs now (cron-friendly): flask --app run jobs-run"""
        from app import jobs
        click.echo(json.dumps(jobs.run_all(trigger="cli"), indent=2, default=str))
