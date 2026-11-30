"""Entry point for one outreach run (.github/workflows/outreach.yml).

Rate-limited deliberately: a brand-new sending domain has zero reputation,
and bursting hundreds of cold emails on day one is the single fastest way
to get flagged as spam — which would poison deliverability for every
future email from this domain, not just this batch. Starts conservative
(OUTREACH_MAX_PER_RUN default 15) and is meant to be run on a daily
schedule, not all at once.

Dedup is a plain CSV checked into the repo (data/outreach/sent_log.csv) —
committed back by the workflow after each run — not a new DB table,
because outreach volume here is a handful of contacts, not the 18.8M-row
discovery data, and this avoids asking for yet another live-schema change
on top of the one already pending.
"""
import os
import csv
import sys
import json
import argparse
from datetime import datetime, timezone

from outreach_service.lead_list import find_email_for_contact, LeadListError
from outreach_service.draft_email import draft_outreach_email, Lender
from outreach_service.email_sender import send_email, EmailSendError

SENT_LOG_PATH = os.path.join("data", "outreach", "sent_log.csv")
SENT_LOG_FIELDS = ["bank_name", "email", "sent_at", "status", "subject"]


def load_sent_log(path: str = SENT_LOG_PATH) -> set:
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        return {row["email"].lower() for row in csv.DictReader(f) if row.get("status") == "sent"}


def append_sent_log(entry: dict, path: str = SENT_LOG_PATH) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    is_new = not os.path.exists(path)
    with open(path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=SENT_LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow(entry)


def run_batch(leads: list, manifest: dict, sample_category: str, sample_address: str,
              max_per_run: int = 15, sent_log_path: str = SENT_LOG_PATH,
              skip_pattern_guessed: bool = True) -> dict:
    """Processes real leads in priority order, skipping anyone already in
    the sent log, up to max_per_run real sends. Returns a summary dict.
    Never raises on a single bad lead — logs that lead's failure and moves
    to the next one, but the run itself reports every real failure, it
    doesn't hide them."""
    already_sent = load_sent_log(sent_log_path)
    sent, skipped, failed = [], [], []

    for lead in leads:
        if len(sent) >= max_per_run:
            break

        bank_name = lead.get("bank_name", "")
        domain = lead.get("domain")
        contact_first = lead.get("contact_first_name")
        contact_last = lead.get("contact_last_name")

        if not domain or not contact_first or not contact_last:
            skipped.append({"bank_name": bank_name, "reason": "missing domain/contact name — needs human lookup"})
            continue

        try:
            email_info = find_email_for_contact(domain, contact_first, contact_last)
        except LeadListError as e:
            skipped.append({"bank_name": bank_name, "reason": str(e)})
            continue

        if email_info["basis"] == "pattern_guessed" and skip_pattern_guessed:
            skipped.append({"bank_name": bank_name, "reason": "email is pattern-guessed, not confirmed — "
                                                               "review before sending"})
            continue

        to_addr = email_info["email"]
        if to_addr.lower() in already_sent:
            skipped.append({"bank_name": bank_name, "reason": "already contacted"})
            continue

        lender = Lender(contact_name=f"{contact_first} {contact_last}", bank_name=bank_name, email=to_addr)
        try:
            draft = draft_outreach_email(lender, manifest, sample_category, sample_address)
            send_email(to_addr, draft["subject"], draft["text"], draft["html"])
            entry = {"bank_name": bank_name, "email": to_addr,
                      "sent_at": datetime.now(timezone.utc).isoformat(),
                      "status": "sent", "subject": draft["subject"]}
            append_sent_log(entry, sent_log_path)
            sent.append(entry)
        except (ValueError, EmailSendError) as e:
            failed.append({"bank_name": bank_name, "email": to_addr, "reason": str(e)})

    return {"sent": sent, "skipped": skipped, "failed": failed,
            "sent_count": len(sent), "skipped_count": len(skipped), "failed_count": len(failed)}


def main():
    parser = argparse.ArgumentParser(description="Run one batch of SBA lender cold outreach.")
    parser.add_argument("--leads-file", required=True, help="JSON file: list of lead dicts "
                                                              "(bank_name, domain, contact_first_name, "
                                                              "contact_last_name, district, loan_volume)")
    parser.add_argument("--manifest-file", required=True, help="manifest.json from a real sample "
                                                                 "SBA trade-area report to cite in the email")
    parser.add_argument("--sample-category", required=True)
    parser.add_argument("--sample-address", required=True)
    parser.add_argument("--max-per-run", type=int, default=int(os.environ.get("OUTREACH_MAX_PER_RUN", "15")))
    args = parser.parse_args()

    with open(args.leads_file, encoding="utf-8") as f:
        leads = json.load(f)
    with open(args.manifest_file, encoding="utf-8") as f:
        manifest = json.load(f)

    result = run_batch(leads, manifest, args.sample_category, args.sample_address, args.max_per_run)
    print(json.dumps(result, indent=2))
    if result["failed_count"] > 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
