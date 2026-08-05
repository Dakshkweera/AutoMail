"""End-to-end runs against a fake SMTP server. No real email is ever sent.

Proves the guarantees that matter: the daily cap holds, a second run sends
nothing, a locked workbook cannot cause a double-send, and one bad recipient
does not take down the batch.

Run with: python tests/test_integration.py
"""

from __future__ import annotations

import os
import shutil
import smtplib
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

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


class FakeSMTP:
    """Stands in for smtplib.SMTP_SSL. Records what would have gone out."""

    sent: list = []
    refuse: set[str] = set()
    drop_once: set[str] = set()
    logins: list = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def login(self, user, password):
        FakeSMTP.logins.append((user, password))

    def send_message(self, message):
        recipient = str(message["To"])
        if recipient in FakeSMTP.drop_once:
            # Simulate Gmail dropping an idle connection mid-batch.
            FakeSMTP.drop_once.discard(recipient)
            raise smtplib.SMTPServerDisconnected("connection reset")
        if recipient in FakeSMTP.refuse:
            raise smtplib.SMTPRecipientsRefused({recipient: (550, b"No such user")})
        FakeSMTP.sent.append(message)

    def quit(self):
        pass

    @classmethod
    def reset(cls):
        cls.sent, cls.refuse, cls.drop_once, cls.logins = [], set(), set(), []


def setup_env(tmp: Path, sheet: Path) -> None:
    resume = tmp / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 fake")
    os.environ.update(
        SENDER_EMAIL="daksh@example.com",
        SENDER_APP_PASSWORD="abcd efgh ijkl mnop",
        SENDER_NAME="Daksh Kweera",
        RESUME_LINK="https://example.com/cv.pdf",
        RESUME_PATH=str(resume),
        SEND_DELAY_MIN="5",
        SEND_DELAY_MAX="6",
        DAILY_LIMIT="50",
        SHEET_PATH=str(sheet),
        LEDGER_PATH=str(tmp / "state" / "ledger.jsonl"),
        LOG_DIR=str(tmp / "logs"),
    )


def make_sheet(tmp: Path) -> Path:
    """A fresh copy of the sample sheet — 5 sendable rows, 7 broken ones."""
    target = tmp / "sheet.xlsx"
    shutil.copy(PROJECT_ROOT / "sample_startups.xlsx", target)
    return target


def read_state(path: Path) -> dict[int, tuple[str, str]]:
    from openpyxl import load_workbook

    workbook = load_workbook(path)
    worksheet = workbook.active
    headers = {
        str(worksheet.cell(row=1, column=c).value or "").strip().lower(): c
        for c in range(1, worksheet.max_column + 1)
    }
    status_col, error_col = headers.get("send_status"), headers.get("error")
    out = {}
    if status_col:
        for row in range(2, worksheet.max_row + 1):
            status = worksheet.cell(row=row, column=status_col).value
            error = worksheet.cell(row=row, column=error_col).value if error_col else None
            if status:
                out[row] = (str(status), str(error or ""))
    workbook.close()
    return out


def main() -> int:
    import pipeline.mailer as mailer_module
    import pipeline.main as main_module
    from pipeline.ledger import Ledger

    real_smtp = mailer_module.smtplib.SMTP_SSL
    real_sleep = main_module.time.sleep
    mailer_module.smtplib.SMTP_SSL = FakeSMTP
    main_module.time.sleep = lambda _s: None  # keep the suite fast

    print("=" * 62)
    print("AutoMail integration checks (fake SMTP — nothing is sent)")
    print("=" * 62)

    try:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            sheet = make_sheet(tmp)
            setup_env(tmp, sheet)
            ledger_path = Path(os.environ["LEDGER_PATH"])

            print("\ndaily cap and first run")
            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--yes", "--limit", "2"])
            check("run succeeded", code == 0, f"exit {code}")
            check("cap honoured — exactly 2 sent", len(FakeSMTP.sent) == 2, str(len(FakeSMTP.sent)))
            check("authenticated once", len(FakeSMTP.logins) == 1)
            check("app password spaces stripped", FakeSMTP.logins[0][1] == "abcdefghijklmnop")

            recipients = [str(m["To"]) for m in FakeSMTP.sent]
            check("one recipient per message", all("," not in r for r in recipients))
            check("no CC or BCC anywhere",
                  all(m["Cc"] is None and m["Bcc"] is None for m in FakeSMTP.sent))
            check("recipients are the first two valid rows",
                  recipients == ["saurabh@peakflo.example", "vidur@cekura.example"], str(recipients))
            check("founder emails carry no attachment",
                  all(not m.is_multipart() for m in FakeSMTP.sent))

            state = read_state(sheet)
            check("both rows marked sent",
                  state.get(2, ("",))[0] == "sent" and state.get(3, ("",))[0] == "sent", str(state))
            check("broken rows marked skipped with a reason",
                  state.get(8, ("", ""))[0] == "skipped" and "malformed" in state.get(8, ("", ""))[1],
                  str(state.get(8)))
            check("ledger recorded 2 sends", len(Ledger(ledger_path).sent_emails()) == 2)

            print("\nsecond run — the double-send guard")
            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--yes", "--limit", "2"])
            check("run succeeded", code == 0, f"exit {code}")
            check("no repeat sends to row 2 or 3",
                  "saurabh@peakflo.example" not in [str(m["To"]) for m in FakeSMTP.sent])
            check("continued with the next 2 rows", len(FakeSMTP.sent) == 2, str(len(FakeSMTP.sent)))
            check("hr email carries the resume",
                  any(m.is_multipart() for m in FakeSMTP.sent))
            attachments = [a for m in FakeSMTP.sent if m.is_multipart() for a in m.iter_attachments()]
            check("attachment is the resume pdf",
                  attachments and attachments[0].get_filename() == "resume.pdf",
                  str([a.get_filename() for a in attachments]))

            print("\nthird run — drains the queue, then no-ops")
            FakeSMTP.reset()
            main_module.run(["--sheet", str(sheet), "--yes"])
            check("last valid row sent", len(FakeSMTP.sent) == 1, str(len(FakeSMTP.sent)))
            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--yes"])
            check("nothing left to send", len(FakeSMTP.sent) == 0)
            check("clean exit on an empty queue", code == 0, f"exit {code}")

            total = len(Ledger(ledger_path).sent_emails())
            check("5 unique recipients over 4 runs, no duplicates", total == 5, str(total))

        # -- locked workbook -------------------------------------------------
        print("\nlocked workbook mid-run (the double-send trap)")
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            sheet = make_sheet(tmp)
            setup_env(tmp, sheet)
            ledger_path = Path(os.environ["LEDGER_PATH"])

            from pipeline.sheet import Sheet, SheetError

            real_write = Sheet.write_state
            calls = {"n": 0}

            def flaky_write(self, row_idx, status, sent_at="", error=""):
                calls["n"] += 1
                if calls["n"] > 8:  # let the skips through, then "lock" the file
                    raise SheetError("simulated: workbook locked by Excel")
                return real_write(self, row_idx, status, sent_at, error)

            Sheet.write_state = flaky_write
            try:
                FakeSMTP.reset()
                code = main_module.run(["--sheet", str(sheet), "--yes", "--limit", "2"])
                check("run survived the locked workbook", code == 0, f"exit {code}")
                check("emails still went out", len(FakeSMTP.sent) == 2, str(len(FakeSMTP.sent)))
                check("ledger captured them despite the failed sheet write",
                      len(Ledger(ledger_path).sent_emails()) == 2)
            finally:
                Sheet.write_state = real_write

            # The sheet never recorded those sends. Only the ledger can prevent
            # a repeat — this is the exact scenario the design exists for.
            FakeSMTP.reset()
            main_module.run(["--sheet", str(sheet), "--yes", "--limit", "2"])
            repeats = {str(m["To"]) for m in FakeSMTP.sent} & {
                "saurabh@peakflo.example", "vidur@cekura.example"
            }
            check("ledger prevented the double-send", not repeats, str(repeats))

        # -- same address, two different rows, two separate runs ------------
        # Regression test for a real bug: --only filtering meant a second
        # row sharing an already-emailed address was reached in a LATER run
        # (not the same run, where a same-run duplicate check already
        # existed). The ledger's cross-run email match was wrongly treated
        # as "this row was sent, just resync the sheet" and got marked
        # send_status=sent despite no email ever going out for that row.
        print("\nsame address across two rows in two separate runs (regression)")
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            sheet = tmp / "shared_address.xlsx"
            setup_env(tmp, sheet)

            from openpyxl import Workbook

            workbook = Workbook()
            worksheet = workbook.active
            worksheet.append(["Company", "Role", "Founder / Contact", "Email", "Template", "Hook"])
            worksheet.append(["Alpha Co", "", "Priya Shah", "priya@shared.example", "founder", "hook one"])
            worksheet.append(["Beta Co", "Intern", "Priya Shah", "priya@shared.example", "hr", ""])
            workbook.save(sheet)

            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--yes", "--only", "founder"])
            check("run 1 (founder only) succeeded", code == 0, f"exit {code}")
            check("row 2 actually sent", len(FakeSMTP.sent) == 1, str(len(FakeSMTP.sent)))

            state_after_run1 = read_state(sheet)
            check("row 3 (hr) untouched by run 1 — only filter, no send, no mark",
                  3 not in state_after_run1, str(state_after_run1))

            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--yes", "--only", "hr"])
            check("run 2 (hr only) succeeded", code == 0, f"exit {code}")
            check("row 3 was NOT actually sent — same address already contacted",
                  len(FakeSMTP.sent) == 0, str(len(FakeSMTP.sent)))

            state_after_run2 = read_state(sheet)
            row3_status, row3_reason = state_after_run2.get(3, ("", ""))
            check("row 3 marked skipped, not falsely sent",
                  row3_status == "skipped", f"got status={row3_status!r}")
            check("row 3 has an honest reason recorded",
                  "already contacted" in row3_reason.lower(), repr(row3_reason))

        # -- per-row failures and reconnect ----------------------------------
        print("\nrejected recipient and dropped connection")
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            sheet = make_sheet(tmp)
            setup_env(tmp, sheet)

            FakeSMTP.reset()
            FakeSMTP.refuse = {"saurabh@peakflo.example"}
            FakeSMTP.drop_once = {"vidur@cekura.example"}
            code = main_module.run(["--sheet", str(sheet), "--yes", "--limit", "3"])

            check("batch continued past the rejection", code == 0, f"exit {code}")
            sent_to = [str(m["To"]) for m in FakeSMTP.sent]
            check("refused recipient not delivered", "saurabh@peakflo.example" not in sent_to)
            check("dropped connection retried and succeeded",
                  "vidur@cekura.example" in sent_to, str(sent_to))
            check("reconnected (two logins)", len(FakeSMTP.logins) == 2, str(len(FakeSMTP.logins)))

            state = read_state(sheet)
            check("refused row marked failed",
                  state.get(2, ("", ""))[0] == "failed", str(state.get(2)))
            check("failure reason recorded",
                  "refused" in state.get(2, ("", ""))[1].lower(), str(state.get(2)))

        # -- dry run leaves the sheet alone ----------------------------------
        print("\ndry run is side-effect free")
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            sheet = make_sheet(tmp)
            setup_env(tmp, sheet)
            before = sheet.read_bytes()

            FakeSMTP.reset()
            code = main_module.run(["--sheet", str(sheet), "--dry-run"])
            check("dry run exits cleanly", code == 0, f"exit {code}")
            check("nothing sent", len(FakeSMTP.sent) == 0)
            check("never authenticated", len(FakeSMTP.logins) == 0)
            check("workbook byte-for-byte unchanged", sheet.read_bytes() == before)
            check("no ledger written", not Path(os.environ["LEDGER_PATH"]).exists())

    finally:
        mailer_module.smtplib.SMTP_SSL = real_smtp
        main_module.time.sleep = real_sleep

    print("\n" + "=" * 62)
    if FAILED:
        print(f"{PASSED} passed, {len(FAILED)} FAILED")
        for name in FAILED:
            print(f"  - {name}")
        return 1
    print(f"all {PASSED} integration checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
