"""Contract Management Lifecycle.  OWNER: Person 5."""
import os
from flask import (Blueprint, render_template, request, redirect, url_for, flash, session, Response,
                   send_file, current_app, abort)
from app.db import query_all, query_one, execute
from app.utils import api_ok, audit, diff
from app.permissions import capability_required, can, redact
from app.modules.auth.routes import login_required
from app.modules.contracts import service

bp = Blueprint("contracts", __name__)


def _masked(version):
    if version and version.get("body_html"):
        version = dict(version, body_html=service.visible_body(version["body_html"]))
    return version


def _lookups():
    service.ensure_default_templates()
    return dict(accounts=query_all("SELECT id, company_name FROM accounts ORDER BY company_name"),
                templates=query_all("SELECT id, name, type FROM contract_templates WHERE is_active = ? ORDER BY name", (True,)),
                types=service.CONTRACT_TYPES)


@bp.route("/")
@login_required
def index():
    q, status, ctype = request.args.get("q", "").strip(), request.args.get("status", ""), request.args.get("type", "")
    rows = service.search(q, status, ctype)
    audit("view", "contract_repository", None, {"q": q} if q else {})
    return render_template("contracts/index.html", title="Contracts", contracts=rows, q=q, status=status, ctype=ctype,
                           statuses=list(service.TRANSITIONS), types=service.CONTRACT_TYPES)


@bp.route("/renewals")
@login_required
def renewals():
    return render_template("contracts/renewals.html", title="Renewal Health", b=service.renewal_dashboard())


@bp.route("/new", methods=["GET", "POST"])
@capability_required("manage_contracts")
def new():
    if request.method == "POST":
        f = request.form.to_dict()
        f["auto_renew"] = bool(request.form.get("auto_renew"))
        if not can("view_pricing"):
            f.pop("annual_value", None)
        if f.get("discount_pct") and not can("approve_discount"):
            f["discount_pct"] = f["discount_pct"]            # allowed to propose; approval is a separate step
        try:
            cid = service.create_contract(f, session["user_id"])
        except ValueError as e:
            flash(str(e))
            return redirect(url_for("contracts.new"))
        audit("create", "contract", cid, {"title": f.get("title"), "type": f.get("type")})
        flash("Contract created from template â€” review the generated text, then submit for review.")
        return redirect(url_for("contracts.detail", contract_id=cid))
    return render_template("contracts/contract_form.html", title="New Contract", contract=None,
                           preselect=request.args.get("account_id", ""), opp_id=request.args.get("opportunity_id", ""),
                           **_lookups())


@bp.route("/<contract_id>")
@login_required
def detail(contract_id):
    c = query_one("""SELECT c.*, a.company_name, t.name AS template_name FROM contracts c JOIN accounts a ON a.id = c.account_id
                     LEFT JOIN contract_templates t ON t.id = c.template_id WHERE c.id = ?""", (contract_id,))
    if not c:
        return "Contract not found", 404
    audit("view", "contract", contract_id)
    return render_template(
        "contracts/detail.html", title=c["contract_number"] or c["title"], c=c, version=_masked(service.latest_version(contract_id)),
        versions=query_all("""SELECT v.*, u.full_name AS author FROM contract_versions v LEFT JOIN users u ON u.id = v.created_by
                              WHERE v.contract_id = ? ORDER BY v.version_no DESC""", (contract_id,)),
        sigs=query_all("SELECT * FROM contract_signatories WHERE contract_id = ? ORDER BY sign_order, full_name", (contract_id,)),
        contacts=query_all("SELECT id, full_name, email FROM contacts WHERE account_id = ? AND email IS NOT NULL", (c["account_id"],)),
        alerts=query_all("SELECT * FROM renewal_alerts WHERE contract_id = ? ORDER BY days_before DESC", (contract_id,)),
        successor=query_one("SELECT id, contract_number, status FROM contracts WHERE renewed_from_id = ? ORDER BY created_at DESC LIMIT 1", (contract_id,)),
        predecessor=query_one("SELECT id, contract_number FROM contracts WHERE id = ?", (c["renewed_from_id"],)) if c["renewed_from_id"] else None,
        current_group=service.current_group(contract_id), transitions=service.TRANSITIONS.get(c["status"], set()),
        editable=c["status"] in service.EDITABLE)


@bp.route("/<contract_id>/versions/<int:n>")
@login_required
def version_view(contract_id, n):
    v = query_one("SELECT * FROM contract_versions WHERE contract_id = ? AND version_no = ?", (contract_id, n))
    c = query_one("SELECT id, contract_number, title FROM contracts WHERE id = ?", (contract_id,))
    if not v or not c:
        return "Not found", 404
    return render_template("contracts/version.html", title=f"{c['contract_number']} v{n}", v=_masked(v), c=c)


@bp.route("/<contract_id>/edit", methods=["GET", "POST"])
@capability_required("manage_contracts")
def edit(contract_id):
    c = query_one("SELECT * FROM contracts WHERE id = ?", (contract_id,))
    if not c:
        return "Not found", 404
    if request.method == "POST":
        before = dict(c)
        fields = {k: (request.form.get(k) or None) for k in ("title", "effective_date", "expiry_date", "sla_terms")}
        fields["currency"] = request.form.get("currency") or "ZMW"
        if can("view_pricing"):
            fields["annual_value"] = request.form.get("annual_value") or None
            fields["discount_pct"] = request.form.get("discount_pct") or None
        fields["auto_renew"] = bool(request.form.get("auto_renew"))
        try:
            if c["status"] not in service.EDITABLE:
                raise ValueError("Executed contracts are immutable â€” use a renewal or addendum.")
            sets = ", ".join(f"{k} = ?" for k in fields)
            # a changed discount invalidates earlier approval
            reset = ", discount_approved = ?" if str(fields.get("discount_pct") or "") != str(c.get("discount_pct") or "") else ""
            execute(f"UPDATE contracts SET {sets}{reset}, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                    list(fields.values()) + ([False] if reset else []) + [contract_id])
            body = request.form.get("body_html")
            latest = service.latest_version(contract_id)
            if body is not None and body != (latest or {}).get("body_html"):
                service.add_version(contract_id, body, request.form.get("change_summary") or "Edited", session["user_id"])
        except ValueError as e:
            flash(str(e))
            return redirect(url_for("contracts.detail", contract_id=contract_id))
        audit("update", "contract", contract_id, diff(before, fields, list(fields)))
        flash("Contract saved.")
        return redirect(url_for("contracts.detail", contract_id=contract_id))
    return render_template("contracts/edit.html", title="Edit contract", c=c, version=service.latest_version(contract_id))


@bp.route("/<contract_id>/regenerate", methods=["POST"])
@capability_required("manage_contracts")
def regenerate(contract_id):
    try:
        n = service.regenerate_from_template(contract_id, session["user_id"])
        audit("update", "contract", contract_id, {"action": "regenerated", "version": n})
        flash(f"Body regenerated from the template with the current account data (v{n}).")
    except (ValueError, LookupError) as e:
        flash(str(e))
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/status", methods=["POST"])
@capability_required("manage_contracts")
def status(contract_id):
    new_status = request.form.get("status")
    try:
        before = query_one("SELECT status FROM contracts WHERE id = ?", (contract_id,))
        service.set_status(contract_id, new_status, session["user_id"], can("approve_discount"))
        audit("update", "contract", contract_id, {"status": [before["status"], new_status]})
        flash(f"Status â†’ {new_status.replace('_', ' ')}." + (" Signature requests sent." if new_status == "pending_signature" else ""))
    except (ValueError, LookupError) as e:
        flash(str(e))
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/approve-discount", methods=["POST"])
@capability_required("approve_discount")
def approve_discount(contract_id):
    execute("UPDATE contracts SET discount_approved = ? WHERE id = ?", (True, contract_id))
    audit("update", "contract", contract_id, {"discount_approved": True, "approver": session.get("user_id")})
    flash("Discount approved.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/renew", methods=["POST"])
@capability_required("manage_contracts")
def renew(contract_id):
    try:
        nid = service.start_renewal(contract_id, session["user_id"])
    except ValueError as e:
        flash(str(e))
        return redirect(url_for("contracts.detail", contract_id=contract_id))
    audit("create", "contract", nid, {"renewal_of": contract_id})
    flash("Renewal draft created.")
    return redirect(url_for("contracts.detail", contract_id=nid))


# â”€â”€ Files â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@bp.route("/<contract_id>/pdf")
@login_required
def pdf(contract_id):
    if not query_one("SELECT id FROM contracts WHERE id = ?", (contract_id,)):
        return "Not found", 404
    data, name = service.contract_pdf(contract_id)
    audit("view", "contract", contract_id, {"export": "pdf"})
    return Response(data, mimetype="application/pdf", headers={"Content-Disposition": f"inline; filename={name}"})


@bp.route("/<contract_id>/upload", methods=["POST"])
@capability_required("manage_contracts")
def upload(contract_id):
    f = request.files.get("file")
    if not f or not f.filename:
        flash("Choose a PDF file.")
    else:
        try:
            service.store_pdf_upload(contract_id, f, session["user_id"])
            audit("update", "contract", contract_id, {"upload": f.filename})
            flash("PDF stored in the repository.")
        except ValueError as e:
            flash(str(e))
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/file")
@login_required
def file(contract_id):
    c = query_one("SELECT pdf_path, pdf_filename FROM contracts WHERE id = ?", (contract_id,))
    if not c or not c["pdf_path"]:
        return "No file", 404
    root = os.path.realpath(current_app.config["UPLOAD_DIR"])
    path = os.path.realpath(os.path.join(root, c["pdf_path"]))
    if not path.startswith(root + os.sep) or not os.path.exists(path):
        abort(404)
    audit("view", "contract", contract_id, {"download": c["pdf_filename"]})
    return send_file(path, mimetype="application/pdf", download_name=c["pdf_filename"] or "contract.pdf")


# â”€â”€ Signatories & e-signature â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@bp.route("/<contract_id>/signatories", methods=["POST"])
@capability_required("manage_contracts")
def signatory_add(contract_id):
    f = request.form
    contact = query_one("SELECT id, full_name, email FROM contacts WHERE id = ?", (f.get("contact_id"),)) if f.get("contact_id") else None
    name = (contact["full_name"] if contact else f.get("full_name") or "").strip()
    email = (contact["email"] if contact else f.get("email") or "").strip()
    if not name or "@" not in email:
        flash("A name and a valid email are required.")
    else:
        service.add_signatory(contract_id, name, email, f.get("sign_order") or 1, contact["id"] if contact else None)
        audit("create", "signatory", contract_id, {"name": name, "order": f.get("sign_order")})
        flash(f"{name} added as signatory.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/signatories/<sig_id>/delete", methods=["POST"])
@capability_required("manage_contracts")
def signatory_delete(contract_id, sig_id):
    if query_one("SELECT status FROM contracts WHERE id = ?", (contract_id,))["status"] in service.EDITABLE:
        execute("DELETE FROM contract_signatories WHERE id = ? AND contract_id = ?", (sig_id, contract_id))
    else:
        flash("Signatories can only be changed while the contract is a draft or in review.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/<contract_id>/signatories/<sig_id>/resend", methods=["POST"])
@capability_required("manage_contracts")
def signatory_resend(contract_id, sig_id):
    service.regenerate_link(contract_id, sig_id)
    audit("update", "signatory", sig_id, {"action": "link_regenerated"})
    flash("New signing link issued.")
    return redirect(url_for("contracts.detail", contract_id=contract_id))


@bp.route("/sign/<token>", methods=["GET", "POST"])
def sign(token):
    """Public signing page (token-authenticated)."""
    sig = service.signer_by_token(token)
    if not sig:
        return render_template("contracts/sign_done.html", title="Invalid link", ok=False, msg="This signing link is not valid."), 404
    state = service.signer_state(sig)
    if request.method == "POST":
        try:
            res = service.record_signature(token, request.form.get("signature_data", ""), request.form.get("typed_name", ""))
        except ValueError as e:
            return render_template("contracts/sign_done.html", title="Cannot sign", ok=False, msg=str(e)), 400
        audit("update", "signatory", sig["id"], {"status": "signed", "contract": sig["contract_id"]})
        return render_template("contracts/sign_done.html", title="Signed", ok=True, completed=res["completed"],
                               msg="Thank you â€” your signature has been recorded.")
    return render_template("contracts/sign_page.html", title=f"Sign {sig['contract_number']}", sig=sig, state=state,
                           version=service.latest_version(sig["contract_id"]), token=token,
                           others=query_all("SELECT full_name, status, sign_order FROM contract_signatories WHERE contract_id = ? ORDER BY sign_order",
                                            (sig["contract_id"],)))


@bp.route("/sign/<token>/decline", methods=["POST"])
def sign_decline(token):
    try:
        service.decline_signature(token, request.form.get("reason", ""))
    except (ValueError, LookupError) as e:
        return render_template("contracts/sign_done.html", title="Cannot decline", ok=False, msg=str(e)), 400
    return render_template("contracts/sign_done.html", title="Declined", ok=False, msg="You declined this contract. The account manager has been notified.")


# â”€â”€ API â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

@bp.route("/api/renewals")
@login_required
def api_renewals():
    b = service.renewal_dashboard()
    for lst in b.values():
        redact(lst, ["annual_value"])
    return api_ok(b)


@bp.route("/api/search")
@login_required
def api_search():
    rows = service.search(request.args.get("q", ""))
    return api_ok(redact([{k: r[k] for k in ("id", "contract_number", "title", "status", "type", "company_name", "expiry_date", "annual_value")}
                          for r in rows], ["annual_value"]))

