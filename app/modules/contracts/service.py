"""Contract lifecycle: template generation, versioning, PDF, e-signature routing, renewals.

Lifecycle:  draft â†’ in_review â†’ pending_signature â†’ active â†’ (renewed | expired | terminated)
E-signature: signatories share a sign_order; the same order = parallel, ascending order = sequential.
Only the signers in the lowest pending order may sign; the next group is notified when it completes.
"""
import html
import os
import re
import secrets
import uuid
from datetime import timedelta

from flask import current_app, request

from app.db import execute, query_all, query_one, transaction
from app.pdf import html_to_blocks, html_to_text, render_pdf
from app.settings import get_int
from app.utils import (days_until, in_hours, now_iso, parse_dt, today, today_iso, utcnow, to_float)
from app.modules.contracts.templates_default import DEFAULT_SLA_TERMS, DEFAULT_TEMPLATES

CONTRACT_TYPES = ("msa", "sla", "addendum", "nda")
PRICING_KEYS = {"acv", "discount_clause"}
_PRICING_SPAN = re.compile(r'<span class="pricing">.*?</span>', re.S)


def redact_pricing(body_html):
    """Hide template-generated pricing (annual value, discount) from roles that may not see it."""
    if not body_html:
        return body_html
    return _PRICING_SPAN.sub('<span class="pricing">[restricted]</span>', body_html)


def visible_body(body_html):
    from app.permissions import can
    return body_html if can("view_pricing") else redact_pricing(body_html)
THRESHOLDS = (180, 90, 60, 30)
TRANSITIONS = {
    "draft": {"in_review", "active"},
    "in_review": {"draft", "pending_signature", "active"},
    "pending_signature": {"in_review"},
    "active": {"terminated"},
    "expired": set(), "terminated": set(), "renewed": set(),
}
EDITABLE = {"draft", "in_review"}


# â”€â”€ Templates & body generation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def ensure_default_templates():
    if query_one("SELECT COUNT(*) AS n FROM contract_templates")["n"]:
        return
    for name, typ, body in DEFAULT_TEMPLATES:
        execute("INSERT INTO contract_templates (name, type, body_html, is_active) VALUES (?,?,?,?)", (name, typ, body, True))


def _services_html(account_id):
    rows = query_all("""SELECT p.name, s.monthly_value FROM account_services s JOIN products p ON p.id = s.product_id
                        WHERE s.account_id = ? AND s.is_active = ? ORDER BY p.name""", (account_id, True))
    if not rows:
        return "<ul><li>Services as described in the attached order form.</li></ul>"
    return "<ul>" + "".join(f"<li>{html.escape(r['name'])}</li>" for r in rows) + "</ul>"


def render_body(template_body: str, contract: dict) -> str:
    """Fill {{placeholders}} from the CIMS account record + contract fields (values are HTML-escaped)."""
    acc = query_one("""SELECT a.*, v.name AS vertical FROM accounts a LEFT JOIN verticals v ON v.id = a.vertical_id WHERE a.id = ?""",
                    (contract["account_id"],)) or {}
    contact = (query_one("""SELECT full_name, job_title FROM contacts WHERE account_id = ?
                            ORDER BY CASE decision_role WHEN 'economic_buyer' THEN 0 WHEN 'champion' THEN 1 ELSE 2 END LIMIT 1""",
                         (contract["account_id"],)) or {})
    eff, exp = contract.get("effective_date"), contract.get("expiry_date")
    term = ""
    if eff and exp and parse_dt(eff) and parse_dt(exp):
        term = str(round((parse_dt(exp) - parse_dt(eff)).days / 30.4))
    disc = to_float(contract.get("discount_pct"))
    values = {
        "company_name": acc.get("company_name"), "account_region": acc.get("region") or "â€”", "account_country": acc.get("country") or "Zambia",
        "vertical": acc.get("vertical") or "", "contact_name": contact.get("full_name") or "the authorised representative",
        "contact_title": contact.get("job_title") or "", "contract_number": contract.get("contract_number") or "(to be assigned)",
        "title": contract.get("title"), "effective_date": eff or "(on signature)", "expiry_date": exp or "(to be agreed)",
        "term_months": term or "12", "acv": f"{to_float(contract.get('annual_value')):,.2f}", "currency": contract.get("currency") or "ZMW",
        "sla_terms": contract.get("sla_terms") or DEFAULT_SLA_TERMS.get(contract.get("type"), ""), "today": today_iso(),
        "auto_renew": "yes" if contract.get("auto_renew") else "no",
        "discount_clause": f"A discount of {disc:g}% has been applied to list pricing." if disc else "",
    }
    def sub(m):
        key = m.group(1).strip()
        if key == "services_list":
            return _services_html(contract["account_id"])
        text = html.escape(str(values.get(key, "")))
        if key in PRICING_KEYS and text:
            return f'<span class="pricing">{text}</span>'        # field-level RBAC: redacted for roles without view_pricing
        return text
    return re.sub(r"\{\{\s*(\w+)\s*\}\}", sub, template_body)


# â”€â”€ Create / version â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _next_number():
    n = query_one("SELECT COUNT(*) AS n FROM contracts")["n"]
    while True:
        n += 1
        num = f"NX-{today().year}-{n:04d}"
        if not query_one("SELECT id FROM contracts WHERE contract_number = ?", (num,)):
            return num


def create_contract(data: dict, user_id) -> str:
    ctype = data.get("type") if data.get("type") in CONTRACT_TYPES else "msa"
    if not data.get("account_id") or not (data.get("title") or "").strip():
        raise ValueError("Account and title are required")
    cid = str(uuid.uuid4())
    c = {"id": cid, "account_id": data["account_id"], "title": data["title"].strip(), "type": ctype,
         "contract_number": _next_number(), "effective_date": data.get("effective_date") or None,
         "expiry_date": data.get("expiry_date") or None, "annual_value": data.get("annual_value") or None,
         "currency": data.get("currency") or "ZMW", "auto_renew": bool(data.get("auto_renew")),
         "sla_terms": (data.get("sla_terms") or "").strip() or DEFAULT_SLA_TERMS.get(ctype, ""),
         "discount_pct": data.get("discount_pct") or None}
    tpl_id = data.get("template_id") or None
    body = ""
    if tpl_id:
        t = query_one("SELECT body_html FROM contract_templates WHERE id = ?", (int(tpl_id),))
        if t:
            body = render_body(t["body_html"], c)
    with transaction():
        execute("""INSERT INTO contracts (id, account_id, opportunity_id, template_id, contract_number, title, type, status,
                       effective_date, expiry_date, annual_value, currency, auto_renew, sla_terms, discount_pct, owner_id,
                       renewed_from_id, current_version)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, c["account_id"], data.get("opportunity_id") or None, int(tpl_id) if tpl_id else None, c["contract_number"],
                 c["title"], ctype, "draft", c["effective_date"], c["expiry_date"], c["annual_value"], c["currency"],
                 c["auto_renew"], c["sla_terms"], c["discount_pct"], user_id, data.get("renewed_from_id") or None, 1))
        execute("""INSERT INTO contract_versions (id, contract_id, version_no, body_html, change_summary, created_by)
                   VALUES (?,?,?,?,?,?)""", (str(uuid.uuid4()), cid, 1, body, data.get("change_summary") or "Initial draft", user_id))
    return cid


def latest_version(contract_id):
    return query_one("""SELECT v.* FROM contract_versions v JOIN contracts c ON c.id = v.contract_id
                        WHERE v.contract_id = ? ORDER BY v.version_no DESC LIMIT 1""", (contract_id,))


def add_version(contract_id: str, body_html: str, summary: str, user_id) -> int:
    c = query_one("SELECT status, current_version FROM contracts WHERE id = ?", (contract_id,))
    if not c:
        raise LookupError("Contract not found")
    if c["status"] not in EDITABLE:
        raise ValueError("Only draft / in-review contracts can be edited â€” create an addendum or renewal instead")
    n = int(c["current_version"]) + 1
    with transaction():
        execute("""INSERT INTO contract_versions (id, contract_id, version_no, body_html, change_summary, created_by)
                   VALUES (?,?,?,?,?,?)""", (str(uuid.uuid4()), contract_id, n, body_html, (summary or "Edited").strip(), user_id))
        execute("UPDATE contracts SET current_version = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (n, contract_id))
    return n


def regenerate_from_template(contract_id: str, user_id) -> int:
    c = query_one("SELECT * FROM contracts WHERE id = ?", (contract_id,))
    t = query_one("SELECT body_html FROM contract_templates WHERE id = ?", (c["template_id"],)) if c and c["template_id"] else None
    if not t:
        raise ValueError("Contract was not created from a template")
    return add_version(contract_id, render_body(t["body_html"], c), "Regenerated from template with current account data", user_id)


# â”€â”€ PDF + repository â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def contract_pdf(contract_id: str) -> tuple[bytes, str]:
    c = query_one("""SELECT c.*, a.company_name FROM contracts c JOIN accounts a ON a.id = c.account_id WHERE c.id = ?""", (contract_id,))
    v = latest_version(contract_id)
    blocks = [("meta", f"{c['contract_number']} Â· version {v['version_no'] if v else 1} Â· status: {c['status']} Â· {c['company_name']}")]
    blocks += html_to_blocks(visible_body(v["body_html"]) if v and v["body_html"] else "<p>(No body text â€” see attached document.)</p>")
    sigs = query_all("SELECT * FROM contract_signatories WHERE contract_id = ? ORDER BY sign_order, full_name", (contract_id,))
    if sigs:
        blocks.append(("h1", "Signatures"))
        for s in sigs:
            when = f" on {str(s['signed_at'])[:16]}" if s["signed_at"] else ""
            sig = f" â€” signed as â€œ{str(s['signature_data']).splitlines()[0]}â€" if s["signed_at"] and s["signature_data"] else ""
            blocks.append(("li", f"{s['full_name']} ({s['email']}) â€” {s['status'].upper()}{when}{sig}"))
    return render_pdf(c["title"], blocks), f"{c['contract_number']}.pdf"


def upload_dir(contract_id):
    d = os.path.join(current_app.config["UPLOAD_DIR"], "contracts", contract_id)
    os.makedirs(d, exist_ok=True)
    return d


def store_pdf_upload(contract_id: str, file_storage, user_id) -> str:
    name = file_storage.filename or "contract.pdf"
    data = file_storage.read()
    if not name.lower().endswith(".pdf") or not data.startswith(b"%PDF"):
        raise ValueError("Only PDF files are accepted")
    stored = f"{uuid.uuid4().hex}.pdf"
    with open(os.path.join(upload_dir(contract_id), stored), "wb") as fh:
        fh.write(data)
    rel = f"contracts/{contract_id}/{stored}"
    with transaction():
        execute("UPDATE contracts SET pdf_path = ?, pdf_filename = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (rel, re.sub(r"[^\w.\- ]", "_", os.path.basename(name))[:120], contract_id))
        c = query_one("SELECT status, current_version FROM contracts WHERE id = ?", (contract_id,))
        prev = latest_version(contract_id)
        if c["status"] in EDITABLE or not prev:
            n = int(c["current_version"]) + (1 if prev else 0)
            if prev:
                execute("UPDATE contracts SET current_version = ? WHERE id = ?", (n, contract_id))
            execute("""INSERT INTO contract_versions (id, contract_id, version_no, body_html, pdf_path, change_summary, created_by)
                       VALUES (?,?,?,?,?,?,?)""",
                    (str(uuid.uuid4()), contract_id, n, prev["body_html"] if prev else None, rel, f"PDF uploaded: {name}", user_id))
        else:
            execute("UPDATE contract_versions SET pdf_path = ? WHERE contract_id = ? AND version_no = ?", (rel, contract_id, prev["version_no"]))
    return rel


def search(q: str = "", status: str = "", ctype: str = "", account_id: str = "", limit: int = 100) -> list[dict]:
    """Repository search across metadata AND the full text of the current version (clause retrieval)."""
    sql = """SELECT c.*, a.company_name, v.body_html FROM contracts c JOIN accounts a ON a.id = c.account_id
             LEFT JOIN contract_versions v ON v.contract_id = c.id AND v.version_no = c.current_version WHERE 1=1"""
    params = []
    if status: sql += " AND c.status = ?"; params.append(status)
    if ctype: sql += " AND c.type = ?"; params.append(ctype)
    if account_id: sql += " AND c.account_id = ?"; params.append(account_id)
    if q:
        like = f"%{q.strip().lower()}%"
        sql += """ AND (LOWER(c.title) LIKE ? OR LOWER(COALESCE(c.contract_number,'')) LIKE ? OR LOWER(a.company_name) LIKE ?
                        OR LOWER(COALESCE(v.body_html,'')) LIKE ? OR LOWER(COALESCE(c.sla_terms,'')) LIKE ?)"""
        params += [like] * 5
    sql += " ORDER BY c.expiry_date LIMIT ?"
    params.append(limit)
    rows = query_all(sql, params)
    from app.permissions import can
    restricted = not can("view_pricing")
    if restricted and q:
        needle = q.strip().lower()
        rows = [r for r in rows if needle in " ".join(str(r.get(k) or "") for k in ("title", "contract_number", "company_name", "sla_terms")).lower()
                or needle in html_to_text(redact_pricing(r.get("body_html") or "")).lower()]
    for r in rows:
        r["snippet"] = None
        if q and r.get("body_html"):
            text = html_to_text(visible_body(r["body_html"]))
            i = text.lower().find(q.strip().lower())
            if i >= 0:
                s = text[max(0, i - 70): i + len(q) + 110].replace("\n", " ")
                esc = html.escape(s)
                r["snippet"] = re.sub(f"({re.escape(html.escape(q.strip()))})", r"<mark>\1</mark>", esc, flags=re.I)
        r.pop("body_html", None)
    return rows


# â”€â”€ Status & e-signature â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def _base_url():
    try:
        return request.host_url.rstrip("/")
    except RuntimeError:
        return current_app.config.get("BASE_URL", "http://localhost:5000")


def _notify(user_id, title, body, link):
    if user_id:
        execute("INSERT INTO notifications (id, user_id, title, body, link, is_read) VALUES (?,?,?,?,?,?)",
                (str(uuid.uuid4()), user_id, title, body, link, False))


def _notify_customer_submission(contract_id: str, c: dict, user_id):
    """Email the account's primary contact when a contract is submitted for review."""
    try:
        from app.modules.integrations import service as integ
        contact = query_one(
            """SELECT id, full_name, email FROM contacts
               WHERE account_id = ? AND email IS NOT NULL
               ORDER BY CASE decision_role WHEN 'economic_buyer' THEN 0
                                           WHEN 'champion' THEN 1 ELSE 2 END
               LIMIT 1""",
            (c["account_id"],))
        if not contact or not contact["email"]:
            return
        acc = query_one("SELECT company_name FROM accounts WHERE id = ?", (c["account_id"],))
        sender = query_one("SELECT full_name FROM users WHERE id = ?", (user_id,)) if user_id else None
        sender_name = (sender or {}).get("full_name") or "Infratel"
        company = (acc or {}).get("company_name") or "your organisation"
        subject = f"Contract submitted for review: {c['contract_number']} — {c['title']}"
        body = (
            f"Dear {contact['full_name']},\n\n"
            f"We are pleased to inform you that the following contract has been submitted for review:\n\n"
            f"  Contract: {c['contract_number']} — {c['title']}\n"
            f"  Account:  {company}\n\n"
            f"Our team will complete the internal review shortly. Once approved, the contract will be "
            f"sent to you for signature and you will receive a separate email with a secure signing link.\n\n"
            f"If you have any questions in the meantime, please do not hesitate to contact us.\n\n"
            f"Kind regards,\n{sender_name}\nInfratel"
        )
        integ.send_email(
            subject=subject,
            to=contact["email"],
            body=body,
            account_id=c["account_id"],
            contact_id=contact["id"],
            user_id=user_id,
            log=True,
        )
    except Exception:
        pass   # never block the status transition over a notification failure


def set_status(contract_id: str, new_status: str, user_id, can_approve_discount=False) -> str:
    c = query_one("SELECT * FROM contracts WHERE id = ?", (contract_id,))
    if not c:
        raise LookupError("Contract not found")
    if new_status not in TRANSITIONS.get(c["status"], set()):
        raise ValueError(f"Cannot move from {c['status'].replace('_', ' ')} to {new_status.replace('_', ' ')}")
    if new_status == "pending_signature":
        sigs = query_one("SELECT COUNT(*) AS n FROM contract_signatories WHERE contract_id = ?", (contract_id,))["n"]
        if not sigs:
            raise ValueError("Add at least one signatory before sending for signature")
        if to_float(c.get("discount_pct")) > 0 and not c.get("discount_approved"):
            raise ValueError("Discount requires sales-manager approval before the contract can be sent for signature")
    with transaction():
        execute("UPDATE contracts SET status = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (new_status, contract_id))
        if new_status == "in_review":
            _notify_customer_submission(contract_id, c, user_id)
        if new_status == "pending_signature":
            execute("""UPDATE contract_signatories SET status = 'pending', notified_at = NULL, expires_at = NULL, decline_reason = NULL
                       WHERE contract_id = ? AND status IN ('declined','expired')""", (contract_id,))
            _advance_signing(contract_id)
            if c["opportunity_id"]:
                _move_opportunity(c["opportunity_id"], "contract_review", user_id, "e-signature initiated")
        if new_status == "active":
            _finalize(contract_id, user_id, offline=True)
    return new_status


def _move_opportunity(opp_id, stage, user_id, reason):
    from app.modules.pipeline import service as pipe
    opp = query_one("SELECT stage FROM opportunities WHERE id = ?", (opp_id,))
    order = list(pipe.OPP_STAGES)
    if opp and opp["stage"] not in ("closed_won", "closed_lost") and order.index(stage) > order.index(opp["stage"]):
        pipe.update_opportunity_stage(opp_id, stage, changed_by=user_id, reason=reason)


def current_group(contract_id):
    r = query_one("SELECT MIN(sign_order) AS o FROM contract_signatories WHERE contract_id = ? AND status = 'pending'", (contract_id,))
    return r["o"] if r else None


def _advance_signing(contract_id):
    """Notify (email + SMS where a phone is known) every pending signer whose turn has arrived."""
    from app.modules.integrations import service as integ
    order = current_group(contract_id)
    if order is None:
        return 0
    c = query_one("SELECT title, contract_number, owner_id FROM contracts WHERE id = ?", (contract_id,))
    days = get_int("signature_valid_days", 14)
    sent = 0
    for s in query_all("""SELECT s.*, ct.phone FROM contract_signatories s LEFT JOIN contacts ct ON ct.id = s.contact_id
                          WHERE s.contract_id = ? AND s.status = 'pending' AND s.sign_order = ? AND s.notified_at IS NULL""",
                       (contract_id, order)):
        link = f"{_base_url()}/contracts/sign/{s['sign_token']}"
        execute("UPDATE contract_signatories SET notified_at = ?, expires_at = ? WHERE id = ?",
                (now_iso(), in_hours(days * 24), s["id"]))
        integ.send_email(s["email"], f"Signature requested: {c['title']}",
                         f"Dear {s['full_name']},\n\nPlease review and sign {c['contract_number']} â€” {c['title']}:\n{link}\n\nThis link expires in {days} days.",
                         account_id=None, contact_id=s["contact_id"], log=True)
        if s.get("phone"):
            integ.send_sms(s["phone"], f"Infratel: please sign {c['contract_number']}: {link}", contact_id=s["contact_id"], log=True)
        sent += 1
    return sent


def add_signatory(contract_id, full_name, email, sign_order=1, contact_id=None, user_id=None):
    c = query_one("SELECT status FROM contracts WHERE id = ?", (contract_id,))
    if not c:
        raise LookupError("Contract not found")
    sid = str(uuid.uuid4())
    execute("""INSERT INTO contract_signatories (id, contract_id, contact_id, user_id, full_name, email, sign_order, status, sign_token)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (sid, contract_id, contact_id or None, user_id or None, full_name, email, max(1, int(sign_order or 1)), "pending",
             secrets.token_urlsafe(32)))
    return sid


def signer_by_token(token):
    return query_one("""SELECT s.*, c.title AS contract_title, c.id AS contract_id, c.status AS contract_status, c.contract_number,
                               a.company_name FROM contract_signatories s JOIN contracts c ON c.id = s.contract_id
                               JOIN accounts a ON a.id = c.account_id WHERE s.sign_token = ?""", (token,))


def signer_state(sig) -> str:
    """ready | waiting | done | declined | expired | closed"""
    if sig["status"] == "signed":
        return "done"
    if sig["status"] == "declined":
        return "declined"
    if sig["status"] == "expired" or (sig.get("expires_at") and parse_dt(sig["expires_at"]) and parse_dt(sig["expires_at"]) < utcnow()):
        return "expired"
    if sig["contract_status"] != "pending_signature":
        return "closed"
    return "ready" if sig["sign_order"] == current_group(sig["contract_id"]) else "waiting"


def record_signature(token: str, signature_data: str, typed_name: str = "") -> dict:
    sig = signer_by_token(token)
    if not sig:
        raise LookupError("Invalid signing link")
    state = signer_state(sig)
    if state != "ready":
        raise ValueError({"waiting": "It is not your turn to sign yet â€” earlier signatories must sign first.",
                          "done": "You have already signed.", "expired": "This signing link has expired.",
                          "declined": "You declined this contract.", "closed": "This contract is no longer awaiting signature."}[state])
    if not (typed_name or "").strip():
        raise ValueError("Please type your full name to sign")
    with transaction():
        execute("UPDATE contract_signatories SET status = 'signed', signed_at = ?, signature_data = ? WHERE id = ?",
                (now_iso(), typed_name.strip() + (("\n" + signature_data) if (signature_data or "").startswith("data:image") else ""), sig["id"]))
        c = query_one("SELECT owner_id, title FROM contracts WHERE id = ?", (sig["contract_id"],))
        _notify(c["owner_id"], f"Signed: {sig['contract_number']}", f"{sig['full_name']} signed â€œ{c['title']}â€.", f"/contracts/{sig['contract_id']}")
        if query_one("SELECT COUNT(*) AS n FROM contract_signatories WHERE contract_id = ? AND status = 'pending'",
                     (sig["contract_id"],))["n"] == 0:
            _finalize(sig["contract_id"], None)
            completed = True
        else:
            _advance_signing(sig["contract_id"])
            completed = False
    return {"contract_id": sig["contract_id"], "completed": completed, "signer": sig["full_name"]}


def decline_signature(token: str, reason: str) -> dict:
    sig = signer_by_token(token)
    if not sig:
        raise LookupError("Invalid signing link")
    if signer_state(sig) not in ("ready", "waiting"):
        raise ValueError("This signing link is no longer active")
    with transaction():
        execute("UPDATE contract_signatories SET status = 'declined', decline_reason = ?, signed_at = NULL WHERE id = ?",
                ((reason or "").strip() or "No reason given", sig["id"]))
        execute("UPDATE contracts SET status = 'in_review', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (sig["contract_id"],))
        c = query_one("SELECT owner_id FROM contracts WHERE id = ?", (sig["contract_id"],))
        _notify(c["owner_id"], f"Declined: {sig['contract_number']}", f"{sig['full_name']} declined to sign: {reason or 'no reason given'}",
                f"/contracts/{sig['contract_id']}")
    return {"contract_id": sig["contract_id"]}


def regenerate_link(contract_id, sig_id):
    execute("""UPDATE contract_signatories SET sign_token = ?, notified_at = NULL, expires_at = NULL,
               status = CASE WHEN status IN ('declined','expired') THEN 'pending' ELSE status END, decline_reason = NULL
               WHERE id = ? AND contract_id = ? AND status != 'signed'""", (secrets.token_urlsafe(32), sig_id, contract_id))
    if query_one("SELECT status FROM contracts WHERE id = ?", (contract_id,))["status"] == "pending_signature":
        _advance_signing(contract_id)


def expire_signatures() -> int:
    n = 0
    for s in query_all("""SELECT s.id, s.contract_id, c.owner_id, c.contract_number, s.full_name FROM contract_signatories s
                          JOIN contracts c ON c.id = s.contract_id
                          WHERE s.status = 'pending' AND s.expires_at IS NOT NULL AND s.expires_at < ? AND c.status = 'pending_signature'""",
                       (now_iso(),)):
        execute("UPDATE contract_signatories SET status = 'expired' WHERE id = ?", (s["id"],))
        execute("UPDATE contracts SET status = 'in_review' WHERE id = ?", (s["contract_id"],))
        _notify(s["owner_id"], f"Signature link expired: {s['contract_number']}", f"{s['full_name']} did not sign in time â€” regenerate the link.",
                f"/contracts/{s['contract_id']}")
        n += 1
    return n


def _finalize(contract_id, user_id, offline=False):
    c = query_one("SELECT * FROM contracts WHERE id = ?", (contract_id,))
    eff = c["effective_date"] or today_iso()
    exp = c["expiry_date"] or (parse_dt(eff) + timedelta(days=365)).date().isoformat()
    execute("UPDATE contracts SET status = 'active', effective_date = ?, expiry_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (eff, exp, contract_id))
    ensure_alert_rows(contract_id)
    if c["renewed_from_id"]:
        execute("UPDATE contracts SET status = 'renewed', updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'active'", (c["renewed_from_id"],))
    if c["opportunity_id"]:
        from app.modules.pipeline import service as pipe
        pipe.update_opportunity_stage(c["opportunity_id"], "closed_won", changed_by=user_id,
                                      reason="contract signed" if not offline else "contract activated")
    # account ARR follows active contracts
    arr = query_one("SELECT COALESCE(SUM(annual_value),0) AS v, COUNT(*) AS n FROM contracts WHERE account_id = ? AND status = 'active'", (c["account_id"],))
    if arr["n"]:
        execute("UPDATE accounts SET contracted_revenue = ? WHERE id = ?", (arr["v"], c["account_id"]))
    _notify(c["owner_id"], f"Contract active: {c['contract_number']}", f"â€œ{c['title']}â€ is fully executed.", f"/contracts/{contract_id}")
    try:
        from app.modules.integrations import service as integ
        integ.dispatch("contract.activated", "contract", contract_id)
        from app.modules.cims import service as cims
        cims.refresh_account(c["account_id"])
    except Exception:
        pass


# â”€â”€ Renewals â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def ensure_alert_rows(contract_id=None):
    where, params = "status = 'active' AND expiry_date IS NOT NULL", []
    if contract_id:
        where += " AND id = ?"; params.append(contract_id)
    for c in query_all(f"SELECT id FROM contracts WHERE {where}", params):
        for t in THRESHOLDS:
            execute("INSERT INTO renewal_alerts (id, contract_id, days_before) VALUES (?,?,?) ON CONFLICT DO NOTHING",
                    (str(uuid.uuid4()), c["id"], t))


def _recipients(contract, level):
    ids = {contract.get("account_owner") or contract.get("owner_id")} - {None}
    if level <= 90:
        ids |= {u["id"] for u in query_all("SELECT id FROM users WHERE role = 'sales_manager' AND is_active = ?", (True,))}
    if level <= 30:
        ids |= {u["id"] for u in query_all("SELECT id FROM users WHERE role = 'executive' AND is_active = ?", (True,))}
    return ids


def run_renewal_scan() -> dict:
    """Escalating renewal alerts at 180/90/60/30 days, SMS reminders to the client, task creation, expiry handling."""
    from app.modules.integrations import service as integ
    ensure_alert_rows()
    sent = tasks = expired = auto = 0
    rows = query_all("""SELECT c.*, a.company_name, a.owner_id AS account_owner FROM contracts c JOIN accounts a ON a.id = c.account_id
                        WHERE c.status = 'active' AND c.expiry_date IS NOT NULL""")
    for c in rows:
        left = days_until(c["expiry_date"])
        if left is None:
            continue
        if left < 0:
            if c["auto_renew"]:
                new_exp = (parse_dt(c["expiry_date"]) + timedelta(days=365)).date().isoformat()
                execute("UPDATE contracts SET expiry_date = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?", (new_exp, c["id"]))
                execute("UPDATE renewal_alerts SET notified_at = NULL WHERE contract_id = ?", (c["id"],))
                _notify(c["account_owner"], f"Auto-renewed: {c['contract_number']}", f"Extended to {new_exp}.", f"/contracts/{c['id']}")
                auto += 1
            else:
                execute("UPDATE contracts SET status = 'expired', updated_at = CURRENT_TIMESTAMP WHERE id = ?", (c["id"],))
                _notify(c["account_owner"], f"Contract expired: {c['contract_number']}", f"{c['company_name']} â€” {c['title']} has expired.", f"/contracts/{c['id']}")
                expired += 1
            continue
        crossed = [t for t in THRESHOLDS if left <= t]
        if not crossed:
            continue
        pending = [a for a in query_all("SELECT id, days_before FROM renewal_alerts WHERE contract_id = ? AND notified_at IS NULL", (c["id"],))
                   if a["days_before"] in crossed]
        if not pending:
            continue
        level = min(a["days_before"] for a in pending)
        label = {180: "6-month", 90: "90-day", 60: "60-day", 30: "FINAL 30-day"}[level]
        for uid in _recipients(c, level):
            _notify(uid, f"{label} renewal alert: {c['company_name']}",
                    f"{c['contract_number']} â€œ{c['title']}â€ expires {c['expiry_date']} ({left} days). Value {c['currency']} {to_float(c['annual_value']):,.0f}.",
                    f"/contracts/{c['id']}")
            sent += 1
        if level in (60, 30):
            ct = query_one("""SELECT id, phone FROM contacts WHERE account_id = ? AND phone IS NOT NULL
                              ORDER BY CASE decision_role WHEN 'economic_buyer' THEN 0 ELSE 1 END LIMIT 1""", (c["account_id"],))
            if ct:
                integ.send_sms(ct["phone"], f"Infratel: your agreement {c['contract_number']} expires on {c['expiry_date']}. Your account manager will be in touch.",
                               account_id=c["account_id"], contact_id=ct["id"], log=True)
        if not query_one("SELECT id FROM tasks WHERE kind = 'renewal' AND opportunity_id IS NULL AND account_id = ? AND status != 'done' AND title LIKE ?",
                         (c["account_id"], f"%{c['contract_number']}%")):
            execute("""INSERT INTO tasks (id, title, description, assigned_to, account_id, due_at, sla_hours, status, kind)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (str(uuid.uuid4()), f"Renewal: {c['contract_number']} ({c['company_name']})",
                     f"Contract expires {c['expiry_date']}. Start the renewal workflow.", c["account_owner"], c["account_id"],
                     in_hours(max(24, (left - 14) * 24)) if left > 14 else in_hours(24), None, "open", "renewal"))
            tasks += 1
        for a in pending:
            execute("UPDATE renewal_alerts SET notified_at = ? WHERE id = ?", (now_iso(), a["id"]))
    return {"alerts_sent": sent, "tasks_created": tasks, "expired": expired, "auto_renewed": auto}


def start_renewal(contract_id: str, user_id) -> str:
    c = query_one("SELECT * FROM contracts WHERE id = ?", (contract_id,))
    if not c or c["status"] != "active":
        raise ValueError("Only active contracts can be renewed")
    if query_one("""SELECT id FROM contracts WHERE renewed_from_id = ? AND status IN ('draft','in_review','pending_signature')""", (contract_id,)):
        raise ValueError("A renewal is already in progress")
    start = (parse_dt(c["expiry_date"]) + timedelta(days=1)).date()
    new_id = create_contract({
        "account_id": c["account_id"], "opportunity_id": c["opportunity_id"], "template_id": c["template_id"], "type": c["type"],
        "title": f"{c['title']} (Renewal)", "effective_date": start.isoformat(),
        "expiry_date": (start + timedelta(days=364)).isoformat(), "annual_value": c["annual_value"], "currency": c["currency"],
        "auto_renew": c["auto_renew"], "sla_terms": c["sla_terms"], "renewed_from_id": contract_id,
        "change_summary": f"Renewal draft generated from {c['contract_number']}"}, user_id)
    old = latest_version(contract_id)
    if old and old["body_html"]:
        execute("UPDATE contract_versions SET body_html = ? WHERE contract_id = ? AND version_no = 1", (old["body_html"], new_id))
    return new_id


def renewal_dashboard() -> dict:
    rows = query_all("""SELECT c.id, c.contract_number, c.title, c.expiry_date, c.annual_value, c.currency, a.company_name, a.status AS account_status,
                               a.id AS account_id FROM contracts c JOIN accounts a ON a.id = c.account_id
                        WHERE c.status = 'active' AND c.expiry_date IS NOT NULL ORDER BY c.expiry_date""")
    buckets = {"due": [], "at_risk": [], "renegotiation": [], "renewed": []}
    for r in rows:
        r["days_left"] = days_until(r["expiry_date"])
        if r["days_left"] is None or r["days_left"] > 180:
            continue
        succ = query_one("SELECT id, status FROM contracts WHERE renewed_from_id = ? ORDER BY created_at DESC LIMIT 1", (r["id"],))
        r["successor"] = succ
        if succ and succ["status"] in ("draft", "in_review", "pending_signature"):
            buckets["renegotiation"].append(r)
        elif r["days_left"] <= 30 or r["account_status"] == "at_risk":
            buckets["at_risk"].append(r)
        else:
            buckets["due"].append(r)
    buckets["renewed"] = query_all("""SELECT c.id, c.contract_number, c.title, c.expiry_date, c.annual_value, c.currency, a.company_name,
                                             a.id AS account_id FROM contracts c JOIN accounts a ON a.id = c.account_id
                                      WHERE c.status = 'renewed' ORDER BY c.updated_at DESC LIMIT 15""")
    return buckets

