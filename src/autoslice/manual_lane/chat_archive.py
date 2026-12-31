"""A session's chat XML, read on the media host itself.

The recorder's files reach the media host through the archive mount (`archive_root` of the recording topology,
ops/recording/oci3-recording-topology.json: `<root>/<room id>/<date>/<name>.xml`); only root can read it.  When the lane's
controller runs on the media host (`--on-media-host`) the chat is read there: the recorder host cannot be reached from the
media host, and a chat that cannot be read leaves the session's SCs, gifts and read-out comments unknown.  The paths the lane
asks for are the recorder's (`layout().danmaku_dir/<date>/<name>`); below the room directory the archive has the same shape,
so the same question is answered from the archive.  Same protocol as adapters.DanmakuSource (session_events.SegmentSource)."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from .layout import layout

READ_TIMEOUT_S = 600


def archive_room_dir() -> str:
    """The room's recordings on the media host (layout.archive_room_dir)."""
    return layout().archive_room_dir


class ArchiveChat:
    """`reader` is the command prefix that can read the mount (root on the media host)."""

    def __init__(self, *, room_dir: str | None = None, reader: Sequence[str] = ("sudo", "-n")):
        self.room_dir = room_dir or archive_room_dir()
        self.reader = tuple(reader)

    def _here(self, recorder_path: str) -> str:
        try:
            below = PurePosixPath(recorder_path).relative_to(layout().danmaku_dir)
        except ValueError as exc:
            raise RuntimeError(f"chat path is not below the recorder's room directory: {recorder_path}") from exc
        return str(PurePosixPath(self.room_dir) / below)

    def _read(self, argv: Sequence[str], what: str) -> bytes:
        proc = subprocess.run([*self.reader, *argv], capture_output=True, timeout=READ_TIMEOUT_S, check=False)   # rc checked below
        if proc.returncode != 0:
            raise RuntimeError(f"{what} failed in the archive: rc={proc.returncode} {proc.stderr.decode('utf-8', 'replace')[-200:]}")
        return proc.stdout

    def fetch(self, remote_path: str) -> bytes:
        here = self._here(remote_path)
        if not self.reader:
            try:
                return Path(here).read_bytes()
            except OSError as exc:
                raise RuntimeError(f"danmaku fetch failed in the archive: {exc}") from exc
        return self._read(["cat", here], "danmaku fetch")

    def names(self, remote_dir: str) -> list[str]:
        """The XML files of one recording date (one live session), by name."""
        here = self._here(remote_dir)
        if not self.reader:
            try:
                return sorted(p.name for p in Path(here).iterdir() if p.name.endswith(".xml"))
            except OSError as exc:
                raise RuntimeError(f"danmaku listing failed in the archive: {exc}") from exc
        listing = self._read(["ls", "-1", here], "danmaku listing")
        return [n for n in listing.decode("utf-8").splitlines() if n.endswith(".xml")]


class RecordingDirChat:
    """The chat beside the recordings in a directory the lane reads itself (same protocol)."""

    def fetch(self, path: str) -> bytes:
        return Path(path).read_bytes()

    def names(self, directory: str) -> list[str]:
        return sorted(p.name for p in Path(directory).glob("*.xml"))


def session_chat(adapter: Any, recording_date: str, source_dir: str | None) -> tuple[Any, str]:
    """(reader, directory) of a session's chat: the directory the clip's recording is read from when its chat is there,
    else the recorder's room directory through the adapter.  OCI3 recorded the day itself and N100, recording
    as a backup, uploaded nothing; the recorder's archive had no such day and every clip of it went without chat."""
    if source_dir and any(Path(source_dir).glob("*.xml")):
        return RecordingDirChat(), source_dir
    return adapter, f"{layout().danmaku_dir}/{recording_date}"
