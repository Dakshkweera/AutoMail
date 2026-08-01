"""Regenerate sample_startups.xlsx.

The sample deliberately includes broken rows — a malformed address, a research
placeholder where a name should be, a duplicate, an unknown template, and rows
missing a required merge field. A dry run over this sheet should skip exactly
those and send the rest.

Usage: python tools/make_sample_sheet.py
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

OUTPUT = Path(__file__).resolve().parent.parent / "sample_startups.xlsx"

HEADERS = ["Company", "Role", "Founder / Contact", "Email", "Template", "Hook", "Notes"]

ROWS = [
    # -- these five should send ------------------------------------------
    ["Peakflo", "ML Engineer Intern", "Saurabh Chauhan (CEO & Co-founder)",
     "saurabh@peakflo.example", "founder",
     "Saw Peakflo came through YC W22 building agentic workflows for finance teams.",
     "good fit"],
    ["Cekura", "Member of Technical Staff", "Vidur Mahajan (CEO & Founder)",
     "vidur@cekura.example", "founder",
     "Congrats on the F24 batch — voice AI observability is a hard problem.",
     ""],
    ["ToolJet", "Software Developer Intern", "Ananya Iyer (Talent Lead)",
     "careers@tooljet.example", "hr", "", "low-code platform"],
    ["Rackspace", "Intern I - Software Engineer", "Dr. Meera Nair",
     "university.hiring@rackspace.example", "hr", "", "6-month paid"],
    ["TalentBridge Partners", "", "Anita Rao",
     "anita@talentbridge.example", "agency", "", "staffing agency"],

    # -- these six should each be skipped, for a different reason ---------
    ["Unconfirmed Startup", "Backend Intern", "Not confirmed - check YC listing",
     "hiring@unconfirmed.example", "hr", "", "skip: name is a research placeholder"],
    ["Typo Corp", "Intern", "Rahul Verma",
     "rahul@@typo..example", "founder", "They just shipped v2.", "skip: malformed email"],
    ["No Address Ltd", "Intern", "Dev Kumar",
     "", "hr", "", "skip: no email address"],
    ["Peakflo (again)", "ML Intern", "Saurabh Chauhan",
     "saurabh@peakflo.example", "founder", "Duplicate entry.", "skip: duplicate of row 2"],
    ["Mystery Co", "Intern", "Yash Gupta",
     "yash@mystery.example", "investor", "", "skip: unknown template"],
    ["No Hook Inc", "Intern", "Ravi Shah",
     "ravi@nohook.example", "founder", "", "skip: founder template requires a hook"],
    ["No Role Inc", "", "Sara Ali",
     "sara@norole.example", "hr", "", "skip: hr template requires a role"],
]

WIDTHS = [22, 28, 36, 34, 12, 62, 42]


def main() -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Outreach"

    worksheet.append(HEADERS)
    for cell in worksheet[1]:
        cell.font = Font(bold=True)

    for row in ROWS:
        worksheet.append(row)

    for index, width in enumerate(WIDTHS, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width
    worksheet.freeze_panes = "A2"

    workbook.save(OUTPUT)
    print(f"wrote {OUTPUT}  ({len(ROWS)} rows)")


if __name__ == "__main__":
    main()
