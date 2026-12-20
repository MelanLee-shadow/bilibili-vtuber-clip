"""A window's audio is hashed, sent and cached as one complete file (window-audio-race-1219).

Production: witness_windows.py ran the (window, provider) pairs 4 at a time and each pair cut the same
audio/<win>.mp3 with `ffmpeg -y`.  ffmpeg empties the file when it starts, so the other provider's job could hash an
empty file (31 of 1,554 records carried the empty sha e3b0c442...) or hash a whole file that was emptied before it was
sent, and the answer was cached under the empty file's name, to be read back by any other window that met an empty
file.  listen_windows.py cut to the same final name; its windows are heard by one pass at a time (the clip's listening
lock), so there only two overlapping cuts of one window could meet, which is what its test below drives.  What these tests
hold is the cut: whoever reads a window's audio, whichever cut it came from, reads a complete file.  The records and the
cache that a second whole pass would also read are not part of it (the passes of a clip are serialised by that lock).

The fake ffmpeg below does what the real one does at the two moments that matter (`-y` empties the output when it
starts, the audio arrives when it ends) and the events place a second cut between "the first cut finished" and "the first
reader read the file", so the interleaving is forced rather than waited for.  Old code: a provider is handed an empty
file whose hash was taken from a full one.  New code: every cut goes to a name of its own and is renamed onto the final
name, so every reader sees a whole file, and each window is cut once per pass.
"""
import hashlib
import json
import subprocess
import threading
from pathlib import Path

import pytest

from assets.manual_lane.remote import listen_windows as lw, witness_windows as ww
from src.autoslice import window_excerpt
from src.autoslice.mai_transcription import MAI_MODEL
from src.autoslice.moss_transcription import MOSS_MODEL

ROOT = Path(__file__).resolve().parents[2]
EMPTY_SHA = hashlib.sha256(b"").hexdigest()
WAIT = 10        # only a bound against a hung test; the order is made by the events


def audio_of(start):
    return b"\xff\xf3AUDIO:" + f"{start:.3f}".encode()


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Ffmpeg:
    """`subprocess.run` for ffmpeg.  `empty`: output starts (seconds) whose cut comes out with no audio.  `fail`: starts whose
    ffmpeg dies after writing half.  `interleave`: the 2nd cut of the test empties its output after the 1st cut finished and
    writes only after the first provider call has read its file (see `Providers.arrive`)."""

    def __init__(self, *, empty=(), fail=(), interleave=False):
        self.argvs, self.outs, self.empty, self.fail, self.interleave = [], [], set(empty), set(fail), interleave
        self.lock = threading.Lock()
        self.first_cut_done, self.second_emptied, self.first_read = (threading.Event() for _ in range(3))

    def __call__(self, argv, check=False, **_kw):
        assert argv[0] == "ffmpeg", argv
        start = float(argv[argv.index("-ss") + 1])
        out = Path(argv[-1])
        with self.lock:
            self.argvs.append(argv)
            self.outs.append(out)
            nth = len(self.argvs)
        if self.interleave and nth == 2:
            assert self.first_cut_done.wait(WAIT)
        with out.open("wb") as stream:                      # `-y`: the output is empty from here on
            if self.interleave and nth == 2:
                self.second_emptied.set()
                assert self.first_read.wait(WAIT)
            if start in self.fail:
                stream.write(audio_of(start)[:4])
                raise subprocess.CalledProcessError(1, argv)
            if start not in self.empty:
                stream.write(audio_of(start))
        if self.interleave and nth == 1:
            self.first_cut_done.set()


class Providers:
    """What the providers were handed.  The first call to arrive waits (bounded, `wait_s`) for the second cut to have emptied
    the output, which is exactly what the old code allowed between a cut and the read of its file."""

    def __init__(self, ffmpeg, wait_s=WAIT, interleave=True):
        self.ffmpeg, self.wait_s, self.seen, self.lock, self.first = ffmpeg, wait_s, [], threading.Lock(), interleave

    def arrive(self, mp3):
        with self.lock:
            first, self.first = self.first, False
        if first:
            self.ffmpeg.second_emptied.wait(self.wait_s)
        data = Path(mp3).read_bytes()
        self.ffmpeg.first_read.set()
        with self.lock:
            self.seen.append(data)
        return data


@pytest.fixture
def fake_ffmpeg(monkeypatch):
    def install(**kw):
        ffmpeg = Ffmpeg(**kw)
        monkeypatch.setattr(subprocess, "run", ffmpeg)
        return ffmpeg
    return install


# ----- witness_windows.py -------------------------------------------------------------------------------------------
@pytest.fixture
def witness(monkeypatch):
    monkeypatch.setenv(ww.REPO_ENV, str(ROOT))


def provider_fn(providers, name):
    def call(mp3, duration_ms, **_kw):
        data = providers.arrive(mp3)
        billed = {"durationMilliseconds": duration_ms} if name == "mai" else {"usage": {"input_audio_seconds": duration_ms / 1000}}
        return {"status": "OK", "http_status": 200, "raw_response": billed,
                "native_segments": [{"start_ms": 0, "end_ms": 500, "text": data.decode("latin-1")}]}
    return call


@pytest.fixture
def patched_provider(monkeypatch):
    def install(providers):
        monkeypatch.setattr(ww, "_provider_fn", lambda name: provider_fn(providers, name))
    return install


def results(out, label="windows"):
    return json.loads((out / f"result-{label}.json").read_text(encoding="utf-8"))


def assert_whole(records, window_starts):
    """Every record is of its window's whole audio: the key, the text and the file the provider read are the same bytes."""
    assert records
    for rec in records:
        data = audio_of(window_starts[rec["win"]])
        assert rec["status"] == "OK" and rec["audio_sha256"] == sha(data), rec
        assert [s["text"].encode("latin-1") for s in rec["segments"]] == [data], rec


def test_two_providers_of_one_window_hash_and_send_one_complete_file(tmp_path, witness, fake_ffmpeg, patched_provider):
    ffmpeg = fake_ffmpeg(interleave=True)
    providers = Providers(ffmpeg, wait_s=0.5)       # new code never makes the 2nd cut: this wait is then the only wait
    patched_provider(providers)
    out = tmp_path / "out"
    windows_file = tmp_path / "windows.json"
    windows_file.write_text(json.dumps([{"win": "W-1", "audio": [10.0, 13.0]}]), encoding="utf-8")
    assert ww.main(["witness_windows.py", str(windows_file), "cut.mp4", str(out), "mai,moss"]) == 0
    assert providers.seen == [audio_of(10.0)] * 2, "a provider was handed a file that was not the audio that was hashed"
    assert_whole(results(out), {"W-1": 10.0})
    assert len(ffmpeg.argvs) == 1, "the window was cut once per provider"
    assert sorted(p.name for p in (out / "audio").iterdir()) == ["W-1.mp3"], "a temporary cut was left behind"
    assert {p.name for p in (out / "cache").iterdir()} == {
        f"mai-{MAI_MODEL}-{ww._mai_hotwords().hotwords_identity('mai', ww._mai_hotwords().channel_hotwords(ROOT))}-{sha(audio_of(10.0))}.json",
        f"moss-{MOSS_MODEL}-{sha(audio_of(10.0))}.json"}


def test_two_cuts_of_one_window_at_once_never_hand_a_reader_an_emptied_file(tmp_path, witness, fake_ffmpeg, monkeypatch):
    """Two overlapping cuts of W-1 (two calls of main on one OUTDIR).  The providers fail after reading, so nothing is cached:
    the only thing that can differ between old and new code is what the cut handed to the reader."""
    ffmpeg = fake_ffmpeg(interleave=True)
    providers = Providers(ffmpeg)

    def unlucky(name):
        def call(mp3, duration_ms, **_kw):
            providers.arrive(mp3)
            raise RuntimeError("answer not kept")
        return call
    monkeypatch.setattr(ww, "_provider_fn", unlucky)
    out = tmp_path / "out"
    files = []
    for label in ("a", "b"):
        files.append(tmp_path / f"windows-{label}.json")
        files[-1].write_text(json.dumps([{"win": "W-1", "audio": [10.0, 13.0]}]), encoding="utf-8")
    errors = []

    def one(path):
        try:
            ww.main(["witness_windows.py", str(path), "cut.mp4", str(out), "moss"])
        except BaseException as exc:      # noqa: BLE001 - re-raised below, on the test's thread
            errors.append(exc)
    threads = [threading.Thread(target=one, args=(p,)) for p in files]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 3)
    assert not errors, errors
    assert len(ffmpeg.argvs) == 2
    assert providers.seen and set(providers.seen) == {audio_of(10.0)}, "a provider was handed an emptied or partial file"
    for label in ("windows-a", "windows-b"):
        assert [(r["status"], r["audio_sha256"]) for r in results(out, label)] == [("ERROR", sha(audio_of(10.0)))]
    assert sorted(p.name for p in (out / "audio").iterdir()) == ["W-1.mp3"]
    assert not list((out / "cache").iterdir())


def poison(out, name, model, identity=None):
    path = out / "cache" / ("-".join(part for part in (name, model, identity, EMPTY_SHA) if part) + ".json")
    path.write_text(json.dumps({"status": "OK", "segments": [{"start_ms": 0, "end_ms": 9, "text": "STRANGER"}]}), encoding="utf-8")
    return path, path.read_bytes()


def test_an_empty_cut_is_an_error_record_nothing_is_sent_and_an_empty_sha_cache_is_never_read(
        tmp_path, witness, fake_ffmpeg, patched_provider):
    providers = Providers(fake_ffmpeg(empty=[10.0]), interleave=False)
    patched_provider(providers)
    out = tmp_path / "out"
    (out / "cache").mkdir(parents=True)
    mh = ww._mai_hotwords()
    poisoned = [poison(out, "mai", MAI_MODEL, mh.hotwords_identity("mai", mh.channel_hotwords(ROOT))),
                poison(out, "moss", MOSS_MODEL)]
    windows_file = tmp_path / "windows.json"
    windows_file.write_text(json.dumps([{"win": "W-empty", "audio": [10.0, 13.0]}, {"win": "W-ok", "audio": [20.0, 23.0]}]),
                            encoding="utf-8")
    assert ww.main(["witness_windows.py", str(windows_file), "cut.mp4", str(out), "mai,moss"]) == 0
    records = results(out)
    empty = [r for r in records if r["win"] == "W-empty"]
    assert [(r["provider"], r["status"], r["reason_code"], r["audio_sha256"], r["reused"]) for r in empty] == [
        ("mai", "ERROR", "EXCERPT_EMPTY", None, False), ("moss", "ERROR", "EXCERPT_EMPTY", None, False)]
    assert "STRANGER" not in json.dumps(records)
    assert providers.seen == [audio_of(20.0)] * 2, "audio was sent for the window whose cut was empty"
    assert_whole([r for r in records if r["win"] == "W-ok"], {"W-ok": 20.0})
    assert all(path.read_bytes() == content for path, content in poisoned), "an empty-sha cache file was written"
    assert not [p for p in (out / "cache").iterdir() if p.name.endswith(f"{sha(b'')}.json") and p not in {q for q, _ in poisoned}]
    assert sorted(p.name for p in (out / "audio").iterdir()) == ["W-ok.mp3"]


def test_the_witness_record_fields_and_cache_names_are_unchanged_and_a_good_cache_still_hits(
        tmp_path, witness, fake_ffmpeg, patched_provider):
    providers = Providers(fake_ffmpeg(), interleave=False)
    patched_provider(providers)
    out = tmp_path / "out"
    (out / "cache").mkdir(parents=True)
    good = out / "cache" / f"moss-{MOSS_MODEL}-{sha(audio_of(20.0))}.json"
    good.write_text(json.dumps({"status": "OK", "segments": [{"start_ms": 0, "end_ms": 5, "text": "旧的好缓存"}]}), encoding="utf-8")
    windows_file = tmp_path / "windows.json"
    windows_file.write_text(json.dumps([{"win": "W-new", "audio": [10.0, 13.0]}, {"win": "W-old", "audio": [20.0, 23.0]}]),
                            encoding="utf-8")
    ww.main(["witness_windows.py", str(windows_file), "cut.mp4", str(out), "moss"])
    new, old = results(out)
    assert old["reused"] is True and old["segments"][0]["text"] == "旧的好缓存" and providers.seen == [audio_of(10.0)]
    assert set(new) == {"win", "provider", "model", "audio_sha256", "excerpt_ms", "hotwords_sha256", "status", "segments", "elapsed_s",
                        "billed", "response_sha256", "diagnostics", "reused"}
    assert (new["win"], new["provider"], new["audio_sha256"], new["excerpt_ms"], new["hotwords_sha256"]) == (
        "W-new", "moss", sha(audio_of(10.0)), 3000, None)
    assert (out / "cache" / f"moss-{MOSS_MODEL}-{sha(audio_of(10.0))}.json").exists()


# ----- the shared cut -------------------------------------------------------------------------------------------------
def test_the_cut_command_is_the_one_the_cache_keys_were_made_with(tmp_path, fake_ffmpeg):
    ffmpeg = fake_ffmpeg()
    window_excerpt.excerpt({"win": "A", "audio": [1.5, 4.0]}, Path("cut.mp4"), tmp_path)
    window_excerpt.excerpt({"win": "B", "audio": [1.5, 4.0]}, Path("cut.mp4"), tmp_path, tempo=1.25)
    head = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-ss", "1.500", "-t", "2.500", "-i", "cut.mp4", "-vn", "-ac", "1",
            "-ar", "16000"]
    assert [a[:-1] for a in ffmpeg.argvs] == [head + ["-b:a", "64k"], head + ["-af", "atempo=1.25", "-b:a", "64k"]]
    assert [a[-1] for a in ffmpeg.argvs] != [str(tmp_path / "A.mp3"), str(tmp_path / "B.mp3")], "written under the final name"


def test_a_failed_or_empty_cut_leaves_no_temporary_file_and_the_old_final_file_stays(tmp_path, fake_ffmpeg):
    tmp_path = tmp_path / "audio"
    tmp_path.mkdir()
    (tmp_path / "A.mp3").write_bytes(b"older whole file")
    fake_ffmpeg(fail=[1.0], empty=[2.0])
    with pytest.raises(subprocess.CalledProcessError):
        window_excerpt.excerpt({"win": "A", "audio": [1.0, 2.0]}, Path("cut.mp4"), tmp_path)
    with pytest.raises(window_excerpt.EmptyExcerpt) as caught:
        window_excerpt.excerpt({"win": "A", "audio": [2.0, 3.0]}, Path("cut.mp4"), tmp_path)
    assert caught.value.reason_code == "EXCERPT_EMPTY"
    assert [p.name for p in tmp_path.iterdir()] == ["A.mp3"] and (tmp_path / "A.mp3").read_bytes() == b"older whole file"


# ----- listen_windows.py ----------------------------------------------------------------------------------------------
MODEL = {"name": "M-A", "slug": "aa"}
PROMPT = "听写 {lead} {tail}"


def listen_window(name, start):
    return {"win": name, "core": [start + 0.5, start + 1.5], "audio": [start, start + 2.0], "tempo": 1.0}


def generate_of(providers):
    def generate(_prompt, _model, mp3):
        data = providers.arrive(mp3)
        return json.dumps({"lines": [{"start_s": 0.0, "text": data.decode("latin-1")}]})
    return generate


def test_two_cuts_of_one_listening_window_at_once_never_hand_a_reader_an_emptied_file(tmp_path, fake_ffmpeg):
    """listen_windows.excerpt called twice at once for one window, each caller reading the file it was given."""
    ffmpeg = fake_ffmpeg(interleave=True)
    providers = Providers(ffmpeg)
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    errors = []

    def one():
        try:
            providers.arrive(lw.excerpt(listen_window("C000", 10.0), Path("cut.mp4"), audio_dir))
        except BaseException as exc:      # noqa: BLE001 - re-raised below, on the test's thread
            errors.append(exc)
    threads = [threading.Thread(target=one) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT * 3)
    assert not errors, errors
    assert len(ffmpeg.argvs) == 2
    assert providers.seen == [audio_of(10.0)] * 2, "a reader was handed an emptied or partial file"
    assert [p.name for p in audio_dir.iterdir()] == ["C000.mp3"]


def test_an_empty_cut_is_an_error_record_for_that_window_no_call_and_the_pass_goes_on(tmp_path, fake_ffmpeg, capsys):
    providers = Providers(fake_ffmpeg(empty=[10.0]), interleave=False)
    out = tmp_path / "out"
    results_ = lw.run([listen_window("C000", 10.0), listen_window("C001", 20.0)], [MODEL], Path("cut.mp4"), out, PROMPT,
                      generate=generate_of(providers), workers=1)
    assert sorted(results_) == [("C000.aa.json", "ERROR"), ("C001.aa.json", "OK")]
    assert providers.seen == [audio_of(20.0)], "audio was sent for the window whose cut was empty"
    bad = json.loads((out / "C000.aa.json").read_text(encoding="utf-8"))
    assert (bad["status"], bad["reason_code"], bad["lines"]) == ("ERROR", "EXCERPT_EMPTY", []) and bad["listen_missing"]
    assert [r["win"] for r in json.loads((out / "all.json").read_text(encoding="utf-8"))] == ["C000", "C001"]
    assert sorted(p.name for p in (out / "audio").iterdir() if p.suffix == ".mp3") == ["C001.mp3"]
