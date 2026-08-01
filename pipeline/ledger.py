"""Append-only send ledger.

The Excel sheet is the user-facing record, but it cannot be the sole source of
truth. On Windows the workbook may be locked by an open Excel window, and every
save rewrites the entire file. Either can fail *after* an email has already
left.

So the ledger is appended and fsynced immediately after each successful send,
before the workbook write. Append-only means a torn write can only ever damage
the last line, never earlier records. If the process dies or the workbook is
locked, the ledger still knows who was contacted and the next run reconciles it
back into the sheet.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass(frozen=True)
class LedgerRecord:
    email: str
    template: str
    status: str
    sent_at: str
    row: int
    subject: str = ""
    message_id: str = ""
    error: str = ""

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False)


class Ledger:
    """A JSONL file of every send attempt, one object per line."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, record: LedgerRecord) -> None:
        """Write one record durably. Returns only once it is on disk."""
        with open(self.path, "a", encoding="utf-8") as handle:
            handle.write(record.to_json() + "\n")
            handle.flush()
            # fsync is the whole point: without it the record can sit in the OS
            # buffer and be lost in exactly the crash we are guarding against.
            os.fsync(handle.fileno())

    def records(self) -> list[LedgerRecord]:
        """Every readable record. Malformed lines are skipped, not fatal."""
        if not self.path.exists():
            return []

        out: list[LedgerRecord] = []
        with open(self.path, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    # A partial final line from an interrupted write. The send
                    # it describes is unconfirmed; the sheet is the fallback.
                    continue
                out.append(
                    LedgerRecord(
                        email=data.get("email", ""),
                        template=data.get("template", ""),
                        status=data.get("status", ""),
                        sent_at=data.get("sent_at", ""),
                        row=int(data.get("row", 0) or 0),
                        subject=data.get("subject", ""),
                        message_id=data.get("message_id", ""),
                        error=data.get("error", ""),
                    )
                )
        return out

    def sent_emails(self) -> set[str]:
        """Lowercased addresses already successfully sent to."""
        return {r.email.strip().lower() for r in self.records() if r.status == "sent" and r.email}

    def sent_rows(self) -> set[int]:
        """Worksheet row numbers already successfully sent to."""
        return {r.row for r in self.records() if r.status == "sent" and r.row}


def now_iso() -> str:
    """Local timestamp, seconds precision, for the sheet and the ledger."""
    return datetime.now().astimezone().isoformat(timespec="seconds")
