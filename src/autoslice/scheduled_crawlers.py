"""Single definition of the read-only crawler jobs and their renderings.

``config/scheduled_crawlers.v1.json`` is the only place the crawler schedule,
lock, log, cache and argument list are written. The same definition renders
cron commands and systemd services and timers for the selected runtime base.

Only ``crawl_*.py`` entry points may be listed: the jobs read public sources and
write state/cache files, and never upload, publish or touch the runner kill
switches.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re

from src.autoslice.base_default import PRODUCTION_BASE

DEFINITION = Path(__file__).resolve().parents[2] / "config" / "scheduled_crawlers.v1.json"
SCHEMA_VERSION = "scheduled-crawler-jobs.v1"
UNIT_PREFIX = "oci3-crawl-"  # compatibility with already installed units
DEFAULT_BASE = PRODUCTION_BASE
_ID = re.compile(r"[a-z][a-z0-9-]*\Z")
_SCRIPT = re.compile(r"crawl_[a-z_]+\.py\Z")
# No whitespace, quote, `$` or `%`: tokens are safe in a cron line, a bash -lc
# string and a systemd ExecStart without any escaping.
_TOKEN = re.compile(r"[A-Za-z0-9_./{}:=@+-]+\Z")
_CRON = re.compile(r"(\d{1,2}) (\d{1,2}) \* \* ([0-6*])\Z")
_WEEKDAYS = ("Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat")


class CrawlerDefinitionError(ValueError):
    """The crawler definition is malformed or unsafe."""


@dataclass(frozen=True)
class CrawlerJob:
    id: str
    script: str
    cron: str
    free_cron_var: str | None  # Optional legacy cron variable
    needs_cpa_env: bool
    lock: str
    log: str
    args: tuple[str, ...]
    description: str
    unit_prefix: str = UNIT_PREFIX

    @property
    def service_unit(self) -> str:
        return f"{self.unit_prefix}{self.id}.service"

    @property
    def timer_unit(self) -> str:
        return f"{self.unit_prefix}{self.id}.timer"


def _text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise CrawlerDefinitionError(f"{field} must be a nonempty string")
    return value


def _job(raw: object, unit_prefix: str = UNIT_PREFIX) -> CrawlerJob:
    if not isinstance(raw, dict):
        raise CrawlerDefinitionError("crawler entry must be an object")
    job_id = _text(raw.get("id"), "id")
    if _ID.match(job_id) is None:
        raise CrawlerDefinitionError(f"unsafe crawler id: {job_id!r}")
    script = _text(raw.get("script"), f"{job_id}.script")
    if _SCRIPT.match(script) is None:
        raise CrawlerDefinitionError(f"{job_id}: only crawl_*.py read-only entry points may be scheduled")
    cron = _text(raw.get("cron"), f"{job_id}.cron")
    if _CRON.match(cron) is None:
        raise CrawlerDefinitionError(f"{job_id}: cron must be 'M H * * D' with D in 0-6 or *")
    needs_cpa = raw.get("needs_cpa_env")
    if not isinstance(needs_cpa, bool):
        raise CrawlerDefinitionError(f"{job_id}.needs_cpa_env must be boolean")
    args = raw.get("args")
    if not isinstance(args, list) or not args:
        raise CrawlerDefinitionError(f"{job_id}.args must be a nonempty list")
    tokens = tuple(_text(token, f"{job_id}.args") for token in args)
    lock, log = _text(raw.get("lock"), f"{job_id}.lock"), _text(raw.get("log"), f"{job_id}.log")
    for token in (*tokens, lock, log):
        if _TOKEN.match(token) is None:
            raise CrawlerDefinitionError(f"{job_id}: unsafe token {token!r}")
    free_var = raw.get("free_cron_var")
    return CrawlerJob(job_id, script, cron, None if free_var is None else _text(free_var, f"{job_id}.free_cron_var"),
                      needs_cpa, lock, log, tokens, _text(raw.get("description"), f"{job_id}.description"), unit_prefix)


@dataclass(frozen=True)
class FreeOnlyJob:
    """A job the free deployer installs that deployment must not migrate."""

    cron_var: str
    job: str
    reason: str


@dataclass(frozen=True)
class Definition:
    crawlers: tuple[CrawlerJob, ...]
    not_migrated: tuple[FreeOnlyJob, ...]


def _other(name: str, raw: object) -> FreeOnlyJob:
    if not isinstance(raw, dict) or raw.get("disposition") != "not_migrated":
        raise CrawlerDefinitionError(f"{name}: only not_migrated dispositions are allowed here")
    reason = _text(raw.get("reason"), f"{name}.reason")
    if len(reason) < 40:
        raise CrawlerDefinitionError(f"{name}: the reason must explain the decision")
    return FreeOnlyJob(name, _text(raw.get("job"), f"{name}.job"), reason)


def load_definition(path: Path | None = None) -> Definition:
    document: object = json.loads((path or DEFINITION).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or document.get("schema_version") != SCHEMA_VERSION:
        raise CrawlerDefinitionError("unsupported scheduled crawler definition")
    raw_jobs = document.get("crawlers")
    if not isinstance(raw_jobs, list) or not raw_jobs:
        raise CrawlerDefinitionError("crawlers must be a nonempty list")
    unit_prefix = _text(document.get("unit_prefix", UNIT_PREFIX), "unit_prefix")
    if not _ID.fullmatch(unit_prefix):
        raise CrawlerDefinitionError("invalid unit_prefix")
    jobs = tuple(_job(raw, unit_prefix) for raw in raw_jobs)
    for field in ("id", "script", "free_cron_var", "lock", "log"):
        values = [value for job in jobs if (value := getattr(job, field)) is not None]
        if len(set(values)) != len(values):
            raise CrawlerDefinitionError(f"duplicate crawler {field}")
    raw_others = document.get("free_other_jobs")
    if not isinstance(raw_others, dict):
        raise CrawlerDefinitionError("free_other_jobs must be an object")
    others = tuple(_other(str(name), raw) for name, raw in raw_others.items())
    if {job.free_cron_var for job in jobs if job.free_cron_var} & {other.cron_var for other in others}:
        raise CrawlerDefinitionError("a free job cannot be both migrated and not migrated")
    return Definition(jobs, others)


def load_jobs(path: Path | None = None) -> tuple[CrawlerJob, ...]:
    return load_definition(path).crawlers


def _expand(text: str, base: str) -> str:
    return text.replace("{base}", base)


def _inner_command(job: CrawlerJob, base: str, *, python: str, repo: str) -> str:
    parts = [f"cd {repo}"]
    if job.needs_cpa_env:
        # The shell sources the credentials file itself; no deployer or test
        # reads, copies or prints its contents.
        parts.append(f"set -a && source {base}/cpa.env && set +a")
    parts.append(f"{python} scripts/{job.script} " + " ".join(_expand(arg, base) for arg in job.args))
    return " && ".join(parts)


def render_free_cron(job: CrawlerJob, *, base: str = DEFAULT_BASE) -> str:
    """The legacy cron line, with ``$cron_repo`` left symbolic (only for jobs that have a free_cron_var)."""
    inner = _inner_command(job, base, python="python3", repo="$cron_repo")
    return (f"{job.cron} /usr/bin/flock -n {_expand(job.lock, base)} /bin/bash -lc '{inner}'"
            f" >> {_expand(job.log, base)} 2>&1")


def on_calendar(job: CrawlerJob) -> str:
    match = _CRON.match(job.cron)
    if match is None:
        raise CrawlerDefinitionError(f"{job.id}: malformed cron")
    minute, hour, weekday = match.groups()
    if not (0 <= int(minute) < 60 and 0 <= int(hour) < 24):
        raise CrawlerDefinitionError(f"{job.id}: cron time out of range")
    day = "" if weekday == "*" else _WEEKDAYS[int(weekday)] + " "
    return f"{day}*-*-* {int(hour):02d}:{int(minute):02d}:00 UTC"


def render_service(job: CrawlerJob, *, base: str = DEFAULT_BASE, profile: str | None = None) -> str:
    if not base.startswith("/") or not _TOKEN.fullmatch(base) or "{" in base or "}" in base:
        raise CrawlerDefinitionError("base must be an absolute path with no shell metacharacters")
    if profile is not None and not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", profile):
        raise CrawlerDefinitionError("invalid profile id")
    profile_env = f"Environment=AUTOSLICE_PROFILE={profile}\n" if profile else ""
    repo = f"{base}/current/repo"
    # -B: the sealed deployed tree must never gain __pycache__ files.
    inner = _inner_command(job, base, python=f"{base}/venv-main/bin/python -B", repo=repo)
    log = _expand(job.log, base)
    return (
        "[Unit]\n"
        f"Description=Read-only crawler {job.id}\n"
        "Wants=network-online.target\n"
        "After=network-online.target\n"
        "\n"
        "[Service]\n"
        "Type=oneshot\n"
        "User=root\n"
        f"WorkingDirectory={repo}\n"
        "Environment=PYTHONDONTWRITEBYTECODE=1\n"
        f"Environment=AUTOSLICE_BASE={base}\n"
        f"{profile_env}"
        f"ExecStart=/usr/bin/flock -n {_expand(job.lock, base)} /bin/bash -lc '{inner}'\n"
        "TimeoutStartSec=4h\n"
        "KillMode=control-group\n"
        f"StandardOutput=append:{log}\n"
        f"StandardError=append:{log}\n"
    )


def render_timer(job: CrawlerJob) -> str:
    return (
        "[Unit]\n"
        f"Description=Schedule read-only crawler {job.id} ({on_calendar(job)})\n"
        "\n"
        "[Timer]\n"
        f"OnCalendar={on_calendar(job)}\n"
        "Persistent=true\n"
        "AccuracySec=1min\n"
        f"Unit={job.service_unit}\n"
        "\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def render_units(jobs: tuple[CrawlerJob, ...], *, base: str = DEFAULT_BASE, profile: str | None = None) -> dict[str, str]:
    units: dict[str, str] = {}
    for job in jobs:
        units[job.service_unit] = render_service(job, base=base, profile=profile)
        units[job.timer_unit] = render_timer(job)
    return units
