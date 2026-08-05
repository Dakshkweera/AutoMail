"""Self-contained checks. Run with: python tests/test_pipeline.py

Plain asserts, no pytest dependency, so this works on a bare install.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import ConfigError, load_config  # noqa: E402
from pipeline.ledger import Ledger, LedgerRecord, now_iso  # noqa: E402
from pipeline.templater import (  # noqa: E402
    RowError,
    TemplateError,
    build_values,
    derive_name,
    load_templates,
    validate_email,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent

PASSED = 0
FAILED: list[str] = []


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASSED
    if condition:
        PASSED += 1
        print(f"  ok    {label}")
    else:
        FAILED.append(label)
        print(f"  FAIL  {label}  {detail}")


def raises(exc_type, fn, *args, **kwargs) -> bool:
    try:
        fn(*args, **kwargs)
    except exc_type:
        return True
    except Exception:  # noqa: BLE001
        return False
    return False


def test_name_derivation() -> None:
    print("\nname derivation (real values from the outreach sheet)")
    cases = [
        ("Saurabh Chauhan (CEO & Co-founder)", "Saurabh"),
        ("Mukund Jha (CEO) & Madhav Jha (CTO)", "Mukund"),
        ("Vidur Mahajan (CEO & Founder)", "Vidur"),
        ("Prasanna Sankar (Founder & CEO, ex-Rippling CTO)", "Prasanna"),
        ("Nishant Singh (Founder & CEO)", "Nishant"),
        ("Dr. Vishal Sikka (Co-founder & CEO)", "Vishal"),
        ("Sean O'Brien", "Sean"),
        ("Jean-Luc Picard (CTO)", "Jean-Luc"),
        # Research placeholders must yield nothing, never a fake first name.
        ("Not confirmed — check YC/Wellfound listing", ""),
        ("Not confirmed - check listing", ""),
        ("Not confirmed — check YC company page", ""),
        ("Apply via careers portal", ""),
        ("-", ""),
        ("N/A", ""),
        ("", ""),
    ]
    for raw, want in cases:
        got = derive_name({"founder / contact": raw})
        check(f"{raw[:44]!r} -> {want!r}", got == want, f"got {got!r}")

    check(
        "explicit Name column wins over Founder / Contact",
        derive_name({"name": "Priya", "founder / contact": "Someone Else (CTO)"}) == "Priya",
    )
    check(
        "falls through junk column to a good one",
        derive_name({"founder / contact": "Not confirmed", "contact": "Anita Rao"}) == "Anita",
    )


def test_email_validation() -> None:
    print("\nemail validation")
    for good in ["a@b.com", "first.last+tag@sub.domain.co.uk", "x_y-z@example.io"]:
        check(f"accepts {good}", not raises(RowError, validate_email, good))
    for bad in ["bad@@x.com", "no-at-sign", "has space@x.com", "x@y", "@nolocal.com", ""]:
        check(f"rejects {bad!r}", raises(RowError, validate_email, bad))


def test_templates() -> None:
    print("\ntemplate loading and rendering")
    templates = load_templates(PROJECT_ROOT / "templates")
    check("all three templates load", set(templates) == {"founder", "hr", "agency"}, str(set(templates)))
    check("founder links resume", templates["founder"].attach_resume is False)
    check("hr attaches resume", templates["hr"].attach_resume is True)
    check("agency attaches resume", templates["agency"].attach_resume is True)

    founder = templates["founder"]
    check(
        "required fields derived from placeholders",
        founder.required_fields == {"name", "hook", "company", "resume_link", "sender_name"},
        str(sorted(founder.required_fields)),
    )
    check("hr requires role", "role" in templates["hr"].required_fields)
    check("agency does not require hook", "hook" not in templates["agency"].required_fields)

    values = build_values(
        {"company": "Peakflo", "hook": "Saw the YC W22 batch writeup."},
        name="Saurabh",
        resume_link="https://example.com/cv.pdf",
        sender_name="Daksh Kweera",
    )
    founder.validate(values)
    subject, body = founder.render(values)
    check("subject renders", "Peakflo" in subject, subject)
    check("body renders name", body.startswith("Hi Saurabh,"), body[:40])
    check("body renders link", "https://example.com/cv.pdf" in body)
    check("no unrendered placeholders", "{" not in body and "}" not in body)

    print("\n  missing-field failures")
    incomplete = build_values({"company": "Peakflo"}, name="Saurabh", sender_name="D")
    check("blank hook rejected", raises(RowError, founder.validate, incomplete))
    no_name = build_values(
        {"company": "X", "hook": "h"}, name="", resume_link="l", sender_name="D"
    )
    check("blank name rejected", raises(RowError, founder.validate, no_name))

    with tempfile.TemporaryDirectory() as tmp:
        broken = Path(tmp) / "broken"
        broken.mkdir()
        (broken / "subject.txt").write_text("hi", encoding="utf-8")
        check("template missing body.txt aborts", raises(TemplateError, load_templates, Path(tmp)))
        check("empty templates dir aborts", raises(TemplateError, load_templates, Path(tmp) / "nope"))


def test_ledger() -> None:
    print("\nledger durability")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "state" / "ledger.jsonl"
        ledger = Ledger(path)
        check("no records before any send", ledger.sent_emails() == set())

        for i, email in enumerate(["a@x.com", "B@X.com", "c@x.com"], start=2):
            ledger.append(
                LedgerRecord(
                    email=email, template="hr", status="sent",
                    sent_at=now_iso(), row=i, subject="s",
                )
            )
        ledger.append(
            LedgerRecord(
                email="d@x.com", template="hr", status="failed",
                sent_at=now_iso(), row=5, error="boom",
            )
        )

        check("three sends recorded", len(ledger.sent_emails()) == 3, str(ledger.sent_emails()))
        check("addresses lowercased", "b@x.com" in ledger.sent_emails())
        check("failed send excluded", "d@x.com" not in ledger.sent_emails())
        check("rows tracked", ledger.sent_rows() == {2, 3, 4}, str(ledger.sent_rows()))

        # Simulate power loss mid-append: a torn final line.
        with open(path, "a", encoding="utf-8") as handle:
            handle.write('{"email": "torn@x.com", "stat')
        check("torn line ignored, earlier records survive", ledger.sent_emails() == {
            "a@x.com", "b@x.com", "c@x.com"
        })
        check("reload after torn line does not raise", len(ledger.records()) == 4)


def test_config_guards() -> None:
    print("\nconfig guards")
    import os

    guard_keys = ("DAILY_LIMIT", "SEND_DELAY_MIN", "SEND_DELAY_MAX", "SENDER_EMAIL", "SENDER_APP_PASSWORD")
    saved = {k: os.environ.get(k) for k in guard_keys}
    try:
        os.environ["DAILY_LIMIT"] = "500"
        check("daily limit ceiling enforced", raises(ConfigError, load_config, require_secrets=False))
        os.environ["DAILY_LIMIT"] = "0"
        check("zero daily limit rejected", raises(ConfigError, load_config, require_secrets=False))
        os.environ["DAILY_LIMIT"] = "50"

        os.environ["SEND_DELAY_MIN"] = "1"
        check("delay floor enforced", raises(ConfigError, load_config, require_secrets=False))
        os.environ["SEND_DELAY_MIN"] = "90"
        os.environ["SEND_DELAY_MAX"] = "45"
        check("inverted delay range rejected", raises(ConfigError, load_config, require_secrets=False))

        os.environ["SEND_DELAY_MIN"] = "45"
        os.environ["SEND_DELAY_MAX"] = "90"
        cfg = load_config(require_secrets=False)
        check("valid config loads", cfg.daily_limit == 50 and cfg.send_delay_max == 90)

        # A real .env may legitimately hold real secrets by now — blank them
        # here so this checks the guard itself, not whatever .env contains.
        os.environ["SENDER_EMAIL"] = ""
        os.environ["SENDER_APP_PASSWORD"] = ""
        check("live run demands secrets", raises(ConfigError, load_config, require_secrets=True))
    finally:
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def _fake_config(tmp: Path, resume: Path | None = None):
    from pipeline.config import Config

    return Config(
        smtp_host="smtp.example.com", smtp_port=465,
        sender_email="me@example.com", sender_app_password="x" * 16,
        sender_name="Daksh Kweera", reply_to="replies@example.com",
        daily_limit=50, send_delay_min=45, send_delay_max=90,
        sheet_path=tmp / "s.xlsx", sheet_name=None,
        resume_path=resume, resume_link="https://example.com/cv",
        templates_dir=PROJECT_ROOT / "templates",
        ledger_path=tmp / "ledger.jsonl", log_dir=tmp / "logs",
    )


def test_message_construction() -> None:
    """Build real messages without touching the network."""
    print("\nmessage construction")
    from pipeline.mailer import Mailer, MailerError

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        resume = tmp_path / "resume.pdf"
        resume.write_bytes(b"%PDF-1.4 fake pdf for testing")

        mailer = Mailer(_fake_config(tmp_path, resume))

        plain = mailer.build_message("them@x.com", "Hello", "Body text here.", attach=False)
        check("From carries display name", plain["From"] == "Daksh Kweera <me@example.com>", plain["From"])
        check("exactly one recipient", plain["To"] == "them@x.com")
        check("no CC header", plain["Cc"] is None)
        check("no BCC header", plain["Bcc"] is None)
        check("Reply-To set", plain["Reply-To"] == "replies@example.com")
        check("Message-ID present", bool(plain["Message-ID"]))
        check("Date present", bool(plain["Date"]))
        check("plain text, not multipart", not plain.is_multipart())
        check("body preserved", "Body text here." in plain.get_content())

        attached = mailer.build_message("them@x.com", "Hello", "Body.", attach=True)
        check("attachment makes it multipart", attached.is_multipart())
        parts = list(attached.iter_attachments())
        check("exactly one attachment", len(parts) == 1, str(len(parts)))
        check("attachment is a pdf", parts[0].get_content_type() == "application/pdf",
              parts[0].get_content_type())
        check("attachment keeps filename", parts[0].get_filename() == "resume.pdf")
        check("attachment bytes intact", parts[0].get_payload(decode=True) == resume.read_bytes())

        # Unicode in the body must survive encoding.
        unicode_msg = mailer.build_message("them@x.com", "Hi — from Daksh", "Résumé — naïve.", attach=False)
        check("unicode subject survives", "—" in str(unicode_msg["Subject"]))
        check("unicode body survives", "Résumé" in unicode_msg.get_content())

        missing = Mailer(_fake_config(tmp_path, tmp_path / "gone.pdf"))
        check("missing resume file raises", raises(MailerError, missing.load_attachment))
        unset = Mailer(_fake_config(tmp_path, None))
        check("unset RESUME_PATH raises", raises(MailerError, unset.load_attachment))


def main() -> int:
    print("=" * 62)
    print("AutoMail checks")
    print("=" * 62)
    test_name_derivation()
    test_email_validation()
    test_templates()
    test_ledger()
    test_message_construction()
    test_config_guards()

    print("\n" + "=" * 62)
    if FAILED:
        print(f"{PASSED} passed, {len(FAILED)} FAILED")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    print(f"all {PASSED} checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
