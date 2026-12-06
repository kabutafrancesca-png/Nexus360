"""API governance: JWT bearer tokens (user context) + API keys (system-to-system).

* POST /api/auth/token  {email, password}  →  {access_token, token_type, expires_in}   (HS256 JWT)
* Authorization: Bearer <jwt>      → acts as that user, with that user's role / field-level permissions
* Authorization: Bearer <api key>  (or X-API-Key) → trusted integration (ERP, eSPF, NOC tooling)
JWT is implemented with the standard library (hmac/hashlib) — no extra dependency.
"""
import base64
import hashlib
import hmac
import json
import time
from functools import wraps

from flask import current_app, g, jsonify, request

from app.db import query_one


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def jwt_encode(payload: dict, ttl_minutes: int | None = None) -> str:
    now = int(time.time())
    body = dict(payload, iat=now, exp=now + 60 * (ttl_minutes or current_app.config["JWT_TTL_MINUTES"]))
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    data = _b64(json.dumps(body, separators=(",", ":")).encode())
    sig = hmac.new(current_app.config["JWT_SECRET"].encode(), f"{head}.{data}".encode(), hashlib.sha256).digest()
    return f"{head}.{data}.{_b64(sig)}"


def jwt_decode(token: str) -> dict | None:
    try:
        head, data, sig = token.split(".")
        if json.loads(_unb64(head)).get("alg") != "HS256":
            return None
        expect = hmac.new(current_app.config["JWT_SECRET"].encode(), f"{head}.{data}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(expect, _unb64(sig)):
            return None
        payload = json.loads(_unb64(data))
        return payload if payload.get("exp", 0) >= time.time() else None
    except Exception:
        return None


def _raw_credential() -> str:
    auth = request.headers.get("Authorization", "")
    if auth.startswith("Bearer "):
        return auth[7:].strip()
    return request.headers.get("X-API-Key", "").strip()


def authenticate():
    """Returns ('jwt'|'key', info) or (None, error message)."""
    raw = _raw_credential()
    if not raw:
        return None, "Missing credentials: send 'Authorization: Bearer <JWT or API key>'"
    if raw.count(".") == 2:
        claims = jwt_decode(raw)
        if not claims:
            return None, "Invalid or expired token"
        user = query_one("SELECT id, role, is_active FROM users WHERE id = ?", (claims.get("sub"),))
        if not user or not user["is_active"]:
            return None, "User inactive"
        return "jwt", {"user_id": user["id"], "role": user["role"]}
    key = query_one("SELECT id, name FROM api_keys WHERE key_hash = ? AND is_active = ?",
                    (hashlib.sha256(raw.encode()).hexdigest(), True))
    if not key:
        return None, "Invalid or revoked API key"
    return "key", {"key_id": key["id"], "name": key["name"], "role": "admin"}


def api_auth(allow_jwt=True, allow_key=True, caps=None):
    """Decorator for /api/v1/* routes. `caps`: capability names the caller's role needs."""
    def decorator(view):
        @wraps(view)
        def wrapped(*a, **kw):
            kind, info = authenticate()
            if kind is None:
                return jsonify({"ok": False, "error": info}), 401
            if (kind == "jwt" and not allow_jwt) or (kind == "key" and not allow_key):
                return jsonify({"ok": False, "error": f"{kind} credentials not accepted on this endpoint"}), 403
            g.api_role, g.api_kind, g.api_user = info["role"], kind, info.get("user_id")
            if caps:
                from app.permissions import can
                if not all(can(c) for c in caps):
                    return jsonify({"ok": False, "error": "Forbidden for your role"}), 403
            return view(*a, **kw)
        return wrapped
    return decorator
