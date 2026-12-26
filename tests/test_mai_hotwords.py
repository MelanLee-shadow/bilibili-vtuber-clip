"""The channel's MAI hot words: the shape of the list, the request that carries it, and the identity of a stored result.

Locks (each test names the one it holds):
  SHAPE     what may be on the list (docs/pipeline/40-subtitle-text.md); a word that breaks a rule, or an edit that was not
            re-measured (measured_phrases_sha256), turns the suite red.
  REQUEST   with a list the definition carries phraseList.phrases, without one it is the one it always was.
  IDENTITY  a stored MAI result is reused only for the same audio, model and list; a result without the field had none.
  ENTRY     both remote tools load the channel's list and hand the same list to the request and to the identity.
  EXPLICIT  nobody can leave the list out: every function on the way takes it as a required argument ("no list" is ()).
"""

import hashlib
import importlib.util
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice import mai_hotwords, mai_transcription
from src.autoslice.mai_hotwords import MaiHotwordsError, hotwords_sha256

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "assets/lidousha/mai_hotwords.v1.json"
DOCUMENT = json.loads(TABLE.read_text(encoding="utf-8"))
PHRASES = DOCUMENT["phrases"]
OTHER = ["李豆沙", "礼墨"]
MAX_PHRASES = 80
_HAN, _LATIN = "[一-鿿]", "[A-Za-z]"
_GLUED = re.compile(f"{_HAN}{{2,}}{_LATIN}{{2,}}|{_LATIN}{{2,}}{_HAN}{{2,}}")


def _load(name):
    path = ROOT / "assets/manual_lane/remote" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"mai_hotwords_test_{name}", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def violations(word):
    """Why `word` may not be on the list (empty: it may)."""
    found = []
    if "_" in word or re.search(r"\d", word):
        found.append("underscore or digit")
    if _GLUED.search(word):
        found.append("Chinese glued to Latin letters")
    if not re.search(_HAN, word) and len(re.sub("[^A-Za-z]", "", word)) < 4:
        found.append("pure Latin word under four letters")
    return found


# ----- SHAPE ---------------------------------------------------------------------------------------------------------
def test_shape_the_table_is_the_measured_one_within_the_size_cap_without_duplicates():
    assert len(PHRASES) == len(set(PHRASES)) and 0 < len(PHRASES) <= MAX_PHRASES
    assert hotwords_sha256(PHRASES) == DOCUMENT["measured_phrases_sha256"], "the list changed without being re-measured"


def test_shape_every_phrase_obeys_the_admission_rules():
    assert {word: violations(word) for word in PHRASES if violations(word)} == {}


def test_shape_the_rules_reject_what_the_report_named():
    glued = ["东爱璃Lovely", "礼墨Sumi", "李豆沙_Channel"]
    assert all(violations(word) for word in glued)
    assert violations("ABC") and violations("v2") and not violations("大N老师") and not violations("Ave Mujica")


def test_shape_never_is_disjoint_from_phrases_and_every_entry_has_a_known_reason():
    never = DOCUMENT["never"]
    assert set(never) and not set(never) & set(PHRASES)
    assert set(never.values()) <= {"daily_homophone", "glued_account_name"}
    assert {w for w, why in never.items() if why == "glued_account_name"} == {w for w in never if violations(w)}


def test_shape_the_channel_profile_serves_exactly_the_files_phrases(monkeypatch):
    monkeypatch.delenv("AUTOSLICE_PROFILE", raising=False)
    assert mai_hotwords.channel_hotwords(ROOT) == tuple(PHRASES)
    monkeypatch.setenv("AUTOSLICE_PROFILE", "huali")      # a channel whose profile registers no list sends none
    assert mai_hotwords.channel_hotwords(ROOT) == ()


@pytest.mark.parametrize("text", [None, "not json", "[]", "{}",
                                  '{"phrases": [], "never": {}, "measured_phrases_sha256": "x"}',
                                  '{"phrases": ["a", 3], "never": {}, "measured_phrases_sha256": "x"}',
                                  '{"phrases": ["a"], "never": {}, "measured_phrases_sha256": "x", "extra": 1}'])
def test_shape_a_file_that_cannot_be_read_or_is_ill_formed_is_an_error_not_an_empty_list(tmp_path, text):
    path = tmp_path / "list.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    with pytest.raises(MaiHotwordsError):
        mai_hotwords.read_hotwords_file(path)
    profile = SimpleNamespace(asset_files={mai_hotwords.HOTWORDS_ASSET_KEY: path}, asset_file=lambda key: path)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(mai_hotwords, "load_channel_profile", lambda root: profile)
        with pytest.raises(MaiHotwordsError):
            mai_hotwords.channel_hotwords(tmp_path)


def test_identity_is_one_hash_of_the_ordered_list_and_none_for_no_list():
    assert hotwords_sha256(()) is None and hotwords_sha256([]) is None
    canonical = json.dumps(PHRASES, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    assert hotwords_sha256(PHRASES) == hashlib.sha256(canonical).hexdigest()
    assert hotwords_sha256(OTHER) != hotwords_sha256(OTHER[::-1]) != hotwords_sha256(PHRASES)


# ----- REQUEST -------------------------------------------------------------------------------------------------------
def test_request_definition_has_phraselist_only_with_hotwords():
    plain = mai_transcription.mai_definition(())
    assert "phraseList" not in plain
    with_list = mai_transcription.mai_definition(PHRASES)
    assert with_list["phraseList"] == {"phrases": PHRASES}
    assert {key: value for key, value in with_list.items() if key != "phraseList"} == plain


@pytest.fixture
def wire(monkeypatch):
    """The real request and parser run; the network and the credential are fakes.  `wire.bodies` holds each request body."""
    env = {"AZURE_ENDPOINT": "https://example.cognitiveservices.azure.com", "AZURE_API_KEY": "fixture-key"}
    monkeypatch.setattr(mai_transcription, "_runtime_environment", lambda environment=None: env)
    payload = {"durationMilliseconds": 1000, "phrases": [{"text": "ab", "offsetMilliseconds": 0, "durationMilliseconds": 500,
               "words": [{"text": "a", "offsetMilliseconds": 0, "durationMilliseconds": 250},
                         {"text": "b", "offsetMilliseconds": 250, "durationMilliseconds": 250}]}]}
    bodies = []

    class Opener:
        def open(self, request, timeout):
            bodies.append(request.data)
            return SimpleNamespace(getcode=lambda: 200, read=lambda: json.dumps(payload).encode(), close=lambda: None)

    monkeypatch.setattr(urllib.request, "build_opener", lambda *args: Opener())
    return SimpleNamespace(bodies=bodies)


def sent_definition(body):
    return json.loads(body.split(b'name="definition"\r\n\r\n', 1)[1].split(b"\r\n--", 1)[0])


@pytest.mark.parametrize("call", [lambda **kw: mai_transcription.transcribe_mai(b"audio", duration_ms=1000, **kw),
                                  lambda **kw: mai_transcription.transcribe_mai_evidence(b"audio", duration_ms=1000, **kw)])
def test_request_both_entry_points_send_the_list_and_without_one_send_the_old_definition(wire, call):
    call(hotwords=PHRASES)
    call(hotwords=())
    with_list, without = (sent_definition(body) for body in wire.bodies)
    assert with_list["phraseList"]["phrases"] == PHRASES and with_list == mai_transcription.mai_definition(PHRASES)
    assert without == {"enhancedMode": {"enabled": True, "model": mai_transcription.MAI_MODEL,
                                        "modelOptions": {"transcribeStyle": "verbatim", "timestamps": "word"}},
                       "diarization": {"enabled": True}, "profanityFilterMode": "None"}


# ----- IDENTITY: whole clip (witness_asr.py) -------------------------------------------------------------------------
@pytest.fixture
def whole(tmp_path):
    asr = _load("witness_asr")
    audio = tmp_path / "audio.mp3"
    audio.write_bytes(b"x")
    calls = []

    def call(_audio, _duration):
        calls.append(1)
        return {"segments": [{"start_ms": 0, "end_ms": 10, "text": "a", "speaker": None}], "http_status": 200}

    def run(hotwords=(), name="mai"):
        return asr.record(name, call, audio, tmp_path, 1000, "same-audio", hotwords)

    return SimpleNamespace(run=run, calls=calls, path=tmp_path / "mai.json")


def test_identity_whole_clip_reuses_the_same_list_and_not_another(whole):
    whole.run(PHRASES)
    whole.run(PHRASES)
    assert len(whole.calls) == 1
    whole.run(OTHER)
    assert len(whole.calls) == 2, "a result heard with another list was reused"
    whole.run(OTHER)
    whole.run(())
    assert len(whole.calls) == 3, "a result heard with a list was reused for none"
    whole.run(())
    whole.run(PHRASES)
    assert len(whole.calls) == 4, "a result heard with none was reused for a list"


def test_identity_whole_clip_records_the_list_it_was_heard_with(whole):
    whole.run(PHRASES)
    assert json.loads(whole.path.read_text(encoding="utf-8"))["hotwords_sha256"] == hotwords_sha256(PHRASES)
    whole.run(())
    assert json.loads(whole.path.read_text(encoding="utf-8"))["hotwords_sha256"] is None


def test_identity_whole_clip_old_result_without_the_field_means_no_list(whole):
    old = {"status": "OK", "segments": [], "segment_count": 1, "input_sha256": "same-audio",
           "model": mai_transcription.MAI_MODEL}
    whole.path.write_text(json.dumps(old), encoding="utf-8")
    whole.run(())
    assert whole.calls == [], "an old result was not reused for a channel without a list"
    whole.run(PHRASES)
    assert len(whole.calls) == 1, "an old result was reused for a channel with a list"


def test_identity_whole_clip_moss_ignores_the_list(whole):
    whole.run((), "moss")
    whole.run(PHRASES, "moss")
    assert len(whole.calls) == 1
    assert json.loads((whole.path.parent / "moss.json").read_text(encoding="utf-8"))["hotwords_sha256"] is None


def test_identity_whole_clip_stored_hash_is_the_hash_of_the_list_on_the_wire(wire, whole):
    asr = _load("witness_asr")
    audio = whole.path.parent / "wire.mp3"
    audio.write_bytes(b"x")
    result = asr.record("mai", asr.provider_call("mai", PHRASES), audio, whole.path.parent, 1000, "sha", PHRASES)
    assert result["status"] == "OK"
    assert hotwords_sha256(sent_definition(wire.bodies[0])["phraseList"]["phrases"]) == result["hotwords_sha256"]


# ----- IDENTITY: windows (witness_windows.py) ------------------------------------------------------------------------
@pytest.fixture
def windows(tmp_path, monkeypatch):
    module = _load("witness_windows")
    monkeypatch.setenv(module.REPO_ENV, str(ROOT))
    audio = tmp_path / "w.mp3"
    audio.write_bytes(b"abc")
    (tmp_path / "cache").mkdir()
    calls = []

    def call(name, mp3, duration_ms, hotwords):
        calls.append((name, hotwords))
        return {"status": "OK", "segments": [], "elapsed_s": 0, "billed": {}, "model": None, "response_sha256": None,
                "diagnostics": []}

    monkeypatch.setattr(module, "call", call)

    def run(hotwords=(), name="mai", reuse_only=False):
        return module.run_one({"win": "w1", "audio": [0.0, 1.0], "mp3": str(audio)}, name, Path("cut.mp4"), tmp_path, reuse_only, hotwords)

    return SimpleNamespace(run=run, calls=calls, module=module, cache=tmp_path / "cache", digest=hashlib.sha256(b"abc").hexdigest())


def test_identity_windows_reuse_the_same_list_and_not_another(windows):
    assert windows.run(PHRASES)["reused"] is False and windows.run(PHRASES)["reused"] is True
    assert windows.run(OTHER)["reused"] is False, "a window heard with another list was reused"
    assert windows.run(())["reused"] is False, "a window heard with a list was reused for none"
    assert windows.run(())["reused"] is True and len(windows.calls) == 3
    assert [hotwords for _, hotwords in windows.calls] == [PHRASES, OTHER, ()]
    assert len(list(windows.cache.glob("*.json"))) == 3, "a result heard with another list was deleted or overwritten"


def test_identity_windows_record_the_list_and_old_files_mean_no_list(windows):
    record = windows.run(PHRASES)
    stored = json.loads(next(windows.cache.glob(f"*{hotwords_sha256(PHRASES)}*")).read_text(encoding="utf-8"))
    assert record["hotwords_sha256"] == stored["hotwords_sha256"] == hotwords_sha256(PHRASES)
    old = windows.cache / f"mai-{mai_transcription.MAI_MODEL}-{windows.digest}.json"   # the name and content before lists
    old.write_text(json.dumps({"status": "OK", "segments": []}), encoding="utf-8")
    assert windows.run((), reuse_only=True)["reused"] is True
    assert windows.run(OTHER, reuse_only=True)["status"] == "MISSING"


def test_identity_windows_moss_ignores_the_list(windows):
    windows.run((), "moss")
    assert windows.run(PHRASES, "moss")["reused"] is True and len(windows.calls) == 1
    assert windows.run(PHRASES, "moss")["hotwords_sha256"] is None


# ----- ENTRY: the tools hand the channel's list to the request and to the identity -------------------------------------
def test_entry_whole_clip_tool_passes_the_channel_list_to_the_call_and_the_record(tmp_path, monkeypatch):
    asr = _load("witness_asr")
    monkeypatch.setenv(asr.REPO_ENV, str(ROOT))
    seen = {}
    monkeypatch.setattr(asr.subprocess, "run", lambda *a, **k: (tmp_path / "out" / "audio.mp3").write_bytes(b"x"))
    monkeypatch.setattr(asr, "provider_call", lambda name, hotwords: seen.setdefault("call", (name, hotwords)))
    monkeypatch.setattr(asr, "record", lambda name, call, audio, outdir, ms, sha, hotwords: seen.setdefault("record", hotwords) and {})
    (tmp_path / "out").mkdir()
    asr.main(["witness_asr.py", str(tmp_path / "cut.mp4"), str(tmp_path / "out"), "1000", "mai"])
    assert seen["call"] == ("mai", tuple(PHRASES)) and seen["record"] == tuple(PHRASES)


def test_entry_window_tool_passes_the_channel_list_to_every_job(tmp_path, monkeypatch):
    module = _load("witness_windows")
    monkeypatch.setenv(module.REPO_ENV, str(ROOT))
    given = []
    monkeypatch.setattr(module, "_cut_window", lambda win, cut, audio_dir: win)
    monkeypatch.setattr(module, "run_one", lambda win, name, cut, out, reuse_only, hotwords: given.append(hotwords) or
                        {"status": "OK", "excerpt_ms": 1, "audio_sha256": "x"})
    windows_file = tmp_path / "windows.json"
    windows_file.write_text(json.dumps([{"win": "w1", "audio": [0, 1]}, {"win": "w2", "audio": [1, 2]}]), encoding="utf-8")
    module.main(["witness_windows.py", str(windows_file), "cut.mp4", str(tmp_path / "o"), "mai,moss"])
    assert given == [tuple(PHRASES)] * 4


# ----- ONE RULE for which provider takes the list; EXPLICIT ----------------------------------------------------------
def test_one_rule_only_mai_takes_the_list_and_always_takes_it_even_empty():
    assert mai_hotwords.hotword_kwargs("mai", PHRASES) == {"hotwords": tuple(PHRASES)}
    assert mai_hotwords.hotword_kwargs("mai", ()) == {"hotwords": ()}
    assert mai_hotwords.hotword_kwargs("moss", PHRASES) == {} and mai_hotwords.hotword_kwargs("moss", ()) == {}
    assert mai_hotwords.hotwords_identity("mai", PHRASES) == hotwords_sha256(PHRASES)
    assert mai_hotwords.hotwords_identity("mai", ()) is None and mai_hotwords.hotwords_identity("moss", PHRASES) is None


def test_one_rule_serves_both_tools_the_same_way(monkeypatch, tmp_path):
    from src.autoslice import moss_transcription
    seen = []
    meta = {"status": "OK", "segments": [], "native_segments": [], "raw_response": {}}
    monkeypatch.setattr(mai_transcription, "transcribe_mai", lambda audio, **kw: seen.append(("asr", "mai", kw)) or ("", meta))
    monkeypatch.setattr(moss_transcription, "transcribe_moss_evidence", lambda audio, **kw: seen.append(("asr", "moss", kw)) or meta)
    asr = _load("witness_asr")
    for name in ("mai", "moss"):
        for hotwords in ((), PHRASES):
            asr.provider_call(name, hotwords)(tmp_path / "a.mp3", 1000)
    win = _load("witness_windows")
    monkeypatch.setenv(win.REPO_ENV, str(ROOT))
    monkeypatch.setattr(win, "_provider_fn", lambda name: lambda audio, **kw: seen.append(("win", name, kw)) or meta)
    for name in ("mai", "moss"):
        for hotwords in ((), PHRASES):
            win.call(name, tmp_path / "a.mp3", 1000, hotwords)
    mai_kw = [kw for _, name, kw in seen if name == "mai"]
    moss_kw = [kw for _, name, kw in seen if name == "moss"]
    assert mai_kw == [{"duration_ms": 1000, "hotwords": ()}, {"duration_ms": 1000, "hotwords": tuple(PHRASES)}] * 2
    assert moss_kw == [{"duration_ms": 1000}] * 4


def test_explicit_nothing_defaults_to_no_list(tmp_path):
    asr, win = _load("witness_asr"), _load("witness_windows")
    audio = tmp_path / "a.mp3"
    calls = [lambda: mai_transcription.mai_definition(),
             lambda: mai_transcription.transcribe_mai(b"a"),
             lambda: mai_transcription.transcribe_mai_evidence(b"a"),
             lambda: mai_transcription._fetch_payload(b"a"),
             lambda: asr.provider_call("mai"),
             lambda: asr.record("mai", None, audio, tmp_path, 1000, "sha"),
             lambda: win.call("mai", audio, 1000),
             lambda: win.run_one({"win": "w", "audio": [0, 1]}, "mai", audio, tmp_path, False)]
    for call in calls:
        with pytest.raises(TypeError, match="hotwords"):
            call()


def test_windows_tool_reads_the_list_without_importing_the_mai_client():
    code = ("import os, sys; sys.path.insert(0, os.environ['MANUAL_LANE_REMOTE_REPO']); import importlib.util as u;"
            "s = u.spec_from_file_location('w', os.environ['MANUAL_LANE_REMOTE_REPO'] + '/assets/manual_lane/remote/witness_windows.py');"
            "m = u.module_from_spec(s); s.loader.exec_module(m);"
            "hw = m._mai_hotwords().channel_hotwords(__import__('pathlib').Path(os.environ['MANUAL_LANE_REMOTE_REPO']));"
            "print(len(hw), 'src.autoslice.mai_transcription' in sys.modules)")
    done = subprocess.run([sys.executable, "-I", "-B", "-c", code], capture_output=True, text=True, check=False,
                          env={"MANUAL_LANE_REMOTE_REPO": str(ROOT), "PATH": ""})
    assert done.returncode == 0, done.stderr
    assert done.stdout.split() == [str(len(PHRASES)), "False"]
