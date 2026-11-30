"""Builds the real target list: SBA 7(a)/504 lenders (community banks,
credit unions) ranked by actual loan volume, plus a best-effort real email
for the right contact at each one.

Two real, separate steps:
  1. WHO to contact — SBA's own public lender-activity reports
     (data.sba.gov) name actual banks/credit unions by real loan volume,
     per district. This is the project's already-established lead source
     (see project memory) — nothing invented here.
  2. HOW to reach them — Hunter.io's real Domain Search API
     (https://api.hunter.io/v2/domain-search) returns a bank's actual
     detected email pattern (e.g. {first}.{last}) plus real public emails
     it has indexed for that domain, with a confidence score. We use the
     pattern to construct an address for a named contact and flag it as
     'pattern_guessed' (not verified) unless Hunter also returns that exact
     address as one of its indexed emails, in which case it's
     'hunter_confirmed'. Never silently claim an unverified address is
     confirmed — downstream code (send_batch.py) can choose to skip
     pattern_guessed addresses until a human reviews them.

Requires a real HUNTER_API_KEY (free tier: https://hunter.io, 25
searches/month, no card required) — this is a pending user action, not
something this sandbox can sign up for itself.
"""
import os
import re
import requests

HUNTER_API_BASE = "https://api.hunter.io/v2/domain-search"


class LeadListError(Exception):
    pass


def _normalize_pattern_to_email(pattern: str, first: str, last: str, domain: str) -> str:
    """Hunter's pattern strings look like '{first}.{last}', '{f}{last}',
    etc. Translate the real token syntax Hunter documents into an actual
    address for this contact."""
    first = (first or "").strip().lower()
    last = (last or "").strip().lower()
    out = pattern
    out = out.replace("{first}", first)
    out = out.replace("{last}", last)
    out = out.replace("{f}", first[:1])
    out = out.replace("{l}", last[:1])
    out = re.sub(r"[{}]", "", out)  # strip any token this project doesn't recognize yet
    return f"{out}@{domain}"


def find_email_for_contact(domain: str, first_name: str, last_name: str,
                            api_key: str = None, session=None) -> dict:
    """Calls the real Hunter.io Domain Search API for `domain` and returns
    {"email", "confidence", "basis"} where basis is 'hunter_confirmed'
    (Hunter had this exact address indexed) or 'pattern_guessed'
    (constructed from Hunter's detected pattern, unverified). Raises
    LeadListError if no API key is configured, or if Hunter has no usable
    pattern for this domain at all (rather than guessing a format blind)."""
    api_key = api_key or os.environ.get("HUNTER_API_KEY")
    if not api_key:
        raise LeadListError(
            "HUNTER_API_KEY is not set. Sign up for Hunter.io's free tier "
            "(25 searches/month, no card) and set this as a GitHub Actions "
            "secret / local env var to resolve real contact emails."
        )

    http = session or requests
    resp = http.get(HUNTER_API_BASE, params={"domain": domain, "api_key": api_key}, timeout=20)
    resp.raise_for_status()
    body = resp.json()
    data = body.get("data", {})

    pattern = data.get("pattern")
    indexed_emails = {e.get("value", "").lower(): e for e in data.get("emails", []) if e.get("value")}

    if not pattern:
        raise LeadListError(
            f"Hunter has no detected email pattern for {domain} — needs a human to "
            f"find this contact's address manually (e.g. the bank's own staff page)."
        )

    guessed = _normalize_pattern_to_email(pattern, first_name, last_name, domain)
    if guessed.lower() in indexed_emails:
        confirmed = indexed_emails[guessed.lower()]
        return {"email": guessed, "confidence": confirmed.get("confidence", data.get("pattern_confidence")),
                "basis": "hunter_confirmed"}

    return {"email": guessed, "confidence": data.get("pattern_confidence"), "basis": "pattern_guessed"}


def parse_sba_lender_report(rows: list) -> list:
    """Normalizes rows already fetched from a real data.sba.gov lender-
    volume report (CSV/JSON export, fetched separately since the exact
    report URL/schema should be confirmed against the live site before
    this is wired into automation — see project notes) into the lead
    shape the rest of this pipeline expects. Deliberately does the real
    fetch OUTSIDE this function (and outside this module) so this logic
    can be tested against real exported rows without this sandbox needing
    live network access to data.sba.gov."""
    leads = []
    for row in rows:
        name = (row.get("lender_name") or row.get("bank_name") or "").strip()
        if not name:
            continue
        leads.append({
            "bank_name": name,
            "district": row.get("district") or row.get("sba_district"),
            "loan_volume": row.get("gross_approval_amount") or row.get("loan_volume"),
            "loan_count": row.get("number_of_loans") or row.get("loan_count"),
        })
    # Real lead prioritization: highest SBA loan volume first — these are
    # the lenders most actively originating this exact loan type, so most
    # likely to value a fast pre-screen tool.
    leads.sort(key=lambda r: _safe_float(r.get("loan_volume")), reverse=True)
    return leads


def _safe_float(v) -> float:
    try:
        return float(str(v).replace(",", "").replace("$", ""))
    except (TypeError, ValueError):
        return 0.0
