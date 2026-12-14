"""12-12: the clips of one run are threads of one process and they all ask `channel.prompt_file` for the same prompt.  The
temporary file it wrote beside the prompt was named by process id alone, so two threads wrote one file and the second rename
found it gone (FileNotFoundError, seen in the merge train).  Each thread now has its own temporary file."""
from __future__ import annotations

import os
import threading

from src.autoslice.manual_lane import channel


def test_two_threads_asking_for_one_prompt_file_do_not_share_a_temporary_file(tmp_path, monkeypatch):
    monkeypatch.setattr(channel.tempfile, "gettempdir", lambda: str(tmp_path))
    both_written, real_replace, errors = threading.Barrier(2, timeout=10), os.replace, []

    def replace_when_both_have_written(src, dst):
        both_written.wait()                                  # neither renames until both have written their temporary file
        return real_replace(src, dst)

    monkeypatch.setattr(channel.os, "replace", replace_when_both_have_written)

    def ask():
        try:
            channel.prompt_file("listen_single.md")
        except BaseException as exc:                         # the failure under test is the second thread's rename
            errors.append(repr(exc))

    threads = [threading.Thread(target=ask) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert errors == []
    out = channel.prompt_file("listen_single.md")
    assert out.read_text(encoding="utf-8") == channel.prompt("listen_single.md")
    assert not [p for p in out.parent.iterdir() if p.name.endswith(".tmp")], "a temporary file was left behind"
