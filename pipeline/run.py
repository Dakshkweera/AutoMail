"""Unattended entry point for Windows Task Scheduler, cron, or a CI job.

Runs a single daily batch with the confirmation prompt suppressed — there is no
human present to answer it. Everything else (daily cap, throttle, resume,
logging) behaves exactly as an interactive run.

    python -m pipeline.run
    python -m pipeline.run --only hr --limit 20

Exit codes: 0 success (including nothing to send), 2 configuration or fatal
error, 130 interrupted.
"""

from __future__ import annotations

import sys

from .main import run

if __name__ == "__main__":
    args = list(sys.argv[1:])
    if "--yes" not in args:
        args.append("--yes")
    if "--dry-run" in args:
        # A scheduled dry run is a contradiction; almost certainly a mistake.
        print("Refusing to schedule a dry run — drop --dry-run.", file=sys.stderr)
        raise SystemExit(2)
    raise SystemExit(run(args))
