"""Build test_send.xlsx — one row per template, all addressed to a single
real inbox, for the send-to-yourself verification step in the README.

Usage: python tools/make_test_sheet.py
"""

from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

OUTPUT = Path(__file__).resolve().parent.parent / "test_send.xlsx"

TEST_INBOX = "kweera2005@gmail.com"
LOCAL, DOMAIN = TEST_INBOX.split("@")

# Gmail "+" aliases: all three still land in TEST_INBOX, but the pipeline's
# duplicate-address protection (by design) treats each as a distinct
# recipient, so all three templates can be tested in one inbox.
FOUNDER_EMAIL = f"{LOCAL}+founder@{DOMAIN}"
HR_EMAIL = f"{LOCAL}+hr@{DOMAIN}"
AGENCY_EMAIL = f"{LOCAL}+agency@{DOMAIN}"

HEADERS = ["Company", "Role", "Founder / Contact", "Email", "Template", "Hook", "Notes"]

ROWS = [
    ["TestCo Founder", "", "Daksh Kweera", FOUNDER_EMAIL, "founder",
     "Testing the founder template end to end before any real send.",
     "verification: founder template, resume linked"],
    ["TestCo HR", "Software Engineer Intern", "Daksh Kweera", HR_EMAIL, "hr", "",
     "verification: hr template, resume attached"],
    ["TestCo Agency", "", "Daksh Kweera", AGENCY_EMAIL, "agency", "",
     "verification: agency template, resume attached"],
]

WIDTHS = [20, 26, 20, 24, 12, 60, 42]


def main() -> None:
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.title = "Test"

    worksheet.append(HEADERS)
    for cell in worksheet[1]:
        cell.font = Font(bold=True)
    for row in ROWS:
        worksheet.append(row)

    for index, width in enumerate(WIDTHS, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width
    worksheet.freeze_panes = "A2"

    workbook.save(OUTPUT)
    print(f"wrote {OUTPUT}  ({len(ROWS)} rows, all landing in {TEST_INBOX})")


if __name__ == "__main__":
    main()
