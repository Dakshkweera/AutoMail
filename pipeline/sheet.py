"""Excel read/write.

Deliberately uses openpyxl at cell level rather than a pandas round-trip.
`pandas.to_excel` rewrites the workbook from a DataFrame, which would silently
destroy the other worksheet tabs, column widths, and any formulas — the real
outreach workbook has three tabs and hand-maintained research columns.

The pipeline owns exactly three columns (`send_status`, `sent_at`, `error`) and
never reads or writes anything else, so an existing user-managed `Status`
column is left completely alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

# Columns the pipeline manages. Named to avoid colliding with a user's own
# "Status" column, which is research tracking and none of our business.
STATUS_COL = "send_status"
SENT_AT_COL = "sent_at"
ERROR_COL = "error"
STATE_COLUMNS = (STATUS_COL, SENT_AT_COL, ERROR_COL)

# A row is a candidate for sending only if send_status is one of these.
PENDING_STATES = {"", "pending", "retry"}


class SheetError(RuntimeError):
    """The workbook cannot be used. Aborts the run."""


def normalise(key: object) -> str:
    """Fold a header cell to a lookup key: lowercased, whitespace collapsed."""
    return re.sub(r"\s+", " ", str(key or "").strip().lower())


@dataclass
class SheetRow:
    """One worksheet row, addressed by its real 1-based row number."""

    row_idx: int
    values: dict[str, str] = field(default_factory=dict)

    def get(self, key: str, default: str = "") -> str:
        return self.values.get(normalise(key), default)

    @property
    def send_status(self) -> str:
        return self.get(STATUS_COL).lower()

    @property
    def is_pending(self) -> bool:
        return self.send_status in PENDING_STATES


def assert_writable(path: Path) -> None:
    """Fail before sending anything if the workbook cannot be saved later.

    Without this the run discovers the file is locked only after emails have
    gone out, which is the worst possible moment.
    """
    path = Path(path)
    if not path.exists():
        raise SheetError(f"Sheet not found: {path}")

    # Excel drops an "owner file" beside any workbook it has open.
    lock_file = path.parent / f"~${path.name}"
    if lock_file.exists():
        raise SheetError(
            f"{path.name} looks like it is open in Excel (found {lock_file.name}).\n"
            "Close the workbook and run again — otherwise state could not be saved."
        )

    try:
        with open(path, "r+b"):
            pass
    except PermissionError as exc:
        raise SheetError(
            f"Cannot write to {path.name} — it is locked by another program "
            "(usually Excel).\nClose it and run again."
        ) from exc


class Sheet:
    """A loaded workbook plus the header map for one worksheet."""

    def __init__(self, path: Path, sheet_name: str | None = None):
        self.path = Path(path)
        self._workbook = load_workbook(self.path)

        if sheet_name:
            if sheet_name not in self._workbook.sheetnames:
                raise SheetError(
                    f"No worksheet named {sheet_name!r} in {self.path.name}. "
                    f"Available: {', '.join(self._workbook.sheetnames)}"
                )
            self._ws: Worksheet = self._workbook[sheet_name]
        else:
            self._ws = self._workbook.worksheets[0]

        self.sheet_name = self._ws.title
        self._headers = self._read_headers()

    def _read_headers(self) -> dict[str, int]:
        """Map normalised header name -> 1-based column index."""
        headers: dict[str, int] = {}
        for col in range(1, self._ws.max_column + 1):
            key = normalise(self._ws.cell(row=1, column=col).value)
            if key and key not in headers:
                headers[key] = col
        return headers

    @property
    def headers(self) -> dict[str, int]:
        return dict(self._headers)

    def has_column(self, name: str) -> bool:
        return normalise(name) in self._headers

    def ensure_state_columns(self) -> list[str]:
        """Append any missing pipeline columns. Returns the ones created."""
        created = []
        # Append after the last header that actually has text, so we don't
        # leave gaps if max_column is inflated by stray formatting.
        next_col = max(self._headers.values(), default=0) + 1

        for name in STATE_COLUMNS:
            if normalise(name) in self._headers:
                continue
            self._ws.cell(row=1, column=next_col, value=name)
            self._headers[normalise(name)] = next_col
            created.append(name)
            next_col += 1

        if created:
            self.save()
        return created

    def rows(self) -> list[SheetRow]:
        """Every data row with at least one non-empty cell."""
        out: list[SheetRow] = []
        for row_idx in range(2, self._ws.max_row + 1):
            values: dict[str, str] = {}
            has_content = False
            for key, col in self._headers.items():
                raw = self._ws.cell(row=row_idx, column=col).value
                text = "" if raw is None else str(raw).strip()
                values[key] = text
                if text:
                    has_content = True
            if has_content:
                out.append(SheetRow(row_idx=row_idx, values=values))
        return out

    def write_state(
        self,
        row_idx: int,
        status: str,
        sent_at: str = "",
        error: str = "",
    ) -> None:
        """Set the three pipeline cells for one row and save immediately.

        Saving per row rather than once at the end is what makes an interrupted
        run resumable instead of a source of duplicate sends.
        """
        for name, value in (
            (STATUS_COL, status),
            (SENT_AT_COL, sent_at),
            (ERROR_COL, error),
        ):
            col = self._headers.get(normalise(name))
            if col:
                self._ws.cell(row=row_idx, column=col, value=value or None)
        self.save()

    def save(self) -> None:
        try:
            self._workbook.save(self.path)
        except PermissionError as exc:
            raise SheetError(
                f"Lost write access to {self.path.name} (opened in Excel mid-run?). "
                "Sends are still recorded in the ledger and will be reconciled on "
                "the next run."
            ) from exc

    def close(self) -> None:
        self._workbook.close()

    def __enter__(self) -> "Sheet":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
