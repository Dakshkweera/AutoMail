"""Per-run logging to both the console and a timestamped file."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass
class RunStats:
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    pending_left: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    def record_skip(self, reason: str) -> None:
        self.skipped += 1
        key = reason.split(":")[0].strip()
        self.reasons[key] = self.reasons.get(key, 0) + 1


class RunLogger:
    """Writes to logs/run_<timestamp>.log and stdout."""

    def __init__(self, log_dir: Path, *, dry_run: bool = False):
        self.stats = RunStats()
        self.dry_run = dry_run

        log_dir = Path(log_dir)
        log_dir.mkdir(parents=True, exist_ok=True)
        suffix = "dryrun" if dry_run else "send"
        self.path = log_dir / f"run_{datetime.now():%Y%m%d_%H%M%S}_{suffix}.log"

        self._logger = logging.getLogger(f"automail.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False

        file_handler = logging.FileHandler(self.path, encoding="utf-8")
        file_handler.setFormatter(logging.Formatter("%(asctime)s  %(levelname)-7s %(message)s"))
        self._logger.addHandler(file_handler)

        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter("%(message)s"))
        self._logger.addHandler(console)

    def info(self, message: str = "") -> None:
        self._logger.info(message)

    def warn(self, message: str) -> None:
        self._logger.warning(message)

    def error(self, message: str) -> None:
        self._logger.error(message)

    def rule(self, title: str = "") -> None:
        self._logger.info("-" * 64 if not title else f"--- {title} " + "-" * max(0, 59 - len(title)))

    def sent(self, row: int, email: str, template: str, subject: str) -> None:
        self.stats.sent += 1
        verb = "WOULD SEND" if self.dry_run else "SENT"
        self._logger.info(f"{verb}  row {row:>3}  {email:<34} [{template}]  {subject}")

    def skipped(self, row: int, email: str, reason: str) -> None:
        self.stats.record_skip(reason)
        label = email or "(no address)"
        self._logger.warning(f"SKIP  row {row:>3}  {label:<34} {reason}")

    def failed(self, row: int, email: str, reason: str) -> None:
        self.stats.failed += 1
        self._logger.error(f"FAIL  row {row:>3}  {email:<34} {reason}")

    def summary(self) -> None:
        stats = self.stats
        self.info("")
        self.rule()
        verb = "would send" if self.dry_run else "sent"
        self.info(f"{verb}: {stats.sent}   skipped: {stats.skipped}   failed: {stats.failed}")
        if stats.reasons:
            self.info("skip reasons:")
            for reason, count in sorted(stats.reasons.items(), key=lambda kv: -kv[1]):
                self.info(f"  {count:>3}  {reason}")
        if stats.pending_left:
            self.info(f"{stats.pending_left} row(s) still pending — they wait for the next run.")
        self.info(f"log: {self.path}")

    def close(self) -> None:
        for handler in list(self._logger.handlers):
            handler.close()
            self._logger.removeHandler(handler)
