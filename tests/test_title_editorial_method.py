"""The title editorial method : the projection a channel's title step reads is built from its skill
directory -- SKILL.md (section 三, 「题封成对」, 八.3), references/writer-prompt.md (the writer body, the single
definition of how a title and its cover text are written), the fact judge's and the pair judge's templates."""

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import title_skill_pin

from src.autoslice import title_editorial_method, title_policy
from src.autoslice.manual_lane import title_writer

REPO = Path(__file__).resolve().parents[1]
SKILL_TEXT = ("## 三、找钩子\n落点一组\n## 四、标题\n写法\n## 五、封面\n封面正文\n\n### 题封成对\n\n- 成对规则\n\n## 六、画面\n"
              "3. **意思**：事实与修辞\n\n   **判官守则**：守则正文\n")
WRITER_TEXT = "# 写手提示词\n说明\n\n---\n# 写题封\n怎么写\n\n## 封面字\n封面怎么写\n\n## 输出\n只输出 JSON\n"
JUDGE_FILE_TEXT = "# 判官模板\n\n---\n@@RULES@@\n@@SUBTITLE@@\n"
PAIR_FILE_TEXT = "# 成对判官模板\n\n---\n@@PAIR_RULES@@\n@@TITLE@@\n@@COVER@@\n"
CHANNELS = ("lidousha", "huali", "sumi", "sumire")


def _skill(root: Path, *, skill=SKILL_TEXT, writer=WRITER_TEXT, judge=JUDGE_FILE_TEXT, pair=PAIR_FILE_TEXT) -> Path:
    (root / "references").mkdir(parents=True, exist_ok=True)
    for name, text in (("SKILL.md", skill), ("references/writer-prompt.md", writer),
                       ("references/judge-prompt.md", judge), ("references/pair-judge-prompt.md", pair)):
        if text is None:
            (root / name).unlink(missing_ok=True)
        else:
            (root / name).write_text(text, encoding="utf-8")
    return root


def _build(skill: Path, output: Path, *extra: str):
    return subprocess.run([sys.executable, str(REPO / "scripts/build_title_editorial_method.py"), "--skill-root", str(skill),
                           "--output", str(output), *extra], cwd=REPO, capture_output=True, text=True)


def _render(method) -> str:
    return title_writer.writer_prompt(subtitles="1\n00:00:00,000 --> 00:00:02,000\n测试字幕\n", writer=method.writer,
                                      gates=title_policy.gate_section(), owner_pairs="", inputs="## 本流水线的输入\n名单",
                                      history="", mainline="")


def test_the_writer_prompt_carries_the_writer_body_and_ends_with_its_output_section():
    method = title_editorial_method.load_title_editorial_method()
    prompt = _render(method)
    assert title_editorial_method.writer_rules(method) in prompt
    assert prompt.rstrip().endswith(title_editorial_method.writer_output(method).rstrip())
    assert prompt.index(title_policy.GATE_HEADING) > prompt.index(title_editorial_method.writer_rules(method))
    assert all(source.sha256 not in prompt for source in method.sources)      # the receipt records them, not the prompt


@pytest.mark.parametrize("channel", [*CHANNELS, "_template"])
def test_every_channel_and_the_template_render_a_writer_prompt(channel, tmp_path, monkeypatch):
    """Each channel has its own writer body; the public template's is built from docs/oss here."""
    if channel == "_template":
        oss = REPO / "docs/oss/assets/_template/title_method"
        method = title_editorial_method.extract_title_editorial_method(oss if oss.is_dir() else REPO / "assets/_template/title_method")
        assert "李豆沙" not in method.writer and "kmx" not in method.writer
    else:
        if not (REPO / "profiles" / channel).is_dir():
            pytest.skip(f"频道 {channel} 不在这棵树里（公开快照只带默认频道和模板）")
        monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", REPO / "assets" / channel / "title_editorial_method.json")
        method = title_editorial_method.load_title_editorial_method()
    prompt = _render(method)
    assert prompt.startswith(title_writer.SUBTITLES_HEAD) and "\n## 封面字" in prompt and "json" in prompt.split("## 输出")[-1].lower()


def test_a_new_skill_reaches_the_projection_with_its_sources(tmp_path, monkeypatch):
    skill = _skill(tmp_path / "new-skill", writer=WRITER_TEXT.replace("怎么写", "全新写法成员"))
    outputs = [tmp_path / "projection.json", tmp_path / "projection-again.json"]
    for output in outputs:
        assert _build(skill, output).returncode == 0
    assert outputs[0].read_bytes() == outputs[1].read_bytes()
    payload = json.loads(outputs[0].read_text(encoding="utf-8"))
    assert "全新写法成员" in payload["writer"] and payload["writer"].startswith("# 写题封")
    assert payload["hooks"] == "## 三、找钩子\n落点一组" and payload["pair_rules"] == "- 成对规则"
    def digest(rel):
        return hashlib.sha256((skill / rel).read_bytes()).hexdigest()
    assert payload["sources"] == [
        {"name": "new-skill/SKILL.md", "path": "SKILL.md", "sha256": digest("SKILL.md")},
        {"name": "new-skill/references/writer-prompt.md", "path": "references/writer-prompt.md",
         "sha256": digest("references/writer-prompt.md")}]
    assert payload["judge_template"] == "@@RULES@@\n@@SUBTITLE@@"
    assert payload["pair_template"] == "@@PAIR_RULES@@\n@@TITLE@@\n@@COVER@@"
    assert payload["pair_source"]["sha256"] == digest("references/pair-judge-prompt.md")
    assert str(tmp_path) not in outputs[0].read_text(encoding="utf-8")
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", outputs[0])
    assert "全新写法成员" in _render(title_editorial_method.load_title_editorial_method())
    mixed = dict(payload, judge_source=dict(payload["judge_source"], name="other/references/judge-prompt.md"))
    outputs[1].write_text(json.dumps(mixed, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", outputs[1])
    with pytest.raises(title_editorial_method.AuthorityError, match="invalid source record"):   # one method, one directory
        title_editorial_method.load_title_editorial_method()


@pytest.mark.parametrize("contents", [None, "not json", "{}", '{"writer":"x","judge_rules":"x","sources":[]}'])
def test_required_projection_missing_or_malformed_fails_closed(tmp_path, monkeypatch, contents):
    path = tmp_path / "projection.json"
    if contents is not None:
        path.write_text(contents, encoding="utf-8")
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", path)
    with pytest.raises(title_editorial_method.AuthorityError, match="title editorial method"):
        title_editorial_method.load_title_editorial_method()


@pytest.mark.parametrize("field,value", [("sources", "bad-sha"), ("writer", "# 没有输出段\n## 封面字\n"),
                                         ("examples", "旧示范")])
def test_projection_rejects_a_bad_record(tmp_path, monkeypatch, field, value):
    payload = json.loads(title_editorial_method.TITLE_EDITORIAL_METHOD.read_text(encoding="utf-8"))
    if field == "sources":
        payload["sources"][0]["sha256"] = value
    else:
        payload[field] = value
    path = tmp_path / "projection.json"
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(title_editorial_method, "TITLE_EDITORIAL_METHOD", path)
    with pytest.raises(title_editorial_method.AuthorityError, match="title editorial method malformed"):
        title_editorial_method.load_title_editorial_method()


@pytest.mark.parametrize("broken,named", [
    ({"skill": None}, "unreadable"),
    ({"writer": None}, "writer-prompt.md"),
    ({"writer": "# 写手\n\n---\n# 写题封\n没有封面字和输出段\n"}, "writer-prompt.md"),
    ({"judge": JUDGE_FILE_TEXT.replace("@@RULES@@", "")}, "judge-prompt.md"),
    ({"judge": "# 模板\n没有分隔线\n@@RULES@@\n"}, "judge-prompt.md"),
    ({"pair": "# 模板\n\n---\n@@TITLE@@\n"}, "pair-judge-prompt.md"),
    ({"pair": None}, "pair-judge-prompt.md"),
    ({"skill": SKILL_TEXT.replace("### 题封成对", "### 别的")}, "section marker"),
])
def test_the_builder_refuses_an_incomplete_skill(tmp_path, broken, named):
    skill = _skill(tmp_path / "skill", **broken)
    run = _build(skill, tmp_path / "out.json")
    assert run.returncode != 0 and named in run.stderr and not (tmp_path / "out.json").exists()


def test_the_writer_body_has_its_cover_section_and_output_section():
    method = title_editorial_method.load_title_editorial_method()
    assert title_editorial_method.cover_text(method).startswith(title_editorial_method.WRITER_COVER_HEADING)
    assert title_editorial_method.writer_output(method).startswith("## 输出\n")
    assert "## 输出" not in title_editorial_method.writer_rules(method)


def test_the_deployed_projection_matches_the_pinned_skill_it_was_built_from():
    """The projection is what every machine reads, and the deploy installs the skill by the commit config/title_skill_source.json
    pins (materialised by tests/title_skill_pin.py): a projection built from any other text would disagree with the skill
    installed on the media host."""
    root = title_skill_pin.require_skill_root()
    method = title_editorial_method.load_title_editorial_method()
    recorded = {s.path: s.sha256 for s in (*method.sources, method.judge_source, method.pair_source)}
    pinned = {path: hashlib.sha256((root / path).read_bytes()).hexdigest() for path in recorded}
    assert recorded == pinned, (
        "config/title_skill_source.json 与投影不是同一版技能：重新生成投影（会一并改钉子）"
        f"（skill commit and projection differ: rebuild: python3 scripts/build_title_editorial_method.py --skill-root "
        f"{title_skill_pin.toolkit_root() / title_skill_pin.SKILL_DIR})")


def _git_skill(tmp_path):
    repo = tmp_path / "toolkit"
    skill = _skill(repo / "skills/lidousha-title-cover")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-q", "-m", "skill"], check=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    pin = tmp_path / "pin.json"
    pin.write_text(json.dumps({"_doc": "kept", "agent_toolkit_commit": "0" * 40}) + "\n", encoding="utf-8")
    return skill, pin, head


def _build_with_pin(skill, pin, output):
    return subprocess.run([sys.executable, str(REPO / "scripts/build_title_editorial_method.py"), "--skill-root",
                           str(skill), "--output", str(output), "--pin", str(pin)],
                          cwd=REPO, capture_output=True, text=True)


def test_building_the_projection_moves_the_pin_to_the_skill_commit(tmp_path):
    skill, pin, head = _git_skill(tmp_path)
    assert _build_with_pin(skill, pin, tmp_path / "out.json").returncode == 0
    assert json.loads(pin.read_text(encoding="utf-8")) == {"_doc": "kept", "agent_toolkit_commit": head}


def test_uncommitted_skill_text_cannot_become_the_pinned_projection(tmp_path):
    skill, pin, _ = _git_skill(tmp_path)
    (skill / "SKILL.md").write_text((skill / "SKILL.md").read_text(encoding="utf-8") + "未提交\n", encoding="utf-8")
    done = _build_with_pin(skill, pin, tmp_path / "out.json")
    assert done.returncode != 0 and "commit the skill" in done.stderr
    assert not (tmp_path / "out.json").exists()
    assert json.loads(pin.read_text(encoding="utf-8"))["agent_toolkit_commit"] == "0" * 40


def test_the_projection_carries_section_three_where_the_method_has_one(tmp_path):
    """Section 三 is how the landings of a clip are found; the reading carries it.  A method without that section has
    none, and loads."""
    with_hooks = title_editorial_method.extract_title_editorial_method(_skill(tmp_path / "skill"))
    assert with_hooks.hooks == "## 三、找钩子\n落点一组" and title_editorial_method.projection_data(with_hooks)["hooks"] == with_hooks.hooks
    without = title_editorial_method.extract_title_editorial_method(
        _skill(tmp_path / "skill", skill=SKILL_TEXT.replace("## 三、找钩子\n落点一组\n", "")))
    assert without.hooks == ""


def test_the_pair_rules_are_the_skills_pair_section():
    for channel in CHANNELS:
        if not (REPO / "profiles" / channel).is_dir():
            continue
        root = REPO / "assets" / channel
        skill = (title_skill_pin.require_skill_root() if channel == "lidousha" else root / "title_method") / "SKILL.md"
        section = skill.read_text(encoding="utf-8").split("### 题封成对", 1)[1].split("\n## 六、", 1)[0]
        assert json.loads((root / "title_editorial_method.json").read_text(encoding="utf-8"))["pair_rules"] == section.strip(), channel


def _assert_matches_lidousha_ssot(candidate: dict, authority: dict, *, label: str) -> None:
    """The structure every channel shares with the default channel: the fact judge's answer shape and rule text, the
    pair judge's answer shape and rule text, the writer body's sections up to the channel's own words, and the
    exaggeration items.  Each channel's writer body is its own."""
    import re
    from src.autoslice.manual_lane import title_authority

    def last_json(template):
        return json.loads([ln for ln in template.splitlines() if ln.startswith("{")][-1])
    cand_j_json, auth_j_json = last_json(candidate["judge_template"]), last_json(authority["judge_template"])
    assert cand_j_json == auth_j_json, label
    sample_pass = {k: ("PASS" if k.endswith("_overall") else "none" if k.endswith("_hit_rule") else []) for k in cand_j_json}
    verdict = title_authority.judge_verdict(sample_pass)
    assert verdict["overall"] == "PASS" and verdict["cover"] == {"overall": "PASS", "hit_rule": "none", "fail_reasons": []}, label
    assert candidate["judge_rules"] == authority["judge_rules"], label
    def slots(template):
        return set(re.findall(r"@@[A-Z0-9_]+@@", template))
    assert slots(candidate["judge_template"]) == slots(authority["judge_template"]), label
    assert last_json(candidate["pair_template"]) == last_json(authority["pair_template"]), label
    assert slots(candidate["pair_template"]) == slots(authority["pair_template"]), label
    assert candidate["pair_rules"] == authority["pair_rules"], label
    assert "单核换话写足" in candidate["pair_rules"] and "禁封闭指认泄底" in candidate["pair_rules"], label
    assert bool(candidate.get("hooks")) == bool(authority.get("hooks")) is True, label
    def headings(text):
        return [ln.split("：")[0] for ln in text.splitlines() if ln.startswith("## ")]
    assert headings(candidate["writer"]) == headings(authority["writer"]), label
    def exag_h(text):
        return re.findall(r"^\d+\.\s+\*\*[^*]+\*\*", text, re.M)
    assert exag_h(candidate.get("exaggeration", "")) == exag_h(authority.get("exaggeration", "")), label


def _template_projection() -> dict:
    oss_dir = REPO / "docs/oss/assets/_template/title_method"
    tmpl_dir = oss_dir if oss_dir.is_dir() else REPO / "assets/_template/title_method"
    assert "V4.6.11" in (tmpl_dir / "SKILL.md").read_text(encoding="utf-8").splitlines()[0]
    return title_editorial_method.projection_data(title_editorial_method.extract_title_editorial_method(tmpl_dir))


def test_public_template_and_subchannels_match_lidousha_title_method_ssot():
    authority = json.loads((REPO / "assets/lidousha/title_editorial_method.json").read_text(encoding="utf-8"))
    tmpl_proj = _template_projection()
    tmpl_dump = json.dumps(tmpl_proj, ensure_ascii=False)
    assert "kmx" not in tmpl_dump and "李豆沙" not in tmpl_dump
    _assert_matches_lidousha_ssot(tmpl_proj, authority, label="_template")
    for channel in ("sumi", "huali", "sumire"):
        if (REPO / "profiles" / channel).is_dir():
            deployed = json.loads((REPO / "assets" / channel / "title_editorial_method.json").read_text(encoding="utf-8"))
            rebuilt = title_editorial_method.projection_data(
                title_editorial_method.extract_title_editorial_method(REPO / "assets" / channel / "title_method"))
            assert deployed == rebuilt, channel
            _assert_matches_lidousha_ssot(deployed, authority, label=channel)


def test_ssot_guard_fails_immediately_when_lidousha_advances_ahead_of_template():
    authority = json.loads((REPO / "assets/lidousha/title_editorial_method.json").read_text(encoding="utf-8"))
    tmpl_proj = _template_projection()
    for mutated in (
        {**authority, "pair_rules": authority["pair_rules"] + "\n- 新增成对底线"},
        {**authority, "judge_template": authority["judge_template"].replace("modality_shifted", "modality_shifted|new_redline")},
        {**authority, "pair_template": authority["pair_template"].replace('"order_ok":true', '"order_ok":true,"new":true')},
        {**authority, "writer": authority["writer"].replace("\n## 输出\n", "\n## 新的一节\nx\n\n## 输出\n")},
    ):
        with pytest.raises(AssertionError):
            _assert_matches_lidousha_ssot(tmpl_proj, mutated, label="_template")
