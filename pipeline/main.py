"""Orchestration and CLI.

One run: read the sheet, work out who is still pending, validate each row,
send the first DAILY_LIMIT valid ones with a jittered pause between each, and
record state after every single send.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from .config import Config, ConfigError, load_config
from .ledger import Ledger, LedgerRecord, now_iso
from .logger import RunLogger
from .mailer import AuthError, Mailer, MailerError, QuotaError, SendError
from .sheet import Sheet, SheetError, assert_writable, normalise
from .templater import (
    RowError,
    Template,
    TemplateError,
    build_values,
    derive_name,
    load_templates,
    validate_email,
)

TEMPLATE_COLUMN = "template"
EMAIL_COLUMN = "email"

# Merge fields supplied by .env rather than by the sheet. If one of these is
# missing it is a configuration problem affecting every row, so the run aborts
# rather than marking hundreds of rows "skipped" for something the sheet cannot fix.
CONFIG_FIELDS = frozenset({"sender_name", "resume_link"})


@dataclass
class Job:
    """A validated row, ready to send."""

    row_idx: int
    email: str
    template: Template
    subject: str
    body: str


def _resolve_template(
    row_values: dict[str, str], templates: dict[str, Template]
) -> Template:
    """Pick the template named by the row's Template column."""
    raw = str(row_values.get(TEMPLATE_COLUMN, "")).strip().lower()
    if not raw:
        raise RowError(
            f"no template set (add a '{TEMPLATE_COLUMN}' column with one of: "
            f"{', '.join(sorted(templates))})"
        )
    if raw not in templates:
        raise RowError(f"unknown template {raw!r} (available: {', '.join(sorted(templates))})")
    return templates[raw]


def build_worklist(
    sheet: Sheet,
    templates: dict[str, Template],
    config: Config,
    log: RunLogger,
    *,
    ledger: Ledger,
    only: str | None,
    check_mx: bool,
    dry_run: bool,
) -> tuple[list[Job], list[tuple[int, str, str]], set[str]]:
    """Validate every pending row.

    Returns (jobs ready to send, skips as (row, email, reason), missing config
    fields). Skipped rows do not consume the daily cap — the cap counts sends,
    not attempts.
    """
    jobs: list[Job] = []
    skips: list[tuple[int, str, str]] = []
    config_gaps: set[str] = set()

    already_sent_emails = ledger.sent_emails()
    already_sent_rows = ledger.sent_rows()
    seen_emails: dict[str, int] = {}

    for row in sheet.rows():
        email = row.get(EMAIL_COLUMN).strip()
        key = email.lower()

        # This exact row's send is in the ledger but the sheet never got the
        # update (locked workbook, crash). This is the only case that should
        # be reconciled as "sent" — it really was sent, we just need to
        # re-sync the sheet to match.
        if row.row_idx in already_sent_rows:
            if row.is_pending:
                log.info(f"      row {row.row_idx:>3}  {email:<34} already in ledger, reconciling")
                sheet.write_state(row.row_idx, "sent", now_iso(), "")
            continue

        if not row.is_pending:
            continue

        try:
            template = _resolve_template(row.values, templates)
        except RowError as exc:
            skips.append((row.row_idx, email, str(exc)))
            continue

        if only and template.name != only:
            continue

        try:
            validate_email(email, check_mx=check_mx)
        except RowError as exc:
            skips.append((row.row_idx, email, str(exc)))
            continue

        # A different row previously sent to this same address. This row
        # itself was never sent, so it is skipped, not marked sent — marking
        # it "sent" would be false: no email went out for THIS row.
        if key and key in already_sent_emails:
            skips.append((row.row_idx, email, "already contacted this address (different row)"))
            continue

        if key in seen_emails:
            skips.append((row.row_idx, email, f"duplicate of row {seen_emails[key]}"))
            continue

        values = build_values(
            row.values,
            name=derive_name(row.values),
            resume_link=config.resume_link,
            sender_name=config.sender_name,
        )

        missing = [f for f in sorted(template.required_fields) if not str(values.get(f, "")).strip()]
        missing_row = [f for f in missing if f not in CONFIG_FIELDS]
        missing_config = [f for f in missing if f in CONFIG_FIELDS]

        if missing_row:
            skips.append((
                row.row_idx, email,
                f"missing required field(s) for template '{template.name}': "
                f"{', '.join(missing_row)}",
            ))
            continue

        if missing_config:
            config_gaps.update(missing_config)
            if not dry_run:
                # Leave the row untouched — it is fine, the .env is not.
                continue
            for field_name in missing_config:
                values[field_name] = f"<{field_name.upper()} not set in .env>"

        try:
            subject, body = template.render(values)
        except RowError as exc:
            skips.append((row.row_idx, email, str(exc)))
            continue

        seen_emails[key] = row.row_idx
        jobs.append(Job(row.row_idx, email, template, subject, body))

    return jobs, skips, config_gaps


def preflight_attachments(jobs: list[Job], mailer: Mailer) -> None:
    """Fail before the first send if an attachment cannot be read."""
    if any(job.template.attach_resume for job in jobs):
        mailer.load_attachment()


def confirm(jobs: list[Job], config: Config) -> bool:
    """Ask before sending real email to real people."""
    counts: dict[str, int] = {}
    for job in jobs:
        counts[job.template.name] = counts.get(job.template.name, 0) + 1
    mix = ", ".join(f"{name} x{count}" for name, count in sorted(counts.items()))
    attaching = sum(1 for job in jobs if job.template.attach_resume)
    est = len(jobs) * (config.send_delay_min + config.send_delay_max) / 2 / 60

    print()
    print("=" * 64)
    print(f"  About to send {len(jobs)} real email(s)")
    print(f"  From        : {config.from_header}")
    print(f"  Templates   : {mix}")
    print(f"  Attachments : {attaching} with resume"
          + (f" ({Path(config.resume_path).name})" if config.resume_path and attaching else ""))
    print(f"  Pacing      : {config.send_delay_min:g}-{config.send_delay_max:g}s apart"
          f"  (~{est:.0f} min total)")
    print("=" * 64)
    try:
        return input("Type 'yes' to send: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        print()
        return False


def run(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    try:
        config = load_config(require_secrets=not args.dry_run)
    except ConfigError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr)
        return 2

    sheet_path = Path(args.sheet).resolve() if args.sheet else config.sheet_path
    sheet_name = args.sheet_name or config.sheet_name
    limit = args.limit if args.limit is not None else config.daily_limit

    log = RunLogger(config.log_dir, dry_run=args.dry_run)
    ledger = Ledger(config.ledger_path)

    try:
        log.rule("AutoMail" + (" (DRY RUN — nothing will be sent)" if args.dry_run else ""))
        log.info(f"sheet    : {sheet_path.name}" + (f"  [{sheet_name}]" if sheet_name else ""))
        log.info(f"limit    : {limit}")
        if args.only:
            log.info(f"filter   : template = {args.only}")

        try:
            templates = load_templates(config.templates_dir)
        except TemplateError as exc:
            log.error(f"Template error: {exc}")
            return 2

        if args.only and args.only not in templates:
            log.error(f"Unknown --only template {args.only!r}. Available: {', '.join(sorted(templates))}")
            return 2

        log.info(f"templates: {', '.join(sorted(templates))}")

        try:
            # A dry run must not touch the workbook at all, so the writability
            # probe and the state-column creation are both live-run only.
            if not args.dry_run:
                assert_writable(sheet_path)
            sheet = Sheet(sheet_path, sheet_name)
            if not args.dry_run:
                created = sheet.ensure_state_columns()
                if created:
                    log.info(f"added state columns: {', '.join(created)}")
        except SheetError as exc:
            log.error(f"Sheet error: {exc}")
            return 2

        missing_columns = [c for c in (EMAIL_COLUMN, TEMPLATE_COLUMN) if not sheet.has_column(c)]
        if missing_columns:
            log.error(
                f"Sheet '{sheet.sheet_name}' is missing required column(s): "
                f"{', '.join(missing_columns)}"
            )
            log.error(f"Found: {', '.join(sorted(sheet.headers)) or '(none)'}")
            return 2

        log.info("")
        jobs, skips, config_gaps = build_worklist(
            sheet, templates, config, log,
            ledger=ledger, only=args.only, check_mx=args.check_mx,
            dry_run=args.dry_run,
        )

        if config_gaps:
            settings = ", ".join(sorted(f.upper() for f in config_gaps))
            if args.dry_run:
                log.warn(f"NOTE: {settings} not set in .env — shown as a placeholder below.")
                log.info("")
            else:
                log.error(f"Cannot send: {settings} not set in .env.")
                log.error("Templates in this batch need those values. No rows were changed.")
                log.summary()
                return 2

        for row_idx, email, reason in skips:
            log.skipped(row_idx, email, reason)
            if not args.dry_run:
                sheet.write_state(row_idx, "skipped", "", reason)

        if not jobs:
            log.info("")
            log.info("Nothing to send.")
            log.summary()
            return 0

        if len(jobs) > limit:
            log.stats.pending_left = len(jobs) - limit
            jobs = jobs[:limit]

        if args.dry_run:
            return dry_run(jobs, log)

        return live_run(jobs, sheet, ledger, config, log, assume_yes=args.yes)

    except KeyboardInterrupt:
        log.info("")
        log.warn("Interrupted. Sent rows are recorded — re-run to resume.")
        log.summary()
        return 130
    finally:
        log.close()


def dry_run(jobs: list[Job], log: RunLogger) -> int:
    for job in jobs:
        log.info("")
        log.rule(f"row {job.row_idx}")
        log.info(f"To      : {job.email}")
        log.info(f"Template: {job.template.name}"
                 + ("  (resume attached)" if job.template.attach_resume else "  (resume linked)"))
        log.info(f"Subject : {job.subject}")
        log.info("")
        for line in job.body.splitlines():
            log.info(f"  {line}")
    log.summary()
    log.info("")
    log.info("Dry run only — no email was sent. Remove --dry-run to send.")
    return 0


def live_run(
    jobs: list[Job],
    sheet: Sheet,
    ledger: Ledger,
    config: Config,
    log: RunLogger,
    *,
    assume_yes: bool,
) -> int:
    mailer = Mailer(config)
    try:
        preflight_attachments(jobs, mailer)
    except MailerError as exc:
        log.error(f"Attachment error: {exc}")
        return 2

    if not assume_yes and not confirm(jobs, config):
        log.info("Cancelled — nothing sent.")
        return 1

    log.info("")
    try:
        mailer.connect()
    except (AuthError, MailerError) as exc:
        log.error(str(exc))
        return 2

    exit_code = 0
    try:
        for index, job in enumerate(jobs):
            try:
                message_id = mailer.send(
                    job.email, job.subject, job.body, attach=job.template.attach_resume
                )
            except (AuthError, QuotaError) as exc:
                # Every remaining send would fail the same way. Stop cleanly.
                log.error(str(exc))
                log.warn(f"Stopping with {len(jobs) - index} row(s) unsent — they wait for tomorrow.")
                log.stats.pending_left += len(jobs) - index
                exit_code = 2
                break
            except SendError as exc:
                log.failed(job.row_idx, job.email, str(exc))
                ledger.append(LedgerRecord(
                    email=job.email, template=job.template.name, status="failed",
                    sent_at=now_iso(), row=job.row_idx, subject=job.subject, error=str(exc),
                ))
                _safe_write_state(sheet, job.row_idx, "failed", "", str(exc), log)
                continue

            timestamp = now_iso()
            # Ledger first: if the workbook write fails, this record is what
            # stops the next run from sending to this person again.
            ledger.append(LedgerRecord(
                email=job.email, template=job.template.name, status="sent",
                sent_at=timestamp, row=job.row_idx, subject=job.subject,
                message_id=message_id,
            ))
            _safe_write_state(sheet, job.row_idx, "sent", timestamp, "", log)
            log.sent(job.row_idx, job.email, job.template.name, job.subject)

            if index < len(jobs) - 1:
                delay = random.uniform(config.send_delay_min, config.send_delay_max)
                log.info(f"      waiting {delay:.0f}s")
                time.sleep(delay)

    except KeyboardInterrupt:
        log.info("")
        log.warn("Interrupted. Everything sent so far is recorded — re-run to resume.")
        exit_code = 130
    finally:
        mailer.close()

    log.summary()
    return exit_code


def _safe_write_state(
    sheet: Sheet, row_idx: int, status: str, sent_at: str, error: str, log: RunLogger
) -> None:
    """Write sheet state, tolerating a workbook that got locked mid-run.

    The ledger already holds the record, so a failure here costs visibility,
    not correctness — the next run reconciles it.
    """
    try:
        sheet.write_state(row_idx, status, sent_at, error)
    except SheetError as exc:
        log.warn(f"      could not update sheet row {row_idx}: {exc}")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python -m pipeline.main",
        description="Send paced, personalised outreach emails from an Excel sheet.",
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="render and print every email without sending or touching the sheet")
    parser.add_argument("--limit", type=int, default=None,
                        help="override DAILY_LIMIT for this run")
    parser.add_argument("--sheet", default=None, help="path to the workbook")
    parser.add_argument("--sheet-name", default=None, help="worksheet tab to read")
    parser.add_argument("--only", default=None,
                        help="send only rows using this template (founder, hr, agency)")
    parser.add_argument("--check-mx", action="store_true",
                        help="verify each recipient domain accepts mail (slower; needs dnspython)")
    parser.add_argument("--yes", action="store_true",
                        help="skip the confirmation prompt (for scheduled runs)")
    args = parser.parse_args(argv)
    if args.only:
        args.only = args.only.strip().lower()
    return args


if __name__ == "__main__":
    raise SystemExit(run())
