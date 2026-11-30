"""Deterministic outreach-email drafting — no AI call here by design.

Why deterministic and not the trained worker-AI, even though this IS the
"Reach Out" stage of the AI-run pipeline: a cold first-touch email's whole
value is citing REAL numbers from a REAL sample report (competitor count,
no-website count, nearest competitor distance) for a business type and
address near that specific lender's own branch — there is no judgment call
to make yet, only a real-data merge into a template. The project's standing
rule ("never fabricate, use a trained worker only for genuine judgment
calls") puts this with the other grounded, deterministic enrichment tiers,
not with the subjective-classification tier. The trained worker-AI's real
job starts at the NEXT stage: reading and responding to a lender's actual
reply (negotiation) — that genuinely needs judgment and isn't built yet
(see service notes / project memory for status).

Every claim in the template is sourced directly from a real manifest.json
produced by service_sba_trade_area_snapshot.fulfil() for a real address —
never a placeholder number.
"""
from dataclasses import dataclass
from typing import Optional


@dataclass
class Lender:
    contact_name: str
    bank_name: str
    email: str
    district: Optional[str] = None


def draft_outreach_email(lender: Lender, manifest: dict, sample_category: str,
                          sample_address: str) -> dict:
    """Builds a real, grounded first-touch email from one real sample
    report's manifest. Returns {"subject", "text", "html"}. Raises
    ValueError if the manifest is missing the summary data this email
    depends on — refusing to draft is correct here, not inventing a number
    to fill the gap."""
    summary = manifest.get("summary")
    if not summary or "competitor_count" not in summary:
        raise ValueError(
            "manifest has no real summary.competitor_count — cannot draft an "
            "outreach email without a real number to cite. Run the sample "
            "report first."
        )

    competitor_count = summary["competitor_count"]
    no_website_count = summary.get("no_website_count")
    nearest_miles = summary.get("nearest_miles")

    first_name = (lender.contact_name or "").split()[0] if lender.contact_name else ""
    greeting = f"Hi {first_name}," if first_name else "Hi,"

    no_website_line = ""
    if no_website_count is not None:
        no_website_line = f" {no_website_count} of them have no website at all."

    nearest_line = ""
    if nearest_miles is not None:
        nearest_line = f" The nearest is {nearest_miles} miles out."

    subject = f"Sample competitive snapshot near {sample_address.split(',')[0]}"

    text = f"""{greeting}

I put together a real competitive-supply snapshot for a {sample_category.replace('_', ' ')} \
location near {sample_address} — the kind of quick pre-screen that can sit ahead of a full \
SBA 7(a)/504 feasibility study.

For that address: {competitor_count} competitors in the trade area.{no_website_line}{nearest_line}

It's attached as a real PDF/CSV, not a mockup — happy to run the same thing for any specific \
deal {bank_phrase(lender.bank_name)} is screening right now, at $200-500 per snapshot, turned \
around same-day instead of the 9-16 days a full study usually takes.

Worth a quick look?

— SBA Trade Area Reports
"""

    html = text.replace("\n\n", "</p><p>").replace("\n", "<br>")
    html = f"<p>{html}</p>"

    return {"subject": subject, "text": text, "html": html}


def bank_phrase(bank_name: Optional[str]) -> str:
    return f"your team at {bank_name}" if bank_name else "your team"
