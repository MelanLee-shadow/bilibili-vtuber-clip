"""bcut's rate limit is waited out across the host, not turned into a failed clip (the channel's request (/U304);
11-23: eleven clips at once got 412 at task/result and 「bcut task failed」, and seven stopped at step 8)."""

from __future__ import annotations

import io
import json
import urllib.error

import pytest

from scripts import free_asr_client as fac

RESULT = json.dumps({"utterances": [{"start_time": 0, "end_time": 900, "transcript": "好的"}]})


class Clock:
    def __init__(self):
        self.t = 1_000_000.0
        self.slept: list[float] = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(round(s, 1))
        self.t += s


@pytest.fixture
def bcut(tmp_path, monkeypatch):
    """A scripted bcut: `script[path]` is a list of answers given in turn (an int is an HTTP error code)."""
    clock = Clock()
    monkeypatch.setattr(fac, "_now", clock.now, raising=False)
    monkeypatch.setattr(fac, "_sleep", clock.sleep, raising=False)
    monkeypatch.setattr(fac.time, "sleep", clock.sleep)          # nothing in the client sleeps for real
    monkeypatch.setattr(fac, "COOLDOWN_FILE", tmp_path / "cooldown.json", raising=False)
    monkeypatch.setattr("random.uniform", lambda a, b: 0.0)
    script: dict[str, list] = {}
    asked: list[str] = []

    def request_json(url, **_kw):
        path = url.split("rubick-interface/")[1].split("?")[0]
        asked.append(path)
        answers = script.get(path) or [{"code": 0, "data": {}}]
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(url, answer, "x", {}, io.BytesIO(b"<!DOCTYPE html>"))
        if isinstance(answer, tuple):               # (HTTP code, Retry-After header)
            raise urllib.error.HTTPError(url, answer[0], "x", {"Retry-After": answer[1]}, io.BytesIO(b"<!DOCTYPE html>"))
        return answer

    monkeypatch.setattr(fac, "_request_json", request_json)
    monkeypatch.setattr(fac, "_request", lambda *a, **k: (b"", {"Etag": '"e"'}))
    script.update({
        "resource/create": [{"code": 0, "data": {"per_size": 10, "upload_urls": ["u"], "in_boss_key": "k",
                                                  "resource_id": "r", "upload_id": "i"}}],
        "resource/create/complete": [{"code": 0, "data": {"download_url": "d"}}],
        "task": [{"code": 0, "data": {"task_id": "t"}}],
        "task/result": [{"code": 0, "data": {"state": 4, "result": RESULT}}],
    })
    return clock, script, asked


def _run():
    return fac.transcribe_bcut(b"audio", poll_interval=0.0, log=lambda *_: None)


def test_a_412_run_at_task_result_is_waited_out_with_a_growing_cooldown(bcut):
    clock, script, _asked = bcut
    script["task/result"] = [412] * 5 + [{"code": 0, "data": {"state": 4, "result": RESULT}}]
    assert _run()["utterances"][0]["transcript"] == "好的"
    assert clock.slept == [15.0, 30.0, 60.0, 120.0, 240.0]


def test_a_task_bcut_reports_failed_is_submitted_again(bcut):
    _clock, script, asked = bcut
    script["task/result"] = [{"code": 0, "data": {"state": 3, "remark": ""}},
                             {"code": 0, "data": {"state": 4, "result": RESULT}}]
    assert _run()["utterances"]
    assert asked.count("task") == 2 and asked.count("resource/create") == 2


def test_a_throttled_answer_makes_every_caller_on_the_host_wait_before_asking(bcut):
    clock, _script, asked = bcut
    fac._note_throttled("HTTP 429 seen by another clip")
    _run()
    assert clock.slept[0] == 15.0 and asked[0] == "resource/create"
    clock.slept.clear()
    _run()                      # the cooldown has passed and an answer came: nobody waits now
    assert clock.slept == []


def test_throttling_beyond_the_budget_raises_and_other_errors_are_not_retried(bcut, monkeypatch):
    clock, script, _asked = bcut
    monkeypatch.setattr(fac, "RATE_LIMIT_BUDGET_S", 400.0)
    script["task/result"] = [429]
    with pytest.raises(fac.AsrThrottled):
        _run()
    assert sum(clock.slept) <= 400.0
    clock.slept.clear()
    fac.COOLDOWN_FILE.unlink()
    script["task/result"] = [400]
    with pytest.raises(fac.AsrError, match="HTTP 400"):
        _run()
    assert clock.slept == []


def test_task_failures_stop_after_the_task_tries(bcut):
    _clock, script, asked = bcut
    script["task/result"] = [{"code": 0, "data": {"state": 3, "remark": "bad audio"}}]
    with pytest.raises(fac.AsrError, match="bcut task failed: bad audio"):
        _run()
    assert asked.count("task") == fac.BCUT_TASK_TRIES


def _jianying_answers(monkeypatch):
    answer = {"utterances": [{"start_time": 1000, "end_time": 2000, "transcript": "示例转写"}]}
    monkeypatch.setitem(fac.PROVIDERS, "jianying", lambda sound, **_kw: dict(answer))


def test_a_throttled_bcut_does_not_hold_a_call_that_has_a_time_limit_from_the_next_recogniser(bcut, monkeypatch):
    clock, script, _asked = bcut
    _jianying_answers(monkeypatch)
    script["task/result"] = [412]                       # bcut says "too many" every time it is asked
    result = fac.transcribe(b"audio", "auto", poll_interval=0.0, log=lambda *_: None, budget_s=120.0)
    assert result["provider"] == "jianying"
    assert clock.t - 1_000_000.0 <= 120.0               # the waits that would not fit were not slept at all
    assert not fac._until.get()                         # the limit does not leak into the next call


def test_a_call_that_has_a_time_limit_and_no_answer_in_it_says_so(bcut, monkeypatch):
    _clock, script, _asked = bcut
    monkeypatch.setitem(fac.PROVIDERS, "jianying", lambda sound, **_kw: (_ for _ in ()).throw(fac.AsrError("down")))
    script["task/result"] = [412]
    with pytest.raises(fac.AsrBudgetExhausted):
        fac.transcribe(b"audio", "auto", poll_interval=0.0, log=lambda *_: None, budget_s=60.0)
    fac.COOLDOWN_FILE.unlink()
    script["task/result"] = [400]                       # a refusal that has nothing to do with time stays a plain failure
    with pytest.raises(fac.AsrError) as plain:
        fac.transcribe(b"audio", "auto", poll_interval=0.0, log=lambda *_: None, budget_s=60.0)
    assert not isinstance(plain.value, fac.AsrBudgetExhausted)


def test_without_a_time_limit_a_throttled_bcut_is_still_waited_out(bcut, monkeypatch):
    clock, script, _asked = bcut
    _jianying_answers(monkeypatch)
    script["task/result"] = [412] * 5 + [{"code": 0, "data": {"state": 4, "result": RESULT}}]
    assert fac.transcribe(b"audio", "auto", poll_interval=0.0, log=lambda *_: None)["provider"] == "bcut"
    assert sum(clock.slept) == 465.0


def test_the_public_audio_check_gives_each_recogniser_its_own_time_and_moves_on(bcut, monkeypatch, tmp_path):
    """11-30: a throttled bcut kept one part of a duplicate check busy for the whole 900 s round (waits of up to 300 s,
    each request allowed 1500 s of them) while jianying, the next recogniser, was never asked."""
    import subprocess
    import datetime as dt
    import src.autoslice.external_duplicate_check as module
    from src.autoslice.timely_term_crawler import CachedResponse

    clock, script, _asked = bcut
    _jianying_answers(monkeypatch)
    script["task/result"] = [412]
    now = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)

    class Api:
        def __init__(self):
            self.now = now

        def audio_url(self, bvid, cid):
            return "https://a.bilivideo.com/audio.m4s"

    monkeypatch.setattr(module.BoundedHttpClient, "fetch", lambda *a, **k: CachedResponse(b"audio", "audio/mp4", now))
    monkeypatch.setattr(module.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess([], 0, stdout=b"mp3"))
    cues, receipt = module.PublicAudioASR(work_dir=tmp_path).transcribe(Api(), "BV1000000001", 98765)
    assert receipt["status"] == "TRANSCRIBED" and receipt["provider"] == "jianying" and len(cues) == 1
    assert clock.t - 1_000_000.0 <= 240.0, clock.t - 1_000_000.0    # two recognisers, 120 s each at most


# ---- 12-06: a throttle is waited out or moved past, never turned into a failed duplicate check ----

def _http(code, retry_after=None):
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    return urllib.error.HTTPError("https://jy.example/x", code, "x", headers, io.BytesIO(b"too many"))


def _jianying_script(monkeypatch, *answers):
    """jianying answers in turn: an exception is raised, anything else is the answer; the calls are counted."""
    calls = []
    todo = list(answers)

    def jianying(sound, **_kw):
        calls.append(1)
        answer = todo.pop(0) if len(todo) > 1 else todo[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)
    monkeypatch.setitem(fac.PROVIDERS, "jianying", jianying)
    return calls


JY_OK = {"utterances": [{"start_time": 1000, "end_time": 2000, "transcript": "示例转写"}]}


def _limited(**kw):
    return fac.transcribe(b"audio", "auto", poll_interval=0.0, log=lambda *_: None, budget_s=120.0, **kw)


def test_the_cooldown_is_the_retry_after_the_provider_gave_in_seconds_or_as_a_date(bcut):
    import email.utils
    clock, script, _asked = bcut
    script["task/result"] = [(429, "40"), {"code": 0, "data": {"state": 4, "result": RESULT}}]
    assert _run()["utterances"]
    assert clock.slept == [40.0]                        # the doubling table would have said 15
    clock.slept.clear()
    script["task/result"] = [(412, email.utils.formatdate(clock.t + 90, usegmt=True)),
                             {"code": 0, "data": {"state": 4, "result": RESULT}}]
    assert _run()["utterances"]
    assert clock.slept == [90.0]
    clock.slept.clear()
    script["task/result"] = [(429, "soon"), {"code": 0, "data": {"state": 4, "result": RESULT}}]
    fac.COOLDOWN_FILE.unlink()
    assert _run()["utterances"] and clock.slept == [15.0]   # no usable Retry-After: the table


def test_a_throttled_provider_is_left_at_once_for_the_next_one_and_the_cooldown_is_kept(bcut, monkeypatch):
    clock, script, _asked = bcut
    calls = _jianying_script(monkeypatch, JY_OK)
    script["task/result"] = [(429, "200")]
    result = _limited(wait_budget_s=300.0)
    assert result["provider"] == "jianying" and len(calls) == 1
    assert clock.slept == [] and result["waited_s"] == 0.0     # old code slept 15+30+60 s inside bcut first
    assert 195 < fac._cooldown_left("bcut") <= 200            # the other callers on the host will wait it out


def test_when_every_provider_is_throttled_the_call_waits_for_the_earliest_cooldown_and_asks_that_one_again(bcut, monkeypatch):
    clock, script, _asked = bcut
    calls = _jianying_script(monkeypatch, _http(429, "10"), JY_OK)
    script["task/result"] = [(429, "200")]
    result = _limited(wait_budget_s=300.0)
    assert result["provider"] == "jianying" and len(calls) == 2
    assert clock.slept == [10.0] and result["waited_s"] == 10.0
    assert [e.split(":")[0] for e in result["failed_over"]] == ["bcut", "jianying"]


def test_witness_bcut_cooling_for_299_s_and_jianying_429_no_longer_ends_the_call(bcut, monkeypatch):
    """12-06 run.log of 537130: bcut: time limit of this call used up (a wait of 299s did not fit); jianying: HTTP 429."""
    clock, _script, asked = bcut
    fac._note_throttled("another clip", "bcut", 299.0)
    calls = _jianying_script(monkeypatch, _http(429), JY_OK)
    result = _limited(wait_budget_s=fac.COOLDOWN_MAX_S)
    assert result["provider"] == "jianying" and len(calls) == 2 and asked == []
    assert 15.0 <= clock.slept[0] <= 18.0                      # jianying's own cooldown (the table's first step)


def test_a_single_provider_asked_again_only_after_its_own_cooldown_and_a_hard_failure_is_not_asked_again(bcut, monkeypatch):
    clock, script, _asked = bcut
    calls = _jianying_script(monkeypatch, fac.AsrError("jianying down"))
    script["task/result"] = [(429, "20"), {"code": 0, "data": {"state": 4, "result": RESULT}}]
    result = _limited(wait_budget_s=300.0)
    assert result["provider"] == "bcut" and len(calls) == 1 and clock.slept == [20.0]


def test_only_when_the_wait_does_not_fit_the_limit_the_call_gives_up_and_says_it_is_a_time_limit(bcut, monkeypatch):
    clock, script, _asked = bcut
    calls = _jianying_script(monkeypatch, _http(429, "600"))
    script["task/result"] = [(429, "600")]
    with pytest.raises(fac.AsrBudgetExhausted, match="all providers failed"):
        _limited(wait_budget_s=300.0)
    assert clock.slept == [] and len(calls) == 1               # it did not sleep for a wait it would not use
    assert fac.AsrBudgetExhausted.__mro__[1] is fac.AsrError


def test_the_passes_through_the_chain_are_bounded(bcut, monkeypatch):
    clock, script, _asked = bcut
    calls = _jianying_script(monkeypatch, _http(429, "5"))
    script["task/result"] = [(429, "5")]
    with pytest.raises(fac.AsrBudgetExhausted):
        _limited(wait_budget_s=10_000.0)
    assert len(calls) == fac.ROUNDS_MAX and len(clock.slept) == fac.ROUNDS_MAX - 1


def test_a_provider_cooling_down_because_of_another_clip_is_not_asked(bcut, monkeypatch):
    clock, _script, asked = bcut
    calls = _jianying_script(monkeypatch, JY_OK)
    fac._note_throttled("another clip's 429", "jianying", 50.0)
    fac._note_throttled("another clip's 412", "bcut", 20.0)
    result = _limited(wait_budget_s=300.0)
    assert result["provider"] == "bcut" and len(calls) == 0 and clock.slept == [20.0]


def test_capcut_local_signing_replaces_retired_third_party_sign_server(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path

    src = Path(fac.__file__).read_text(encoding="utf-8")
    assert "bkfeng" not in src
    assert "ulikecam.com" not in src
    url = "https://editor-api-sg.capcutapi.com/lv/v1/common_task/new?aid=359289"
    expected = hashlib.md5(b"9e2c|ask/new|3|8.7.0|1700000000|12345678901234567890|11ac").hexdigest()
    assert fac._capcut_sign(url, "8.7.0", "1700000000", "12345678901234567890", "3") == expected
    dev_a, dev_b = fac._new_capcut_device(), fac._new_capcut_device()
    assert len(dev_a["tdid"]) == 20 and dev_a["tdid"].isdigit() and dev_a["tdid"] != dev_b["tdid"]

    clock = Clock()
    monkeypatch.setattr(fac, "_now", clock.now, raising=False)
    monkeypatch.setattr(fac, "_sleep", clock.sleep, raising=False)
    monkeypatch.setattr(fac, "COOLDOWN_FILE", tmp_path / "cooldown.json", raising=False)
    seen_urls: list[str] = []
    poll_count = 0

    def fake_request_json(u, *, data=None, method="GET", headers=None, timeout=120.0):
        nonlocal poll_count
        seen_urls.append(u)
        if "/lv/v1/upload_sign?" in u:
            assert headers and "sign" in headers and headers.get("appid") == fac.CAPCUT_AID
            return {"ret": "0", "data": {
                "access_key_id": "ak", "secret_access_key": "sk", "session_token": "tok",
                "domain": "vod.capcut.example", "space_name": "cc-space",
            }}
        if "Action=ApplyUploadInner" in u:
            assert headers and headers.get("Authorization", "").startswith("AWS4-HMAC-SHA256 ")
            return {"Result": {"InnerUploadAddress": {"UploadNodes": [{
                "UploadHost": "up.capcut.example", "SessionKey": "skey",
                "StoreInfos": [{"StoreUri": "tos/obj1", "Auth": "up-auth", "UploadID": "uid1"}],
            }]}}}
        if "Action=CommitUploadInner" in u:
            return {"Result": {"Results": [{"Vid": "v001", "VideoMeta": {"Md5": "abc123"}}]}}
        if "/lv/v1/common_task/new?" in u:
            assert headers and "appid" not in headers
            body = json.loads((data or b"{}").decode("utf-8"))
            assert body["tasks"][0]["req_key"] == "cc_audio_subtitle_asr"
            assert body["tasks"][0]["task_version"] == "v3"
            return {"ret": "0", "data": {"bind_id": "B1", "tasks": [{"id": "job1", "token": "t1", "bind_id": "B1"}]}}
        if "/lv/v1/common_task/query?" in u:
            poll_count += 1
            if poll_count == 1:
                return {"ret": "0", "data": {"tasks": [{"id": "job1", "status": "running"}]}}
            payload = json.dumps({"utterances": [{
                "text": "你好世界", "start_time": 120, "end_time": 980,
                "words": [{"text": "你好", "start_time": 120, "end_time": 500},
                          {"text": "世界", "start_time": 520, "end_time": 980}],
            }]})
            return {"ret": "0", "data": {"tasks": [{"id": "job1", "status": "succeeded", "payload": payload}]}}
        raise AssertionError(f"unexpected URL: {u}")

    raw_uploads: list[tuple[str, bytes]] = []

    def fake_request(u, *, data=None, method="GET", headers=None, timeout=120.0):
        raw_uploads.append((u, data or b""))
        return b"{}", {}

    monkeypatch.setattr(fac, "_request_json", fake_request_json)
    monkeypatch.setattr(fac, "_request", fake_request)
    out = fac.transcribe_jianying(b"synthetic", poll_interval=0.25, log=lambda *_: None)
    assert out == {
        "utterances": [{
            "start_time": 120, "end_time": 980, "transcript": "你好世界",
            "words": [{"label": "你好", "start_time": 120, "end_time": 500},
                      {"label": "世界", "start_time": 520, "end_time": 980}],
        }]
    }
    assert len(raw_uploads) == 2 and "phase=transfer" in raw_uploads[0][0] and "phase=finish" in raw_uploads[1][0]
    assert clock.slept == [0.2]


def test_capcut_upstream_drift_checker_detects_clean_and_protocol_bump():
    import hashlib

    files = {
        "app/capcut/device.py": '"aid": "359289", "appvr": "8.7.0", "pf": "3"\n',
        "app/capcut/signing.py": 'VOD_REGION = "sdwdmwlll"\nreturn hashlib.md5(f"9e2c|{path[-7:]}|{pf}|{appvr}|{device_time}|{tdid}|11ac".encode()).hexdigest()\n',
        "app/capcut/api.py": "# api\n",
        "app/capcut/stt.py": '{"biz": "cc_pc_text_recognize", "key_version": "v5"}\n',
        "app/capcut/stt_common.py": 'BASE_URL = "https://editor-api-sg.capcutapi.com"\n"req_key": "cc_audio_subtitle_asr", "task_version": "v3"\n',
    }
    pinned = dict(fac.CAPCUT_TRACKED_FILES)
    fake_tracked = {k: hashlib.sha256(v.encode("utf-8")).hexdigest() for k, v in files.items()}
    assert set(fake_tracked) == set(pinned)

    def make_fetcher(overrides: dict[str, str]):
        merged = {**files, **overrides}

        def fetch(url: str) -> bytes:
            if "api.github.com/repos/" in url:
                return json.dumps([{"sha": "deadbeef"}]).encode("utf-8")
            rel = url.split("/deadbeef/", 1)[1]
            return merged[rel].encode("utf-8")
        return fetch

    monkeypatch_orig = dict(fac.CAPCUT_TRACKED_FILES)
    try:
        fac.CAPCUT_TRACKED_FILES.clear()
        fac.CAPCUT_TRACKED_FILES.update(fake_tracked)
        clean = fac.check_capcut_upstream(fetch=make_fetcher({}))
        assert clean["status"] == "UP_TO_DATE" and clean["protocol_diffs"] == {}
        bumped = fac.check_capcut_upstream(fetch=make_fetcher({
            "app/capcut/device.py": '"aid": "359289", "appvr": "9.1.0", "pf": "3"\n',
        }))
        assert bumped["status"] == "PROTOCOL_CHANGED"
        assert bumped["protocol_diffs"] == {"appvr": {"local": "8.7.0", "upstream": "9.1.0"}}
    finally:
        fac.CAPCUT_TRACKED_FILES.clear()
        fac.CAPCUT_TRACKED_FILES.update(monkeypatch_orig)
