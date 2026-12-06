"""REST API layer (proposal §4.3): JWT for user-context, API keys for system-to-system,
auto-generated OpenAPI documentation.  Browse: /api/docs  ·  Spec: /api/openapi.json"""
import uuid
from flask import Blueprint, current_app, g, jsonify, render_template, request
from werkzeug.security import check_password_hash

from app import apiauth
from app.apiauth import api_auth
from app.db import execute, query_all, query_one
from app.modules.contracts import service as contract_service
from app.modules.crosssell import engine
from app.modules.integrations import service as integ
from app.modules.pipeline import service as pipe
from app.permissions import can, redact
from app.utils import api_error, api_ok, audit, to_int

bp = Blueprint("api", __name__)


def spec(summary, tag, body=None, auth="bearer"):
    """Attach OpenAPI metadata to a view."""
    def deco(fn):
        fn._openapi = {"summary": summary, "tag": tag, "body": body, "auth": auth}
        return fn
    return deco


def _page():
    return to_int(request.args.get("limit"), 50, 1, 200), to_int(request.args.get("offset"), 0, 0)


# ── Auth ──────────────────────────────────────────────────────────────────────

@bp.route("/auth/token", methods=["POST"])
@spec("Exchange email + password for a JWT bearer token", "Auth", {"email": "string", "password": "string"}, auth="none")
def token():
    d = request.get_json(silent=True) or {}
    u = query_one("SELECT * FROM users WHERE LOWER(email) = ? AND is_active = ?", ((d.get("email") or "").strip().lower(), True))
    if not u or not check_password_hash(u["password_hash"], d.get("password") or ""):
        return api_error("Invalid credentials", 401)
    ttl = current_app.config["JWT_TTL_MINUTES"]
    return jsonify({"access_token": apiauth.jwt_encode({"sub": u["id"], "role": u["role"], "email": u["email"]}),
                    "token_type": "Bearer", "expires_in": ttl * 60, "role": u["role"]})


@bp.route("/v1/me")
@api_auth()
@spec("Identity and role of the caller", "Auth")
def me():
    return api_ok({"kind": g.api_kind, "role": g.api_role, "user_id": g.api_user})


# ── Accounts & contacts (CIMS) ────────────────────────────────────────────────

@bp.route("/v1/accounts")
@api_auth()
@spec("List accounts (paginated; pricing fields redacted by role)", "CIMS")
def accounts():
    limit, offset = _page()
    rows = query_all("""SELECT a.id, a.company_name, a.tier, a.status, a.health_score, a.strategic_score, a.region, a.contracted_revenue,
                               v.name AS vertical FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id
                        ORDER BY a.company_name LIMIT ? OFFSET ?""", (limit, offset))
    return api_ok(redact(rows, ["contracted_revenue"]), limit=limit, offset=offset)


@bp.route("/v1/accounts/<account_id>")
@api_auth()
@spec("Single customer view: account, contacts, services, open opportunities", "CIMS")
def account_one(account_id):
    a = query_one("SELECT * FROM accounts WHERE id = ?", (account_id,))
    if not a:
        return api_error("Not found", 404)
    contacts = query_all("SELECT id, full_name, job_title, email, phone, decision_role, sentiment FROM contacts WHERE account_id = ?", (account_id,))
    if not can("view_pii"):
        redact(contacts, ["email", "phone"], "view_pii")
    services = query_all("""SELECT p.name AS product, s.monthly_value, s.started_on FROM account_services s
                            JOIN products p ON p.id = s.product_id WHERE s.account_id = ? AND s.is_active = ?""", (account_id, True))
    return api_ok({"account": redact(a, ["contracted_revenue", "annual_revenue"]), "contacts": contacts,
                   "services": redact(services, ["monthly_value"]),
                   "open_opportunities": query_all("SELECT id, name, stage, maturity, amount FROM opportunities WHERE account_id = ? AND stage NOT IN ('closed_won','closed_lost')", (account_id,))})


@bp.route("/v1/accounts", methods=["POST"])
@api_auth(caps=["edit_accounts"])
@spec("Create an account", "CIMS", {"company_name": "string", "vertical_id": "integer", "tier": "standard|strategic|key", "region": "string"})
def account_create():
    d = request.get_json(silent=True) or {}
    if not (d.get("company_name") or "").strip():
        return api_error("company_name is required")
    aid = str(uuid.uuid4())
    execute("INSERT INTO accounts (id, company_name, vertical_id, tier, region, country) VALUES (?,?,?,?,?,?)",
            (aid, d["company_name"].strip(), d.get("vertical_id"), d.get("tier") if d.get("tier") in ("standard", "strategic", "key") else "standard",
             d.get("region"), d.get("country") or "Zambia"))
    audit("create", "account", aid, {"via": f"api:{g.api_kind}", "company_name": d["company_name"]})
    return api_ok({"id": aid}), 201


@bp.route("/v1/accounts/<account_id>", methods=["PUT"])
@api_auth(caps=["edit_accounts"])
@spec("Update account fields (company_name, tier, region, country, website)", "CIMS", {"tier": "string", "region": "string"})
def account_update(account_id):
    d = request.get_json(silent=True) or {}
    allowed = {k: d[k] for k in ("company_name", "tier", "region", "country", "website") if k in d}
    if not allowed:
        return api_error("No updatable fields supplied")
    if not query_one("SELECT id FROM accounts WHERE id = ?", (account_id,)):
        return api_error("Not found", 404)
    execute(f"UPDATE accounts SET {', '.join(k + ' = ?' for k in allowed)}, updated_at = CURRENT_TIMESTAMP WHERE id = ?", list(allowed.values()) + [account_id])
    audit("update", "account", account_id, {"via": f"api:{g.api_kind}", **allowed})
    integ.dispatch("account.updated", "account", account_id)
    return api_ok({"id": account_id})


# ── Pipeline ──────────────────────────────────────────────────────────────────

@bp.route("/v1/opportunities")
@api_auth()
@spec("List opportunities with maturity tier and weighted value", "Pipeline")
def opportunities():
    limit, offset = _page()
    return api_ok(query_all("""SELECT o.id, o.name, o.stage, o.maturity, o.maturity_score, o.win_probability, o.amount, o.weighted_amount,
                                      o.expected_close, a.company_name FROM opportunities o JOIN accounts a ON a.id = o.account_id
                               ORDER BY o.weighted_amount DESC LIMIT ? OFFSET ?""", (limit, offset)), limit=limit, offset=offset)


@bp.route("/v1/opportunities", methods=["POST"])
@api_auth(caps=["manage_pipeline"])
@spec("Create an opportunity", "Pipeline", {"account_id": "uuid", "name": "string", "amount": "number", "stage": "string"})
def opportunity_create():
    d = request.get_json(silent=True) or {}
    try:
        opp = pipe.create_opportunity(d["account_id"], d["name"], amount=d.get("amount") or 0, stage=d.get("stage") or "qualification",
                                      product_id=d.get("product_id"), expected_close=d.get("expected_close"), changed_by=g.api_user)
    except (KeyError, ValueError) as e:
        return api_error(f"Invalid request: {e}")
    audit("create", "opportunity", opp["id"], {"via": f"api:{g.api_kind}"})
    return api_ok(opp), 201


@bp.route("/v1/opportunities/<opp_id>/stage", methods=["PATCH"])
@api_auth(caps=["manage_pipeline"])
@spec("Move an opportunity to a new stage (maturity re-graded automatically)", "Pipeline", {"stage": "qualification|discovery|proposal|negotiation|contract_review|closed_won|closed_lost"})
def opportunity_stage(opp_id):
    st = (request.get_json(silent=True) or {}).get("stage")
    if st not in pipe.OPP_STAGES:
        return api_error("Invalid stage")
    res = pipe.update_opportunity_stage(opp_id, st, changed_by=g.api_user, reason="api")
    return api_ok(res) if res else api_error("Not found", 404)


# ── Contracts & ERP ──────────────────────────────────────────────────────────

@bp.route("/v1/contracts")
@api_auth()
@spec("Search the contract repository (q=, status=)", "Contracts")
def contracts():
    rows = contract_service.search(request.args.get("q", ""), request.args.get("status", ""), request.args.get("type", ""), limit=_page()[0])
    out = [{k: r[k] for k in ("id", "contract_number", "title", "type", "status", "company_name", "effective_date", "expiry_date",
                              "annual_value", "currency", "erp_ref")} for r in rows]
    return api_ok(redact(out, ["annual_value"]))


@bp.route("/v1/contracts/renewals")
@api_auth()
@spec("Renewal health buckets (due / at risk / renegotiation / renewed)", "Contracts")
def renewals():
    b = contract_service.renewal_dashboard()
    for lst in b.values():
        redact(lst, ["annual_value"])
    return api_ok(b)


@bp.route("/v1/contracts/<contract_id>/billing", methods=["POST"])
@api_auth(allow_jwt=False)
@spec("ERP → Nexus: record ERP reference / billing status for a contract", "ERP", {"erp_ref": "string", "billing_status": "string"})
def contract_billing(contract_id):
    try:
        return api_ok(integ.ingest_billing(contract_id, request.get_json(silent=True) or {}))
    except LookupError as e:
        return api_error(str(e), 404)


# ── Cross-sell / usage ───────────────────────────────────────────────────────

@bp.route("/v1/usage", methods=["POST"])
@api_auth(caps=["record_usage"])
@spec("Ingest service-usage readings (object or list) — triggers capacity alerts", "Usage",
      {"account_id": "uuid", "product_id": "integer", "metric_name": "rack_utilization_pct", "value": "number", "capacity": "number (optional)"})
def usage():
    d = request.get_json(silent=True)
    items = d if isinstance(d, list) else [d or {}]
    results, errors = [], []
    for i, it in enumerate(items[:500]):
        try:
            results.append(engine.record_usage(it.get("account_id"), it.get("product_id"), it.get("metric_name"), it.get("value"), it.get("capacity"), it.get("recorded_at")))
        except (ValueError, LookupError, TypeError) as e:
            errors.append({"index": i, "error": str(e)})
    for acc in {r["account_id"] for r in results}:
        engine.run_rules(acc)
    return (api_ok({"ingested": len(results), "errors": errors}), 207 if errors and results else 400 if errors else 201)


@bp.route("/v1/recommendations")
@api_auth()
@spec("Ranked cross-sell recommendations with probability, confidence and signals", "Cross-sell")
def recommendations():
    rows = query_all("""SELECT r.id, a.company_name, p.name AS product, r.probability, r.confidence, r.revenue_impact, r.priority_score, r.signals
                        FROM recommendations r JOIN accounts a ON a.id = r.account_id JOIN products p ON p.id = r.product_id
                        WHERE r.status = 'suggested' ORDER BY r.priority_score DESC LIMIT 100""")
    return api_ok(redact(rows, ["revenue_impact", "priority_score"]))


# ── Inbound channels ─────────────────────────────────────────────────────────

@bp.route("/v1/inbound/email", methods=["POST"])
@api_auth(allow_jwt=False)
@spec("Email sync webhook: associates an inbound/outbound email to the matching account", "Channels", {"from": "email", "to": "email", "subject": "string", "body": "string"})
def inbound_email():
    d = request.get_json(silent=True) or {}
    addr = (d.get("from") if d.get("direction", "inbound") == "inbound" else d.get("to") or "").strip().lower()
    c = query_one("SELECT id, account_id FROM contacts WHERE LOWER(email) = ?", (addr,))
    integ._record_comm("email", d.get("direction", "inbound"), addr, d.get("subject"), d.get("body"), "received", c["account_id"] if c else None, c["id"] if c else None)
    return api_ok({"matched": bool(c), "account_id": c["account_id"] if c else None}), 201


@bp.route("/v1/inbound/call", methods=["POST"])
@api_auth(allow_jwt=False)
@spec("CTI webhook: log a call and return the caller's account for screen-pop", "Channels", {"number": "+260…", "direction": "inbound|outbound", "notes": "string"})
def inbound_call():
    d = request.get_json(silent=True) or {}
    c = integ.screen_pop(d.get("number", ""))
    integ.log_call(c["account_id"] if c else None, c["id"] if c else None, d.get("direction", "inbound"), d.get("notes") or "Call via CTI")
    return api_ok({"matched": bool(c), "account_id": c["account_id"] if c else None, "contact": c["full_name"] if c else None,
                   "screen_pop_url": f"/cims/accounts/{c['account_id']}" if c else None}), 201


@bp.route("/v1/espf/opportunities", methods=["POST"])
@api_auth(allow_jwt=False)
@spec("eSPF Bridge inbound: upsert an opportunity (match on nexus_id, else create on named account)", "eSPF",
      {"nexus_id": "uuid (optional)", "account": "company name", "deal_name": "string", "stage": "string", "amount": "number"})
def espf_opportunity():
    try:
        return api_ok(integ.upsert_espf_opportunity(request.get_json(silent=True) or {})), 201
    except (LookupError, ValueError, KeyError) as e:
        return api_error(str(e), 404 if isinstance(e, LookupError) else 400)


# ── OpenAPI ──────────────────────────────────────────────────────────────────

def build_openapi():
    import re
    paths = {}
    for rule in current_app.url_map.iter_rules():
        if not rule.rule.startswith("/api/") or rule.endpoint.endswith(("openapi", "docs")):
            continue
        fn = current_app.view_functions[rule.endpoint]
        meta = getattr(fn, "_openapi", None)
        if not meta:
            continue
        path = re.sub(r"<(?:\w+:)?(\w+)>", r"{\1}", rule.rule)
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            op = {"summary": meta["summary"], "tags": [meta["tag"]], "operationId": f"{rule.endpoint}_{method.lower()}",
                  "parameters": [{"name": n, "in": "path", "required": True, "schema": {"type": "string"}} for n in rule.arguments],
                  "responses": {"200": {"description": "Success — {ok: true, data: …}"}, "401": {"description": "Missing / invalid credentials"}}}
            if meta["auth"] != "none":
                op["security"] = [{"bearerAuth": []}]
            if meta["body"] and method in ("POST", "PUT", "PATCH"):
                op["requestBody"] = {"required": True, "content": {"application/json": {"schema": {"type": "object", "properties": {k: {"type": "string", "description": str(v)} for k, v in meta["body"].items()}}}}}
            paths.setdefault(path, {})[method.lower()] = op
    return {"openapi": "3.0.3",
            "info": {"title": "Infratel Nexus 360 API", "version": "1.0.0",
                     "description": "Authenticate with a JWT (POST /api/auth/token) for user-context calls, or an API key (Authorization: Bearer <key> / X-API-Key) for system-to-system calls. Pricing and PII fields are redacted according to the caller's role."},
            "components": {"securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT or API key"}}},
            "paths": dict(sorted(paths.items()))}


@bp.route("/openapi.json")
def openapi():
    return jsonify(build_openapi())


@bp.route("/docs")
def docs():
    return render_template("api/docs.html", title="API Documentation", spec=build_openapi())
