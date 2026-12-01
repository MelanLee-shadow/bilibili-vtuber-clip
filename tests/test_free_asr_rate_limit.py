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
