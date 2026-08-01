"""Configuration loading and validation.

Secrets live in `.env` and are never hardcoded. A live run refuses to start
if anything required is missing or out of range; a dry run only needs the
non-secret settings, so templates can be tested before Gmail is set up.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Hard ceiling on the daily cap. Deliberately not configurable -- an
# "unlimited" mode is the fastest way to get a sending account flagged.
MAX_DAILY_LIMIT = 100

# Floor on the inter-send delay, in seconds. Anything faster looks automated.
MIN_SEND_DELAY = 5.0

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")

# Values shipped in .env.example. If one survives into .env the user copied
# the template without editing it, which we should catch before sending.
PLACEHOLDERS = {
    "xxxx xxxx xxxx xxxx",
    "your.outreach@gmail.com",
    "you@gmail.com",
    "your name",
}


class ConfigError(RuntimeError):
    """Configuration is missing or invalid. Aborts the run."""


@dataclass(frozen=True)
class Config:
    smtp_host: str
    smtp_port: int
    sender_email: str
    sender_app_password: str
    sender_name: str
    reply_to: str
    daily_limit: int
    send_delay_min: float
    send_delay_max: float
    sheet_path: Path
    sheet_name: str | None
    resume_path: Path | None
    resume_link: str
    templates_dir: Path
    ledger_path: Path
    log_dir: Path

    @property
    def from_header(self) -> str:
        """RFC-5322 From value with a display name."""
        return f"{self.sender_name} <{self.sender_email}>" if self.sender_name else self.sender_email


def _resolve(value: str) -> Path:
    """Resolve a configured path against the project root when relative."""
    path = Path(value.strip().strip('"').strip("'"))
    return path if path.is_absolute() else (PROJECT_ROOT / path)


def _get(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _get_int(key: str, default: int) -> int:
    raw = _get(key) or str(default)
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a whole number, got {raw!r}") from exc


def _get_float(key: str, default: float) -> float:
    raw = _get(key) or str(default)
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{key} must be a number, got {raw!r}") from exc


def _check_secrets(email: str, password: str, name: str) -> None:
    """Validate the credentials needed for a live send."""
    missing = [
        key
        for key, value in (("SENDER_EMAIL", email), ("SENDER_APP_PASSWORD", password))
        if not value
    ]
    if missing:
        raise ConfigError(
            f"Missing required secret(s): {', '.join(missing)}.\n"
            "Copy .env.example to .env and fill them in. See the README for how to\n"
            "create a Gmail App Password (requires 2-factor auth on the account)."
        )

    for key, value in (
        ("SENDER_EMAIL", email),
        ("SENDER_APP_PASSWORD", password),
        ("SENDER_NAME", name),
    ):
        if value.lower() in PLACEHOLDERS:
            raise ConfigError(
                f"{key} is still set to the .env.example placeholder ({value!r}). "
                "Edit .env with your real values."
            )

    if not EMAIL_RE.match(email):
        raise ConfigError(f"SENDER_EMAIL is not a valid address: {email!r}")

    # Gmail App Passwords are 16 characters, usually shown in groups of four.
    if len(password.replace(" ", "")) != 16:
        raise ConfigError(
            "SENDER_APP_PASSWORD does not look like a Gmail App Password "
            "(expected 16 characters). Do not use your normal account password — "
            "generate an App Password instead. See the README."
        )


def load_config(*, require_secrets: bool = True, env_file: Path | None = None) -> Config:
    """Read `.env` into a validated Config.

    Args:
        require_secrets: When False (dry run), SMTP credentials may be absent.
        env_file: Override the .env location. Defaults to the project root.
    """
    load_dotenv(env_file or (PROJECT_ROOT / ".env"), override=False)

    sender_email = _get("SENDER_EMAIL")
    # Gmail shows App Passwords space-separated; the spaces are cosmetic.
    sender_app_password = _get("SENDER_APP_PASSWORD").replace(" ", "")
    sender_name = _get("SENDER_NAME")

    if require_secrets:
        _check_secrets(sender_email, _get("SENDER_APP_PASSWORD"), sender_name)

    daily_limit = _get_int("DAILY_LIMIT", 30)
    if daily_limit < 1:
        raise ConfigError(f"DAILY_LIMIT must be at least 1, got {daily_limit}")
    if daily_limit > MAX_DAILY_LIMIT:
        raise ConfigError(
            f"DAILY_LIMIT is capped at {MAX_DAILY_LIMIT}, got {daily_limit}. "
            "This ceiling is intentional: high cold volume from one account "
            "gets it flagged. Ramp up over days instead."
        )

    delay_min = _get_float("SEND_DELAY_MIN", 45)
    delay_max = _get_float("SEND_DELAY_MAX", 90)
    if delay_min < MIN_SEND_DELAY:
        raise ConfigError(
            f"SEND_DELAY_MIN must be at least {MIN_SEND_DELAY:g}s, got {delay_min:g}s. "
            "Faster than this reads as automated traffic."
        )
    if delay_max < delay_min:
        raise ConfigError(
            f"SEND_DELAY_MAX ({delay_max:g}s) must be greater than or equal to "
            f"SEND_DELAY_MIN ({delay_min:g}s)."
        )

    resume_raw = _get("RESUME_PATH")
    resume_path = _resolve(resume_raw) if resume_raw else None

    sheet_name = _get("SHEET_NAME") or None

    return Config(
        smtp_host=_get("SMTP_HOST", "smtp.gmail.com"),
        smtp_port=_get_int("SMTP_PORT", 465),
        sender_email=sender_email,
        sender_app_password=sender_app_password,
        sender_name=sender_name,
        reply_to=_get("REPLY_TO"),
        daily_limit=daily_limit,
        send_delay_min=delay_min,
        send_delay_max=delay_max,
        sheet_path=_resolve(_get("SHEET_PATH", "startups.xlsx")),
        sheet_name=sheet_name,
        resume_path=resume_path,
        resume_link=_get("RESUME_LINK"),
        templates_dir=_resolve(_get("TEMPLATES_DIR", "templates")),
        ledger_path=_resolve(_get("LEDGER_PATH", "state/ledger.jsonl")),
        log_dir=_resolve(_get("LOG_DIR", "logs")),
    )
