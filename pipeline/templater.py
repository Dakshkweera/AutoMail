"""Template loading, rendering, and per-row validation.

Required merge fields are not hardcoded — they are derived from the
placeholders each template actually uses. Adding `{role}` to a template
automatically makes a `Role` column mandatory for rows using it, with no code
change.

A row that cannot be fully personalised is skipped, never sent half-filled.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

PLACEHOLDER_RE = re.compile(r"\{(\w+)\}")

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$")

# Sheet columns that may hold the contact's name, in preference order.
NAME_COLUMNS = (
    "name",
    "first name",
    "contact name",
    "founder / contact",
    "founder(s) to contact",
    "founder(s) & title",
    "founder",
    "contact",
)

# Research placeholders that are not people. Matched against the whole cell —
# checking only the first word would let "Not confirmed — check listing"
# through as the name "Not".
JUNK_NAME_RE = re.compile(
    r"not\s+confirmed|check\s+(the\s+)?(yc|listing|wellfound|company)|apply\s+via"
    r"|careers?\s+portal|^\s*n/?a\s*$|^\s*[-–—]+\s*$|^\s*tbd\s*$|^\s*unknown\s*$"
    r"|^\s*none\s*$|^\s*team\s*$|^\s*hiring\s*$",
    re.IGNORECASE,
)

# Trailing role text to strip: "Saurabh Chauhan (CEO & Co-founder)" -> "Saurabh Chauhan".
# A plain hyphen only separates when spaced, so "Jean-Luc" survives intact.
ROLE_SUFFIX_RE = re.compile(r"(?:\s*[\(\[,–—]|\s+-\s+).*$", re.DOTALL)

# Honorifics to drop before taking the first name.
HONORIFICS = {"mr", "mrs", "ms", "miss", "dr", "prof", "shri", "smt"}


class TemplateError(RuntimeError):
    """A template is missing or malformed. Aborts the run at startup."""


class RowError(ValueError):
    """A single row cannot be sent. Skips the row, never the batch."""


@dataclass(frozen=True)
class Template:
    name: str
    subject: str
    body: str
    attach_resume: bool
    required_fields: frozenset[str]

    def render(self, values: dict[str, str]) -> tuple[str, str]:
        """Return (subject, body). Caller must have validated fields first."""
        try:
            return self.subject.format_map(values), self.body.format_map(values)
        except KeyError as exc:  # pragma: no cover - guarded by validate()
            raise RowError(f"template '{self.name}' needs missing field {exc}") from exc

    def validate(self, values: dict[str, str]) -> None:
        """Raise if any placeholder this template uses has no value."""
        missing = sorted(f for f in self.required_fields if not str(values.get(f, "")).strip())
        if missing:
            raise RowError(
                f"missing required field(s) for template '{self.name}': {', '.join(missing)}"
            )


def load_templates(templates_dir: Path) -> dict[str, Template]:
    """Load every template subdirectory. Fails loudly on a broken one."""
    templates_dir = Path(templates_dir)
    if not templates_dir.is_dir():
        raise TemplateError(f"Templates directory not found: {templates_dir}")

    templates: dict[str, Template] = {}
    for folder in sorted(p for p in templates_dir.iterdir() if p.is_dir()):
        subject_file = folder / "subject.txt"
        body_file = folder / "body.txt"

        for required in (subject_file, body_file):
            if not required.exists():
                raise TemplateError(f"Template '{folder.name}' is missing {required.name}")

        # Subject must be a single line; a newline in a header breaks the message.
        subject = subject_file.read_text(encoding="utf-8").strip().replace("\n", " ")
        body = body_file.read_text(encoding="utf-8").strip("\n")

        if not subject:
            raise TemplateError(f"Template '{folder.name}' has an empty subject.txt")
        if not body.strip():
            raise TemplateError(f"Template '{folder.name}' has an empty body.txt")

        attach_resume = False
        meta_file = folder / "meta.json"
        if meta_file.exists():
            try:
                meta = json.loads(meta_file.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise TemplateError(f"Template '{folder.name}' has invalid meta.json: {exc}") from exc
            attach_resume = bool(meta.get("attach_resume", False))

        fields = frozenset(PLACEHOLDER_RE.findall(subject)) | frozenset(PLACEHOLDER_RE.findall(body))
        templates[folder.name.lower()] = Template(
            name=folder.name.lower(),
            subject=subject,
            body=body,
            attach_resume=attach_resume,
            required_fields=fields,
        )

    if not templates:
        raise TemplateError(f"No templates found in {templates_dir}")
    return templates


def derive_name(values: dict[str, str]) -> str:
    """Best first name for the row, or "" if none is usable.

    Prefers an explicit `Name` column, then falls back to research columns like
    `Founder / Contact` — stripping the trailing title and rejecting research
    placeholders so nobody gets an email addressed "Hi Not".
    """
    for column in NAME_COLUMNS:
        raw = str(values.get(column, "")).strip()
        if not raw or JUNK_NAME_RE.search(raw):
            continue

        # "Mukund Jha (CEO) & Madhav Jha (CTO)" -> "Mukund Jha" -> "Mukund"
        cleaned = ROLE_SUFFIX_RE.sub("", raw).strip()
        if not cleaned:
            continue

        parts = [p for p in re.split(r"\s+", cleaned) if p]
        while parts and parts[0].lower().rstrip(".") in HONORIFICS:
            parts.pop(0)
        if not parts:
            continue

        first = parts[0].strip(".,")
        # A real given name: letters (allowing O'Brien / Jean-Luc), 2+ chars.
        if len(first) >= 2 and re.fullmatch(r"[A-Za-z][A-Za-z'\-]+", first):
            return first
    return ""


def validate_email(address: str, *, check_mx: bool = False) -> None:
    """Raise RowError if the address is unusable."""
    address = (address or "").strip()
    if not address:
        raise RowError("no email address")
    if " " in address or address.count("@") != 1:
        raise RowError(f"malformed email address: {address!r}")
    if not EMAIL_RE.match(address):
        raise RowError(f"malformed email address: {address!r}")
    if check_mx:
        domain = address.rsplit("@", 1)[1].lower()
        if not _domain_has_mx(domain):
            raise RowError(f"domain does not accept mail: {domain}")


@lru_cache(maxsize=512)
def _domain_has_mx(domain: str) -> bool:
    """True if the domain has MX (or A) records. True if we cannot check.

    Never fails a row because dnspython is absent or the network is down —
    that would silently skip good addresses.
    """
    try:
        import dns.resolver  # type: ignore[import-untyped]
    except ImportError:
        return True

    try:
        resolver = dns.resolver.Resolver()
        resolver.lifetime = resolver.timeout = 5.0
        try:
            answers = resolver.resolve(domain, "MX")
            if answers:
                return True
        except dns.resolver.NoAnswer:
            # No MX is legal; mail then falls back to the A record.
            resolver.resolve(domain, "A")
            return True
        return False
    except Exception as exc:  # noqa: BLE001 - network/DNS errors are non-fatal
        module = type(exc).__module__
        if module.startswith("dns."):
            name = type(exc).__name__
            # Only these two prove the domain cannot receive mail.
            if name in {"NXDOMAIN", "NoNameservers"}:
                return False
        return True


def build_values(
    row_values: dict[str, str],
    *,
    name: str,
    resume_link: str = "",
    sender_name: str = "",
) -> dict[str, str]:
    """Merge sheet columns with pipeline-provided fields for rendering.

    Sheet columns come first; the derived name and config values are layered on
    top so `{name}`, `{resume_link}` and `{sender_name}` always resolve.
    """
    values = dict(row_values)
    values["name"] = name
    values["resume_link"] = resume_link
    values["sender_name"] = sender_name
    return values
