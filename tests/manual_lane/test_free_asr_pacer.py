"""频道的要求（(频道主）): the free ASR providers are paced by one
rule (assets/manual_lane/remote/free_asr_paced.py), with the pacing read from the profile's manual_lane.json.

A fake clock and sleep stand in for time: every call's start time is recorded, so the tests assert how many calls a
provider gets and how far apart they are.
"""

from __future__ import annotations

import importlib.util
import json
from itertools import pairwise
from pathlib import Path

import pytest

from src.autoslice.manual_lane import layout as lay
from src.autoslice.manual_lane.step3_subtitles import free_asr_body

TOOL = Path(__file__).resolve().parents[2] / "assets" / "manual_lane" / "remote" / "free_asr_paced.py"
spec = importlib.util.spec_from_file_location("free_asr_paced", TOOL)
fap = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fap)


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _provider(clock: Clock, answers: list):
    """A provider that answers from `answers` in turn (an exception is raised) and records when each call started."""
    starts: list[float] = []

    def call():
        starts.append(clock.now)
        clock.now += 90          # one recognition takes a while
        answer = answers[min(len(starts), len(answers)) - 1]
        if isinstance(answer, Exception):
            raise answer
        return answer
    return call, starts


def _pacer(tmp_path: Path, clock: Clock, *, min_interval_s: float = 60, cooldown_s: float = 900, down_after: int = 4):
    return fap.Pacer(tmp_path / "pace", min_interval_s=min_interval_s, cooldown_s=cooldown_s, down_after=down_after,
                     clock=clock.time, sleep=clock.sleep)


def test_consecutive_429s_are_sent_rate_limit_attempts_times_a_cooldown_apart_then_given_up(tmp_path):
    clock = Clock()
    call, starts = _provider(clock, [RuntimeError("jianying HTTP 429: Too Many Requests")])
    result, status = fap.run_provider("jianying", call, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                                      log=lambda _line: None)
    assert (result, status) == (None, "RATE_LIMITED")
    assert len(starts) == 3                                    # never more than rate_limit_attempts
    assert all(b - a >= 900 for a, b in pairwise(starts))   # each a full cooldown after the last
    # the provider's next call, from any clip, is still held off by the cooldown
    call2, starts2 = _provider(clock, ["ok"])
    assert fap.run_provider("jianying", call2, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                            log=lambda _line: None) == ("ok", "OK")
    assert starts2[0] - starts[-1] >= 900


def test_bcut_code_509_counts_as_a_rate_limit():
    assert fap.rate_limited(RuntimeError("bcut query failed: code -509 请求过于频繁"))
    assert fap.rate_limited(RuntimeError("HTTP Error 429"))
    assert not fap.rate_limited(RuntimeError("HTTP Error 500: upstream"))
    assert not fap.rate_limited(RuntimeError("task 14290 failed"))
    # 11-23: bcut's 412 at task/result, and the client giving up after its own host-wide waiting
    assert fap.rate_limited(RuntimeError("HTTP 412 at https://member.bilibili.com/x/bcut/rubick-interface/task/result"))
    assert fap.rate_limited(type("AsrThrottled", (RuntimeError,), {})("bcut still throttled after 1500s of waiting"))
    assert not fap.rate_limited(RuntimeError("task 14120 failed"))


def test_successful_calls_of_one_provider_are_at_least_the_minimum_interval_apart_across_clips(tmp_path):
    clock = Clock()
    starts_all: list[float] = []
    for _clip in range(3):              # three clips, each with its own pacer object (another process): one state
        call, starts = _provider(clock, ["ok"])
        assert fap.run_provider("bcut", call, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                                log=lambda _line: None) == ("ok", "OK")
        starts_all += starts
    assert all(b - (a + 90) >= 60 for a, b in pairwise(starts_all))   # from the end of one call to the next start
    # another provider is paced on its own: its first call does not wait for bcut
    call, starts = _provider(clock, ["ok"])
    before = clock.now
    fap.run_provider("jianying", call, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                     log=lambda _line: None)
    assert starts[0] == before


def test_other_failures_are_retried_attempts_times_then_failed(tmp_path):
    clock = Clock()
    call, starts = _provider(clock, [RuntimeError("HTTP Error 500: upstream")])
    result, status = fap.run_provider("bcut", call, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                                      log=lambda _line: None)
    assert (result, status) == (None, "FAILED") and len(starts) == 4
    assert all(b - a - 90 >= 60 for a, b in pairwise(starts))   # the minimum interval holds too
    steps = iter(clock.sleeps)
    assert all(step in steps for step in (10, 20, 30))      # the old shell loop's 10/20/30 s steps, in order


def _run(tmp_path, clock, answers, clip="c1"):
    """One clip (its own ASR directory, `clip`) asks jianying through a pacer of its own (another process)."""
    call, starts = _provider(clock, answers)
    pacer = fap.Pacer(tmp_path / "pace", min_interval_s=60, cooldown_s=900, down_after=4, caller=clip,
                      clock=clock.time, sleep=clock.sleep)
    got = fap.run_provider("jianying", call, pacer, attempts=4, rate_limit_attempts=3, log=lambda _line: None)
    return got, starts


# 12-09/12-10: the retired domestic jianying answered every clip with an empty task (the step's note, 1016460 PROCESS.md)
EMPTY = RuntimeError("jianying submit failed: {'ret': '0', 'response': '', 'data': {'id': '', 'model': ''}}")


def test_a_provider_that_failed_in_a_row_for_two_clips_is_down_for_every_clip_until_its_cooldown_passes(tmp_path):
    clock = Clock()
    (got, starts) = _run(tmp_path, clock, [EMPTY], clip="c1")
    assert got == (None, "FAILED") and len(starts) == 4      # the first clip makes its four tries, as before
    (got, starts) = _run(tmp_path, clock, [EMPTY], clip="c2")
    assert got == (None, "PROVIDER_DOWN") and len(starts) == 1     # a second clip's failure: the provider is down
    before = clock.now
    (got, starts) = _run(tmp_path, clock, ["never asked"], clip="c3")
    assert got == (None, "PROVIDER_DOWN") and starts == [] and clock.now == before    # no call, no waiting
    clock.now += 900                                         # the cooldown passed: one call probes it
    (got, starts) = _run(tmp_path, clock, [EMPTY, "ok"], clip="c4")
    assert got == (None, "PROVIDER_DOWN") and len(starts) == 1     # the probe failed: down again at once
    (got, starts) = _run(tmp_path, clock, ["never asked"], clip="c5")
    assert got == (None, "PROVIDER_DOWN") and starts == []
    clock.now += 900
    assert _run(tmp_path, clock, ["ok"], clip="c6")[0] == ("ok", "OK")       # it answers again
    (got, starts) = _run(tmp_path, clock, [EMPTY], clip="c7")      # and a failure after an answer starts the count afresh
    assert got == (None, "FAILED") and len(starts) == 4


def test_one_clip_whose_own_audio_always_fails_never_marks_the_provider_down(tmp_path):
    clock = Clock()
    for _round in range(3):          # three rounds: the clip fails on its own, the stop stays the clip's (STUCK_AFTER counts it)
        (got, starts) = _run(tmp_path, clock, [EMPTY], clip="bad")
        assert got == (None, "FAILED") and len(starts) == 4
        clock.now += 1800
    assert _run(tmp_path, clock, ["ok"], clip="other")[0] == ("ok", "OK")


def test_the_failures_in_a_row_are_counted_over_all_clips(tmp_path):
    clock = Clock()
    dead = RuntimeError("HTTP Error 500: upstream")

    def pacer(root, clip):
        return fap.Pacer(root, min_interval_s=60, cooldown_s=900, down_after=4, caller=clip, clock=clock.time,
                         sleep=clock.sleep)
    for clip in "abcd":               # four clips (four pacer objects, other processes), one failed answer each
        call, _starts = _provider(clock, [dead])
        assert pacer(tmp_path / "pace", clip).call("jianying", call)[1] is dead
    call, starts = _provider(clock, ["ok"])
    result, error = pacer(tmp_path / "pace", "e").call("jianying", call)
    assert result is None and isinstance(error, fap.ProviderDown) and starts == []
    # an answer between failures breaks the run: three failures, an answer, three failures is not down
    for clip, answer in zip("abcdefg", [dead, dead, dead, "ok", dead, dead, dead]):
        call, _starts = _provider(clock, [answer])
        pacer(tmp_path / "other", clip).call("bcut", call)
    call, starts = _provider(clock, ["ok"])
    assert pacer(tmp_path / "other", "h").call("bcut", call) == ("ok", None) and len(starts) == 1


def test_rate_limits_never_mark_a_provider_down_they_are_waited_out(tmp_path):
    clock = Clock()
    limited = RuntimeError("jianying HTTP 429: Too Many Requests")
    for clip in ("c1", "c2", "c3"):
        assert _run(tmp_path, clock, [limited], clip=clip)[0] == (None, "RATE_LIMITED")
    (got, starts) = _run(tmp_path, clock, ["ok"], clip="c4")
    assert got == ("ok", "OK") and len(starts) == 1          # U152: the next clip waits the cooldown out and asks


def test_rate_limits_between_failures_neither_count_nor_break_the_run(tmp_path):
    # 12-10: the retired jianying answered some clips with an empty task and others with 429
    clock = Clock()
    limited = RuntimeError("HTTP Error 429: Too Many Requests")
    assert _run(tmp_path, clock, [EMPTY, EMPTY, limited, EMPTY, EMPTY], clip="c1")[0] == (None, "FAILED")
    (got, starts) = _run(tmp_path, clock, [EMPTY], clip="c2")
    assert got == (None, "PROVIDER_DOWN") and len(starts) == 1


def test_a_rate_limit_then_an_answer_is_ok(tmp_path):
    clock = Clock()
    call, starts = _provider(clock, [RuntimeError("HTTP 429"), "ok"])
    assert fap.run_provider("jianying", call, _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
                            log=lambda _line: None) == ("ok", "OK")
    assert len(starts) == 2 and starts[1] - starts[0] >= 900


def test_the_step_sends_the_profile_pacing_and_waits_long_enough_for_the_cooldowns():
    from src.autoslice.manual_lane.lane_rules import resolve_asr_plan

    pace = lay.layout().free_asr
    body, timeout = free_asr_body("/r/c")
    assert (f"{pace.min_interval_s:g} {pace.rate_limit_cooldown_s:g} {pace.attempts} {pace.rate_limit_attempts} "
            + " ".join(resolve_asr_plan().step3_pair)) in body
    assert lay.layout().free_asr_state_dir in body
    assert timeout >= pace.rate_limit_attempts * pace.rate_limit_cooldown_s
    # conservative defaults (U152): at least a minute between calls, a long cooldown, few rate-limited tries
    assert pace.min_interval_s >= 60 and pace.rate_limit_cooldown_s >= 600 and pace.rate_limit_attempts <= 3


def test_layout_values_come_from_the_profile_and_the_environment_overrides_them(tmp_path):
    env = {"MANUAL_LANE_FREE_ASR_MIN_INTERVAL_S": "120", "MANUAL_LANE_WORK_ROOT": "/w", "MANUAL_LANE_ROOM_ID": "1"}
    got = lay.load_layout(env, path=lay.REPO_ROOT / "profiles" / "lidousha" / "manual_lane.json")
    assert got.free_asr.min_interval_s == 120 and got.work_root == "/w"
    assert got.session_root("2026-10-24") == "/w/2026-10-24"   # a session's directory is derived, never a default
    broken = tmp_path / "manual_lane.json"
    broken.write_text('{"schema": "manual-lane.runtime-layout.v1"}', encoding="utf-8")
    with pytest.raises(lay.LayoutError, match="work_root is not set"):
        lay.load_layout({"MANUAL_LANE_ROOM_ID": "1"}, path=broken)
    with pytest.raises(lay.LayoutError, match="remote_user is not set"):
        lay.load_layout({"MANUAL_LANE_ROOM_ID": "1", "MANUAL_LANE_REMOTE_HOST": "oci3"}, path=broken)


def test_search_mcp_url_is_optional_in_the_profile_and_overridden_by_the_environment(tmp_path):
    profile = lay.REPO_ROOT / "profiles" / "lidousha" / "manual_lane.json"
    doc = json.loads(profile.read_text(encoding="utf-8"))
    env = {"MANUAL_LANE_ROOM_ID": "1"}
    assert lay.load_layout(env, path=profile).search_mcp_url == doc["search_mcp_url"] != ""
    assert lay.load_layout({**env, "MANUAL_LANE_SEARCH_MCP_URL": "http://o.test/mcp"}, path=profile).search_mcp_url == \
        "http://o.test/mcp"
    bare = tmp_path / "manual_lane.json"                       # another channel's profile without the key
    bare.write_text(json.dumps({k: v for k, v in doc.items() if k != "search_mcp_url"}), encoding="utf-8")
    got = lay.load_layout(env, path=bare)
    assert got.search_mcp_url == "" and got.work_root == doc["work_root"] and got.remote_host == doc["remote_host"]


def test_shared_assets_are_derived_from_work_root_not_a_dated_task_directory():
    profile = lay.REPO_ROOT / "profiles" / "lidousha" / "manual_lane.json"
    got = lay.load_layout({"MANUAL_LANE_ROOM_ID": "1"}, path=profile)
    assert got.intro_dir == f"{got.work_root}/assets/intro"
    bundled = json.loads(profile.read_text(encoding="utf-8")).get("cover_font")
    expected_rel = bundled or lay.COVER_FONT_FILE
    assert got.cover_font == f"{got.remote_repo}/{expected_rel}"
    assert (lay.REPO_ROOT / expected_rel).is_file()
    for path in (got.intro_dir, got.cover_font):
        assert "supercut" not in path and not any(part[:2] == "20" and part[2:4].isdigit() for part in path.split("/"))
    moved = lay.load_layout({"MANUAL_LANE_ROOM_ID": "1", "MANUAL_LANE_WORK_ROOT": "/w"}, path=profile)
    assert (moved.intro_dir, moved.cover_font) == ("/w/assets/intro", got.cover_font)
    pinned = lay.load_layout({"MANUAL_LANE_ROOM_ID": "1", "MANUAL_LANE_INTRO_DIR": "/i", "MANUAL_LANE_COVER_FONT": "/f.ttf"},
                             path=profile)
    assert (pinned.intro_dir, pinned.cover_font) == ("/i", "/f.ttf")


def test_fallback_chain_switches_to_jianying_on_bcut_412_and_skips_cooling_primary(tmp_path):
    clock = Clock()
    bcut_call, bcut_starts = _provider(clock, [RuntimeError("HTTP 412 at rubick-interface/task/result")])
    jy_doc = {"utterances": [{"start_time": 0, "end_time": 1200, "transcript": "剪映兜底成功"}], "provider": "jianying"}
    jy_call, jy_starts = _provider(clock, [jy_doc, jy_doc])
    calls = {"bcut": bcut_call, "jianying": jy_call}
    pacer = _pacer(tmp_path, clock)
    res1, chosen1, st1 = fap.run_fallback_chain(
        ["bcut", "jianying"], lambda p: calls[p], pacer, attempts=4, rate_limit_attempts=3, log=lambda _l: None
    )
    assert (res1, chosen1, st1) == (jy_doc, "jianying", "OK")
    assert len(bcut_starts) == 1 and len(jy_starts) == 1 and clock.sleeps == []
    # Next segment while bcut is still in its 900s rate-limit window skips bcut immediately and paces jianying
    res2, chosen2, st2 = fap.run_fallback_chain(
        ["bcut", "jianying"], lambda p: calls[p], _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
        log=lambda _l: None,
    )
    assert (res2, chosen2, st2) == (jy_doc, "jianying", "OK")
    assert len(bcut_starts) == 1 and len(jy_starts) == 2
    assert clock.sleeps == [60.0]


def test_fallback_chain_waits_out_cooldown_when_both_providers_are_throttled(tmp_path):
    clock = Clock()
    bcut_call, bcut_starts = _provider(clock, [RuntimeError("HTTP 412"), RuntimeError("HTTP 412"), RuntimeError("HTTP 412")])
    jy_call, jy_starts = _provider(clock, [RuntimeError("HTTP 429"), {"utterances": [], "provider": "jianying"}])
    calls = {"bcut": bcut_call, "jianying": jy_call}
    res, chosen, st = fap.run_fallback_chain(
        ["bcut", "jianying"], lambda p: calls[p], _pacer(tmp_path, clock), attempts=4, rate_limit_attempts=3,
        log=lambda _l: None,
    )
    assert st == "OK" and chosen == "jianying" and res is not None
    assert len(bcut_starts) == 2 and len(jy_starts) == 2
    assert any(s >= 800 for s in clock.sleeps)


def test_discover_and_compilation_asr_bodies_use_bcut_jianying_fallback_chain():
    body, _timeout = free_asr_body("/r/disc", media="/r/disc/audio.mp3", providers=("bcut,jianying",))
    assert "bcut,jianying" in body
    assert "test -s /r/disc/asr/bcut.srt; then echo ASR_OK;" in body
    dm_src = (lay.REPO_ROOT / "src/autoslice/manual_lane/discover_media.py").read_text(encoding="utf-8")
    comp_src = (lay.REPO_ROOT / "src/autoslice/manual_lane/compilation.py").read_text(encoding="utf-8")
    assert "resolve_asr_plan()" in dm_src
    assert "resolve_asr_plan()" in comp_src


def test_capcut_span_clamping_respects_probed_media_ceiling():
    from scripts import free_asr_client as fac

    assert fac._clamp_span_ms(9500, 10200, 10000) == (9500, 10000)
    assert fac._clamp_span_ms(10100, 10300, 10000) == (10000, 10000)
    assert fac._clamp_span_ms(1000, 5000, None) == (1000, 5000)
