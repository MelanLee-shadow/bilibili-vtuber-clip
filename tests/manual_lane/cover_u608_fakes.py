"""Focused, offline cover-layout fakes shared by the manual-lane tests."""

import json
import re
from pathlib import Path


def fake_cover(remote, rd, rows=None, calls=None, body=None, extra=None):
    """What cover_candidates.py leaves on OCI3: its result file, each rendered candidate (png + jpg) and its raw judge
    response.  Default: screenshot (face too small, vetoed), cutout and ai_sticker (both eligible); one image edit each.
    `body` is the run's script: it names the job file (cover/job-<routes>.json) whose routes the tool builds and the
    result file (result-<routes>.json) it writes.  `extra[route]` adds fields to that route's row (a measured face ...)."""
    from fakes import _JPEG, cover_verdict

    if rows is None:
        rows = [("screenshot", cover_verdict(face=(1380, 470, 1600, 650))), ("cutout", cover_verdict()),
                ("ai_sticker", cover_verdict())]
    # the real tool builds only the routes of the job it was started with (job-<routes>.json "routes")
    body = body or getattr(remote._running, "body", None)
    found = re.search(r"cover/(job-[^ ]+\.json)", body or "")
    job_name = found.group(1) if found else "job.json"
    job = remote.files.get(f"{rd}/cover/{job_name}")
    job_data = json.loads(job.decode()) if job else {}
    routes = job_data.get("routes")
    result_name = job_data.get("result", "result.json")
    template_id = job_data.get("layout_target") or "top-two"
    templates = json.loads((Path(__file__).resolve().parents[2] / "assets/lidousha/cover_layout_templates.json").read_text())["templates"]
    template = next((item for item in templates if item["template_id"] == template_id), {"text": "top"})
    if routes:
        rows = [(name, verdict) for name, verdict in rows if name in routes]
    out = []
    for name, verdict in rows:
        face = verdict.get("face") or [0, 0, 1, 1]
        # the real tool measures the guest's face too (TASK-20): the default guest is as large as the host
        guest = [max(0, face[0] - 1000), face[1], max(1, face[2] - 1000), face[3]]
        out.append({"id": name, "route": name, "status": "RENDERED", "note": name, "main_emote": None,
                    "guest_face_measured": guest if "雾深Girimi" in verdict["people"]["present"] else None,
                    "punch_font_size": 180, "render": {"measured_lines": [{"x": 300, "y": 40, "w": 600, "h": 180}],
                                                       "layout": template["text"], "composition": "peers_equal", "template_id": template_id},
                    "cover_layout": {"template_id": template_id, "fallback": None, "skipped": []},
                    "verdict": verdict, "answer": json.dumps(verdict, ensure_ascii=False),
                    "generation": ({name: {"model": "gpt-image-2.5", "reported_model": "UNKNOWN", "reused": False}}
                                   if name in ("cutout", "ai_sticker", "ai_scene") else {}), **((extra or {}).get(name) or {})})
        remote.files[f"{rd}/cover/cand/{name}.png"] = b"png-" + name.encode()
        remote.files[f"{rd}/cover/cand/{name}.jpg"] = _JPEG
        remote.files[f"{rd}/cover/cand/{name}.judge.response.json"] = b"{}"
    if calls is None:
        calls = ([{"kind": "image_edit", "candidate": r, "rc": 0, "status": "AI_BACKGROUND_READY",
                   "selected_model": "gpt-image-2.5", "attempted_models": ["gpt-image-2.5"], "reported_model": "UNKNOWN"}
                  for r in ("cutout", "ai_sticker") if r in [name for name, _ in rows]]
                 + [{"kind": "vision", "candidate": name, "model": "gpt-6.1-sol", "rc": 0} for name, _ in rows])
    remote.files[f"{rd}/cover/cand/{result_name}"] = json.dumps({"rows": out, "calls": calls}, ensure_ascii=False).encode()



def fake_layout_mend(prompt_text):
    raw = prompt_text.split("和标题一起写的封面文字：", 1)[1].split("\n", 1)[0]
    lines = [part.strip()[:4] for part in raw.split(" / ") if part.strip()]
    if "封面语义行数 2" in prompt_text and len(lines) == 1:
        lines = [lines[0][:1], lines[0][1:] or lines[0][:1]]
    rows = [{"text": line, "punch": i == len(lines) - 1} for i, line in enumerate(lines)]
    if len(rows) == 1 and len(rows[0]["text"]) > 1:
        part = rows[0]["text"]
        rows = [{"text": part[:1], "punch": True}, {"text": part[1:], "punch": True}]
    return json.dumps({"cover_lines": lines, "column_rows": rows}, ensure_ascii=False)


def stub_cover_scripts(stubs: Path, monkeypatch) -> None:
    """The fake host never runs the title-cover skill's scripts, so the step ships stubs (the skill is not in every
    checkout); the composition's text capacity, which step 6 measures locally while the title is written, still uses
    the real renderer where one is installed."""
    from src.autoslice import cover_layout_rotation
    from src.autoslice.manual_lane import cover_layout_feedback, step6_cover

    real = step6_cover.layout().cover_skill_scripts / "render_cover.py"     # not COVER_RENDERER: a second call sees the stub
    if real.is_file():
        monkeypatch.setattr(cover_layout_feedback, "_renderer", lambda styled=False: cover_layout_feedback._load_renderer(
            str(real), str(step6_cover.COVER_STYLES) if styled else None))
    stubs.mkdir(parents=True, exist_ok=True)
    for name in ("COVER_RENDERER", "COVER_REDRAW"):
        stub = stubs / f"{name}.py"
        stub.write_text(f"# stub\nLAYOUT_SCHEMA = {cover_layout_rotation.SCHEMA!r}\nACTUAL_LAYOUT_SCHEMA = 'cover-actual-layout.v1'\n", encoding="utf-8")  # the fake host never runs it
        monkeypatch.setattr(step6_cover, name, stub)
