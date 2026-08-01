# AutoMail — Cold Outreach Pipeline

Sends individually personalized emails from an Excel sheet, one recipient per
message, paced with jittered delays and a hard daily cap. Never CC/BCC, never
double-sends, never overwrites your own columns.

Three templates ship out of the box — **founder**, **hr**, **agency** —
selected per row so one sheet and one run can cover all three audiences.

## 1. Install

```bash
pip install -r requirements.txt
```

Python 3.10+ (developed on 3.13). No database, no server — the Excel sheet and
a small local ledger file are the entire datastore.

## 2. Set up a dedicated Gmail account

**Do not use your primary Gmail account.** Cold outreach at any real volume
should never risk the account you actually depend on.

1. Create (or pick) a Gmail account for sending.
2. Turn on 2-Step Verification: [myaccount.google.com/security](https://myaccount.google.com/security)
3. Generate an App Password: [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)
   → App: "Mail", device: "Other" → name it "AutoMail" → copy the 16-character
   password. This is **not** your login password and won't work as one.

## 3. Configure

```bash
copy .env.example .env
```

Edit `.env`:

```
SENDER_EMAIL=your.outreach@gmail.com
SENDER_APP_PASSWORD=xxxx xxxx xxxx xxxx      # from step 2
SENDER_NAME=Your Name

DAILY_LIMIT=50            # capped at 100 in code — no unlimited mode
SEND_DELAY_MIN=45         # seconds
SEND_DELAY_MAX=90

RESUME_PATH=assets/resume.pdf     # attached for hr/agency templates
RESUME_LINK=https://...           # linked for the founder template
```

Put your resume PDF at the path you set for `RESUME_PATH`.

## 4. Build your sheet

Start from `sample_startups.xlsx` (12 rows, deliberately including 7 broken
ones so you can see how skips look) or add these columns to your own:

| Column | Required | Notes |
|---|---|---|
| `Email` | yes | recipient address |
| `Template` | yes | `founder`, `hr`, or `agency` |
| `Name` | recommended | overrides the auto-derived first name |
| `Hook` | founder only | one specific personalization line — required by that template |
| `Role` | hr only | required by that template |
| `Company` | yes | used by every template |

You do **not** need to add `send_status` / `sent_at` / `error` — the pipeline
creates them on first run and only ever touches those three. Any other
columns you have (research notes, a `Status` tracking column, LinkedIn links)
are left completely alone.

**No column has real email addresses yet in the research sheets this project
started from** — they hold names and LinkedIn URLs. Fill in `Email` yourself
before a live run; unfilled rows are skipped, not guessed at.

## 5. Dry run — do this before anything else

```bash
python -m pipeline.main --dry-run --sheet path\to\your.xlsx
```

Prints every email exactly as it would be sent — subject, resolved name,
whether the resume is attached or linked — and touches nothing: no send, no
sheet write, no ledger entry. Check this output carefully. Fix any row marked
`SKIP` if it should have gone out (usually a missing `Hook`/`Role`, or a name
column the pipeline didn't recognize as a name).

## 6. First live test — send to yourself

Add a row for each template with your own email address, then:

```bash
python -m pipeline.main --sheet path\to\your.xlsx --only founder --limit 1
python -m pipeline.main --sheet path\to\your.xlsx --only hr --limit 1
python -m pipeline.main --sheet path\to\your.xlsx --only agency --limit 1
```

Check: it lands in your inbox (not spam), the link is clickable, the PDF
attachment opens for hr/agency.

## 7. Go live

```bash
python -m pipeline.main --sheet path\to\your.xlsx
```

You'll see a confirmation summary (recipient count, template mix, sender,
attachment count) before anything sends. Type `yes` to proceed.

### Ramp schedule

Start low on a new sending account and increase over about two weeks:

| Day | Daily limit |
|---|---|
| 1–2 | 10–15 |
| 3–5 | 20 |
| 6–9 | 30 |
| 10–14 | 40–50 |

Set `DAILY_LIMIT` in `.env` (or pass `--limit N`) each day. The value is
hard-capped at 100 in code regardless of what you set — there is no unlimited
mode by design.

## CLI reference

| Flag | Effect |
|---|---|
| `--dry-run` | render and print, no send, no sheet write |
| `--limit N` | override `DAILY_LIMIT` for this run |
| `--sheet PATH` | workbook to use |
| `--sheet-name NAME` | worksheet tab (default: first tab) |
| `--only TEMPLATE` | restrict to one template (`founder`/`hr`/`agency`) |
| `--check-mx` | verify each recipient domain has mail servers before sending (needs `dnspython`, already in requirements) |
| `--yes` | skip the confirmation prompt (used by the scheduler) |

## How it stays safe to re-run

- **Ledger before sheet.** Every send is appended to `state/ledger.jsonl`
  (fsynced) *before* the workbook is updated. If the workbook is open in Excel
  or the process is killed mid-run, the ledger still knows who was emailed, and
  the next run will not repeat it — even though the sheet itself never got
  updated for that row.
- **Write-lock check up front.** If `your.xlsx` is open in Excel, the run
  refuses to start rather than sending first and failing to save second.
- **Never a bulk rewrite.** State is written cell-by-cell with `openpyxl`, so
  your other worksheet tabs, formulas, and any existing `Status` column are
  never touched.
- **Duplicates in the sheet** are caught and only the first occurrence sends.
- **One bad recipient** doesn't stop the batch — it's marked `failed` with a
  reason, and the run continues.
- **Gmail's daily quota** or an auth failure stops the whole run cleanly
  rather than marking hundreds of rows failed one by one.

## Verifying it yourself

```bash
python tests\test_pipeline.py       # unit checks: templater, ledger, config, message building
python tests\test_integration.py    # full runs against a fake SMTP server — cap, resume, crash recovery
```

Both suites touch no network and send no real mail.

## Scheduling a daily run (Windows Task Scheduler)

```
Program:   python
Arguments: -m pipeline.run --sheet C:\path\to\your.xlsx
Start in:  C:\Users\BIT\Desktop\AutoMail
```

`pipeline/run.py` runs one batch unattended (confirmation prompt suppressed)
and reuses every safety mechanism above. Increase `DAILY_LIMIT` in `.env`
manually as you ramp — it does not auto-increase.

## Editing templates

`templates/<name>/subject.txt` and `body.txt` are plain text — no code
changes needed to edit copy. `{placeholders}` are picked up automatically as
required fields: add a new one and the pipeline will require that sheet column
and skip rows missing it, no code change. `meta.json` sets
`"attach_resume": true|false` per template.

## Out of scope (matches the original spec)

Open/click tracking, automated reply detection and follow-ups (needs IMAP —
not built), any UI (CLI only), multi-account rotation / domain warmup tooling.
Also not built: bounce processing and an unsubscribe mechanism — worth adding
if volume or audience grows beyond a personal project.
