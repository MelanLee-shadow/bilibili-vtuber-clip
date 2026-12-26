"""Extract and load the shared title-cover editorial method."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import NotRequired, TypedDict

SKILL_FILE = "SKILL.md"
WRITER_FILE = "references/writer-prompt.md"   # how the title and the cover text are written: the writer's prompt body
JUDGE_FILE = "references/judge-prompt.md"     # section 八 item 3: the fact judge
PAIR_FILE = "references/pair-judge-prompt.md"  # section 五 题封成对: the pair judge
EXAGGERATION_FILE = "references/exaggeration-boundary.md"   # where exaggeration may be used; a method may have none
SKILL_HOOK_SECTION = ("## 三、", "## 四、")     # finding the landings, before the title is written; a method may have none
SKILL_PAIR_SECTION = ("### 题封成对", "## 六、")  # single source of truth for title-cover pairing
JUDGE_RULES_START = "3. **意思**"
JUDGE_RULES_LAST = "**判官守则**"
JUDGE_TEMPLATE_SLOT = "@@RULES@@"
PAIR_TEMPLATE_SLOT = "@@PAIR_RULES@@"
WRITER_OUTPUT_HEADING = "## 输出"      # the writer body's last section: the answer's shape, placed last in the prompt
WRITER_COVER_HEADING = "## 封面字"     # the writer body's section on the cover text
EXAGGERATION_HEADING = "=== 夸张的边界 ==="   # heads the boundary in the fact judge's prompt (the template's @@EXAGGERATION@@)


def _method_path() -> Path:
    """The active channel's title method (its asset directory): a channel writes titles by its own method."""
    from src.autoslice.channel_profile import load_channel_profile

    return load_channel_profile(Path(__file__).resolve().parents[2]).asset_root / "title_editorial_method.json"


TITLE_EDITORIAL_METHOD = _method_path()


class AuthorityError(RuntimeError):
    """An authority file or one of its required sections is missing or malformed."""


class SourceRecord(TypedDict):
    name: str
    path: str
    sha256: str


class ProjectionData(TypedDict):
    hooks: str
    writer: str
    judge_rules: str
    pair_rules: str
    sources: list[SourceRecord]
    judge_template: str
    judge_source: SourceRecord
    pair_template: str
    pair_source: SourceRecord
    exaggeration: NotRequired[str]    # references/exaggeration-boundary.md; absent when the method has none


@dataclass(frozen=True)
class Source:
    name: str
    path: str
    sha256: str

    def as_dict(self) -> SourceRecord:
        return {"name": self.name, "path": self.path, "sha256": self.sha256}


def _read(name: str, path: Path) -> tuple[str, Source]:
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise AuthorityError(f"{name} unreadable: {path}: {exc}") from exc
    return data.decode("utf-8"), Source(name, str(path), hashlib.sha256(data).hexdigest())


def _between(text: str, start: str, end: str | None, *, where: str) -> str:
    """Extract complete lines from the start marker to just before the end marker."""
    lines = text.splitlines()
    try:
        i = next(n for n, ln in enumerate(lines) if ln.startswith(start))
    except StopIteration:
        raise AuthorityError(f"{where}: section marker {start!r} not found") from None
    j = len(lines)
    if end is not None:
        try:
            j = next(n for n in range(i + 1, len(lines)) if lines[n].startswith(end))
        except StopIteration:
            raise AuthorityError(f"{where}: section marker {end!r} not found after {start!r}") from None
    return "\n".join(lines[i:j]).strip()


def judge_rules(skill_text: str) -> str:
    """Section 八 item 3 through the 判官守则 paragraph, as used by the manual lane."""
    lines = skill_text.splitlines()
    try:
        i = next(n for n, ln in enumerate(lines) if ln.lstrip().startswith(JUDGE_RULES_START))
        j = next(n for n in range(i + 1, len(lines)) if lines[n].lstrip().startswith(JUDGE_RULES_LAST))
    except StopIteration:
        raise AuthorityError("SKILL.md: section 八 item 3 (judge rules) not found") from None
    return "\n".join(lines[i:j + 1]).strip()


def judge_template(judge_file_text: str, name: str = "judge-prompt.md", slot: str = JUDGE_TEMPLATE_SLOT) -> str:
    """A judge's template: the file after its first `---` line, which must carry its rule slot (judge-prompt.md, the
    fact judge of section 八 item 3: @@RULES@@; pair-judge-prompt.md, the pair judge of section 五: @@PAIR_RULES@@)."""
    parts = judge_file_text.split("\n---\n", 1)
    if len(parts) != 2 or slot not in parts[1]:
        raise AuthorityError(f"{name}: template after '---' with {slot} not found")
    return parts[1].strip()


def writer_body(writer_file_text: str, name: str = "writer-prompt.md") -> str:
    """The writer's prompt body: writer-prompt.md after its first `---` line, a `# ` heading first and its
    `## 输出` section (the answer's shape) last."""
    parts = writer_file_text.split("\n---\n", 1)
    body = parts[1].strip() if len(parts) == 2 else ""
    if not body.startswith("# ") or f"\n{WRITER_OUTPUT_HEADING}\n" not in body or f"\n{WRITER_COVER_HEADING}" not in body:
        raise AuthorityError(f"{name}: body after '---' with a '# ' heading, {WRITER_COVER_HEADING} and {WRITER_OUTPUT_HEADING} "
                             "not found")
    return body


@dataclass(frozen=True)
class EditorialMethod:
    hooks: str                    # skill section 三 (finding the landings); "" when the method has no such section
    writer: str                   # references/writer-prompt.md after `---`: how the title and the cover text are written
    judge_rules: str              # skill section 八 item 3 (the fact judge's rule text)
    pair_rules: str               # SKILL.md ### 题封成对 body (the pair judge's rule text)
    sources: tuple[Source, Source]    # the files the writer's prompt carries: SKILL.md, writer-prompt.md
    judge_template: str           # references/judge-prompt.md after `---`
    judge_source: Source          # judge-prompt.md, recorded with the judge's prompt but not part of `sources`
    pair_template: str            # references/pair-judge-prompt.md after `---`
    pair_source: Source
    exaggeration: str = ""        # references/exaggeration-boundary.md: where an exaggerated name may be used; "" when none


def writer_rules(method: EditorialMethod) -> str:
    """The writer body without its `## 输出` section: how to write, as the prompts that do not write a pair read it."""
    return method.writer.partition(f"\n{WRITER_OUTPUT_HEADING}\n")[0].strip()


def writer_output(method: EditorialMethod) -> str:
    """The writer body's `## 输出` section, the last part of the writer's prompt."""
    return WRITER_OUTPUT_HEADING + "\n" + method.writer.partition(f"\n{WRITER_OUTPUT_HEADING}\n")[2].strip()


def cover_text(method: EditorialMethod) -> str:
    """The writer body's cover-text section (`## 封面字…` up to the next `## `)."""
    lines = method.writer.splitlines()
    i = next((n for n, ln in enumerate(lines) if ln.startswith(WRITER_COVER_HEADING)), None)
    if i is None:
        raise AuthorityError(f"writer-prompt.md: section {WRITER_COVER_HEADING!r} not found")
    j = next((n for n in range(i + 1, len(lines)) if lines[n].startswith("## ")), len(lines))
    return "\n".join(lines[i:j]).strip()


def extract_title_editorial_method(root: Path) -> EditorialMethod:
    """Read the same source sections and byte hashes used by the manual lane; sources are named after the directory."""
    name = root.resolve().name
    skill, s_skill = _read(f"{name}/{SKILL_FILE}", root / SKILL_FILE)
    writer, s_writer = _read(f"{name}/{WRITER_FILE}", root / WRITER_FILE)
    judge, s_judge = _read(f"{name}/{JUDGE_FILE}", root / JUDGE_FILE)
    pair, s_pair = _read(f"{name}/{PAIR_FILE}", root / PAIR_FILE)
    boundary_path = root / EXAGGERATION_FILE
    exaggeration = _read(f"{name}/{EXAGGERATION_FILE}", boundary_path)[0].strip() if boundary_path.exists() else ""
    has_hooks = any(line.startswith(SKILL_HOOK_SECTION[0]) for line in skill.splitlines())
    raw_pair = _between(skill, *SKILL_PAIR_SECTION, where="SKILL.md")
    pair_body = "\n".join(raw_pair.splitlines()[1:]).strip()
    if not pair_body:
        raise AuthorityError("SKILL.md: ### 题封成对 is empty")
    return EditorialMethod(
        hooks=_between(skill, *SKILL_HOOK_SECTION, where="SKILL.md") if has_hooks else "",
        writer=writer_body(writer),
        judge_rules=judge_rules(skill),
        pair_rules=pair_body,
        sources=(s_skill, s_writer),
        judge_template=judge_template(judge),
        judge_source=s_judge,
        pair_template=judge_template(pair, "pair-judge-prompt.md", PAIR_TEMPLATE_SLOT),
        pair_source=s_pair,
        exaggeration=exaggeration,
    )


def projection_data(method: EditorialMethod) -> ProjectionData:
    """Make a portable, deterministic projection with source filenames and byte hashes."""
    sources: list[SourceRecord] = [
        {"name": source.name, "path": path, "sha256": source.sha256}
        for source, path in zip(method.sources, (SKILL_FILE, WRITER_FILE), strict=True)
    ]
    data: ProjectionData = {
        "hooks": method.hooks, "writer": method.writer, "judge_rules": method.judge_rules, "pair_rules": method.pair_rules,
        "sources": sources, "judge_template": method.judge_template,
        "judge_source": {"name": method.judge_source.name, "path": JUDGE_FILE, "sha256": method.judge_source.sha256},
        "pair_template": method.pair_template,
        "pair_source": {"name": method.pair_source.name, "path": PAIR_FILE, "sha256": method.pair_source.sha256}}
    if method.exaggeration:
        data["exaggeration"] = method.exaggeration
    return data


def _source_record(source: object, skill: str | None, source_path: str, path: Path) -> Source:
    """One recorded source, named `<method directory>/<file>`; every source of a projection names the same directory."""
    if (not isinstance(source, dict) or set(source) != {"name", "path", "sha256"}
            or not isinstance(source["name"], str)
            or re.fullmatch(r"[^/\s]+/" + re.escape(source_path), source["name"]) is None
            or (skill is not None and source["name"] != f"{skill}/{source_path}") or source["path"] != source_path
            or not isinstance(source["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", source["sha256"]) is None):
        raise AuthorityError(f"title editorial method malformed: {path}: invalid source record")
    return Source(source["name"], source_path, source["sha256"])


def load_title_editorial_method() -> EditorialMethod:
    """Load the deployed projection; missing or malformed content is an error."""
    path = TITLE_EDITORIAL_METHOD
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise AuthorityError(f"title editorial method unreadable: {path}: {exc}") from exc
    keys = {"hooks", "writer", "judge_rules", "pair_rules", "sources", "judge_template", "judge_source", "pair_template",
            "pair_source"}
    if not isinstance(payload, dict) or set(payload) - {"exaggeration"} != keys:
        raise AuthorityError(f"title editorial method malformed: {path}: expected {', '.join(sorted(keys))}")
    exaggeration = payload.get("exaggeration", "")
    if not isinstance(exaggeration, str) or ("exaggeration" in payload and not exaggeration.strip()):
        raise AuthorityError(f"title editorial method malformed: {path}: exaggeration must be non-empty text when present")
    writer, rules, pair_rules, template, pair_template = (payload[key] for key in (
        "writer", "judge_rules", "pair_rules", "judge_template", "pair_template"))
    hooks = payload["hooks"]
    if (not all(isinstance(value, str) and value.strip() for value in (writer, rules, pair_rules, template, pair_template))
            or not isinstance(hooks, str) or (hooks and not hooks.startswith(SKILL_HOOK_SECTION[0]))
            or not rules.startswith(JUDGE_RULES_START) or JUDGE_RULES_LAST not in rules
            or JUDGE_TEMPLATE_SLOT not in template or PAIR_TEMPLATE_SLOT not in pair_template):
        raise AuthorityError(f"title editorial method malformed: {path}: missing required editorial text")
    try:
        writer_body("\n---\n" + writer)
    except AuthorityError as exc:
        raise AuthorityError(f"title editorial method malformed: {path}: writer: {exc}") from exc
    raw_sources = payload["sources"]
    if not isinstance(raw_sources, list) or len(raw_sources) != 2:
        raise AuthorityError(f"title editorial method malformed: {path}: invalid sources")
    first = _source_record(raw_sources[0], None, SKILL_FILE, path)
    skill = first.name.split("/", 1)[0]
    second = _source_record(raw_sources[1], skill, WRITER_FILE, path)
    judge_source = _source_record(payload["judge_source"], skill, JUDGE_FILE, path)
    pair_source = _source_record(payload["pair_source"], skill, PAIR_FILE, path)
    return EditorialMethod(hooks, writer.strip(), rules, pair_rules.strip(), (first, second), template, judge_source,
                           pair_template, pair_source, exaggeration.strip())
