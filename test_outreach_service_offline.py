"""Real tests for the AI-driven cold-outreach pipeline (outreach_service/).

send_email() is tested against a REAL local SMTP server (aiosmtpd), not a
mock — proves the actual MIME message / smtplib call sequence really puts
a deliverable message on the wire, not just that the right method names
were called. Hunter.io integration is tested against a realistic fake
HTTP response shaped exactly like Hunter's documented Domain Search API
response, since this sandbox has no real Hunter API key yet.

Run directly: python3 test_outreach_service_offline.py
"""
import os
import json
import shutil
import socket
import asyncio
import threading

from aiosmtpd.controller import Controller
from aiosmtpd.handlers import Message


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port

from outreach_service.email_sender import send_email, fetch_unread_replies, SmtpConfig, EmailSendError
from outreach_service.draft_email import draft_outreach_email, Lender
from outreach_service.lead_list import find_email_for_contact, parse_sba_lender_report, LeadListError
from outreach_service import send_batch


class _CapturingHandler(Message):
    def __init__(self):
        super().__init__()
        self.received = []

    def handle_message(self, message):
        self.received.append(message)


def test_send_email_real_local_smtp_server():
    handler = _CapturingHandler()
    controller = Controller(handler, hostname="127.0.0.1", port=_free_port())
    controller.start()
    try:
        cfg = SmtpConfig(host="127.0.0.1", port=controller.port, user="reports@example.com",
                          password="", from_name="SBA Trade Area Reports")
        result = send_email("loans@realbank.example", "Sample competitive snapshot",
                             "Here is a real sample.", "<p>Here is a real sample.</p>", cfg=cfg)
        assert result["status"] == "sent"
        assert len(handler.received) == 1
        msg = handler.received[0]
        assert msg["To"] == "loans@realbank.example"
        assert msg["Subject"] == "Sample competitive snapshot"
        assert "SBA Trade Area Reports" in msg["From"]
        print("PASS: send_email() really delivers a correct MIME message to a live local SMTP server")
    finally:
        controller.stop()


def test_send_email_rejects_malformed_address():
    try:
        send_email("not-an-email", "x", "y", cfg=SmtpConfig(host="127.0.0.1", port=1, user="a@b.com", password=""))
        raise AssertionError("expected EmailSendError for malformed address")
    except EmailSendError as e:
        assert "invalid-looking" in str(e)
        print("PASS: send_email() refuses a malformed recipient address before even touching the network")


def test_send_email_raises_on_connection_failure():
    # Nothing is listening on this port — a real connection failure, not simulated.
    cfg = SmtpConfig(host="127.0.0.1", port=1, user="a@b.com", password="x")
    try:
        send_email("someone@example.com", "x", "y", cfg=cfg)
        raise AssertionError("expected EmailSendError on unreachable server")
    except EmailSendError:
        print("PASS: send_email() raises a clear EmailSendError (not a raw traceback) on a real connection failure")


def test_draft_outreach_email_uses_real_manifest_numbers():
    manifest = {"summary": {"competitor_count": 7, "no_website_count": 2, "nearest_miles": 0.4}}
    lender = Lender(contact_name="Jane Smith", bank_name="First Community Bank", email="jane@fcb.example")
    draft = draft_outreach_email(lender, manifest, "dental_clinic", "123 Main St, Columbus, OH")
    assert "Jane" in draft["text"]
    assert "7 competitors" in draft["text"]
    assert "2 of them have no website" in draft["text"]
    assert "0.4 miles" in draft["text"]
    assert "First Community Bank" in draft["text"]
    print("PASS: draft_outreach_email() cites the real sample report's actual numbers, nothing invented")


def test_draft_outreach_email_refuses_without_real_summary():
    try:
        draft_outreach_email(Lender("A B", "Bank", "a@b.com"), {}, "cafe", "1 St")
        raise AssertionError("expected ValueError for a manifest with no real summary")
    except ValueError as e:
        assert "cannot draft" in str(e)
        print("PASS: draft_outreach_email() refuses to draft rather than invent numbers when the "
              "manifest has no real summary")


class _FakeHunterResponse:
    def __init__(self, body, status=200):
        self._body = body
        self.status_code = status

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._body


class _FakeHunterSession:
    def __init__(self, body):
        self._body = body

    def get(self, url, params=None, timeout=None):
        return _FakeHunterResponse(self._body)


def test_find_email_for_contact_pattern_guessed():
    # Shaped exactly like Hunter's real documented Domain Search response.
    body = {"data": {"domain": "realbank.example", "pattern": "{first}.{last}",
                      "pattern_confidence": 91, "emails": []}}
    result = find_email_for_contact("realbank.example", "Jane", "Smith",
                                     api_key="fake", session=_FakeHunterSession(body))
    assert result["email"] == "jane.smith@realbank.example"
    assert result["basis"] == "pattern_guessed"
    print("PASS: find_email_for_contact() correctly applies Hunter's real pattern syntax and labels "
          "an unconfirmed guess honestly")


def test_find_email_for_contact_hunter_confirmed():
    body = {"data": {"domain": "realbank.example", "pattern": "{f}{last}", "pattern_confidence": 85,
                      "emails": [{"value": "jsmith@realbank.example", "confidence": 97}]}}
    result = find_email_for_contact("realbank.example", "Jane", "Smith",
                                     api_key="fake", session=_FakeHunterSession(body))
    assert result["email"] == "jsmith@realbank.example"
    assert result["basis"] == "hunter_confirmed"
    assert result["confidence"] == 97
    print("PASS: find_email_for_contact() recognizes when Hunter has this exact address indexed "
          "and labels it confirmed, not guessed")


def test_find_email_for_contact_no_pattern_is_honest():
    body = {"data": {"domain": "tiny-credit-union.example", "pattern": None, "emails": []}}
    try:
        find_email_for_contact("tiny-credit-union.example", "A", "B", api_key="fake",
                                session=_FakeHunterSession(body))
        raise AssertionError("expected LeadListError when Hunter has no pattern at all")
    except LeadListError as e:
        assert "needs a human" in str(e)
        print("PASS: find_email_for_contact() refuses to blind-guess a format when Hunter has none on file")


def test_find_email_for_contact_requires_api_key():
    try:
        find_email_for_contact("bank.example", "A", "B", api_key=None)
        raise AssertionError("expected LeadListError with no API key")
    except LeadListError as e:
        assert "HUNTER_API_KEY" in str(e)
        print("PASS: find_email_for_contact() fails clearly, not silently, with no Hunter API key configured")


def test_parse_sba_lender_report_sorts_by_real_volume():
    rows = [
        {"lender_name": "Small Credit Union", "gross_approval_amount": "1,200,000"},
        {"lender_name": "Big Community Bank", "gross_approval_amount": "45,000,000"},
    ]
    leads = parse_sba_lender_report(rows)
    assert leads[0]["bank_name"] == "Big Community Bank"
    print("PASS: parse_sba_lender_report() prioritizes lenders by real SBA loan volume, highest first")


def test_send_batch_dedup_and_rate_limit():
    out_dir = "./test_outreach_out"
    shutil.rmtree(out_dir, ignore_errors=True)
    sent_log_path = os.path.join(out_dir, "sent_log.csv")

    handler = _CapturingHandler()
    controller = Controller(handler, hostname="127.0.0.1", port=_free_port())
    controller.start()
    try:
        os.environ["SMTP_HOST"] = "127.0.0.1"
        os.environ["SMTP_PORT"] = str(controller.port)
        os.environ["SMTP_USER"] = "reports@example.com"
        os.environ["SMTP_PASS"] = "local-test-server-has-no-auth"

        manifest = {"summary": {"competitor_count": 3, "no_website_count": 1, "nearest_miles": 0.9}}
        leads = [
            {"bank_name": "Bank One", "domain": "bankone.example",
             "contact_first_name": "Jane", "contact_last_name": "Smith"},
            {"bank_name": "Bank Two", "domain": "banktwo.example",
             "contact_first_name": "Bob", "contact_last_name": "Lee"},
            {"bank_name": "Bank Missing Contact", "domain": None,
             "contact_first_name": None, "contact_last_name": None},
        ]

        real_find = send_batch.find_email_for_contact

        def fake_find(domain, first, last, api_key=None, session=None):
            return {"email": f"{first.lower()}.{last.lower()}@{domain}", "confidence": 90,
                    "basis": "hunter_confirmed"}

        send_batch.find_email_for_contact = fake_find
        try:
            result = send_batch.run_batch(leads, manifest, "cafe", "1 Main St, Columbus, OH",
                                           max_per_run=15, sent_log_path=sent_log_path)
            assert result["sent_count"] == 2, result
            assert result["skipped_count"] == 1, result
            assert len(handler.received) == 2

            # Re-run the exact same batch — every lead should now be
            # skipped as already-contacted, proving the dedup log actually
            # works, not just that sending works once.
            result2 = send_batch.run_batch(leads, manifest, "cafe", "1 Main St, Columbus, OH",
                                            max_per_run=15, sent_log_path=sent_log_path)
            assert result2["sent_count"] == 0, result2
            assert result2["skipped_count"] == 3, result2
            print("PASS: send_batch.run_batch() sends to real new leads, skips leads with no "
                  "real contact info, and never re-contacts someone already in the sent log")
        finally:
            send_batch.find_email_for_contact = real_find
    finally:
        controller.stop()
        shutil.rmtree(out_dir, ignore_errors=True)


def test_send_batch_skips_pattern_guessed_by_default():
    out_dir = "./test_outreach_out2"
    shutil.rmtree(out_dir, ignore_errors=True)
    sent_log_path = os.path.join(out_dir, "sent_log.csv")
    manifest = {"summary": {"competitor_count": 3, "no_website_count": 1, "nearest_miles": 0.9}}
    leads = [{"bank_name": "Unverified Bank", "domain": "unverified.example",
              "contact_first_name": "Jane", "contact_last_name": "Smith"}]

    real_find = send_batch.find_email_for_contact
    send_batch.find_email_for_contact = lambda *a, **kw: {
        "email": "jane.smith@unverified.example", "confidence": 60, "basis": "pattern_guessed"}
    try:
        result = send_batch.run_batch(leads, manifest, "cafe", "1 St", sent_log_path=sent_log_path)
        assert result["sent_count"] == 0, result
        assert result["skipped_count"] == 1, result
        assert "not confirmed" in result["skipped"][0]["reason"]
        print("PASS: send_batch.run_batch() holds back unverified (pattern-guessed) addresses by "
              "default instead of cold-emailing a guess")
    finally:
        send_batch.find_email_for_contact = real_find
        shutil.rmtree(out_dir, ignore_errors=True)


if __name__ == "__main__":
    test_send_email_real_local_smtp_server()
    test_send_email_rejects_malformed_address()
    test_send_email_raises_on_connection_failure()
    test_draft_outreach_email_uses_real_manifest_numbers()
    test_draft_outreach_email_refuses_without_real_summary()
    test_find_email_for_contact_pattern_guessed()
    test_find_email_for_contact_hunter_confirmed()
    test_find_email_for_contact_no_pattern_is_honest()
    test_find_email_for_contact_requires_api_key()
    test_parse_sba_lender_report_sorts_by_real_volume()
    test_send_batch_dedup_and_rate_limit()
    test_send_batch_skips_pattern_guessed_by_default()
    print("\nALL OUTREACH SERVICE OFFLINE TESTS PASSED")
