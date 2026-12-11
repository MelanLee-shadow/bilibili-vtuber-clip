"""A provider's explicit refusal (123 code 5120,) is told apart from a stalled upload.

Behaviour is driven through Mover.tick with a fake CD2 whose 123 rows are FatalError;
the same scenarios on the code before this change reupload every 2 hours until the
three attempts are gone and then give up for good.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json

import pytest

from ops.recording import provider_refusal as refusal_module
from ops.recording import recording_archive as identity
from ops.recording import recording_spool_mover as spool_module
from tests.test_recording_spool_mover import RELATIVE, recording  # noqa: F401 (fixture)

BEIJING = timezone(timedelta(hours=8))
HOUR, DAY = 3600, 86400
ACCOUNT = "1822358035"
SECOND = "2026-10-24/22966160_20261024-22-00-00.flv"


def text(date: str = "") -> str:
    base = (f"api error Cloud 云盘({ACCOUNT}) api error: code: 5120, "
            "message: 检测到您的账号存在异常使用行为，上传失败，请稍后再试。")
    return base + (f"预计恢复时间：{date}" if date else "")


class Provider:
    """Which destPaths the fake CD2 reports as FatalError, and with what text."""

    def __init__(self, mover, client, clock):
        self.mover, self.client, self.clock = mover, client, clock
        self.refused: dict[str, str] = {}
        listed = client.upload_list

        def upload_list(name):
            rows = listed(name)
            for row in rows:
                message = self.refused.get(row["destPath"])
                if message:
                    stamp = (client.mount / row["destPath"].lstrip("/")).stat().st_mtime_ns
                    # A new copy is a new CD2 task: new key.
                    row.update(statusEnum=10, status="FatalError", errorMessage=message,
                               transferedBytes=0, key=f"{row['key']}:{stamp}")
            return rows

        client.upload_list = upload_list

    def dests(self, root, relative=RELATIVE):
        return [identity.cloud_path(name, archive_root=root, mount=self.mover.mount)
                for name in identity.artifact_paths(relative)]

    def refuse(self, message, root=None, relative=RELATIVE):
        for dest in self.dests(root or self.mover.backup_root, relative):
            self.refused[dest] = message

    def lift(self):
        self.refused.clear()

    def tick(self, seconds=301):
        self.clock[0] += seconds
        self.mover.tick()

    def places(self, relative=RELATIVE):
        row = self.mover.archive["segments"][relative]
        return [item["backup"] for item in row["files"].values()]

    def events(self):
        if not self.mover.events.exists():
            return []
        rows = [json.loads(line) for line in self.mover.events.read_text(encoding="utf-8").splitlines()]
        return [row for row in rows if row["event"].startswith("CLOUD_")]

    def owed(self, relative=RELATIVE):
        """The 123 debts of files the host already handed over, by file name."""
        row = self.mover.archive["segments"][relative]
        return {name: item["backup_123"] for name, item in row["files"].items() if "backup_123" in item}

    def reasons(self, relative=RELATIVE):
        return " | ".join(mark["reason"] for mark in self.owed(relative).values())

    def settle(self, ticks=40):
        for _ in range(ticks):
            if not self.owed():
                return
            self.tick()

    def ledger(self):
        return self.mover.archive.get("provider_refusal", {}).get("backup")


@pytest.fixture
def provider(recording, monkeypatch):  # noqa: F811
    mover, client, state = recording
    clock = [1_800_000_000.0]
    monkeypatch.setattr(spool_module.time, "time", lambda: clock[0])
    # The stall rules are as eager as they can be: only the refusal logic may hold them back.
    monkeypatch.setattr(spool_module, "UPLOAD_STALL_SECONDS", 0)
    monkeypatch.setattr(spool_module, "REUPLOAD_GRACE_SECONDS", 0)
    return Provider(mover, client, clock), state


def beijing_date(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, BEIJING).strftime("%Y-%m-%d")


def test_dated_refusal_holds_the_window_then_recovers_without_spending_stall_attempts(provider):
    world, _ = provider
    mover = world.mover
    recovery_day = beijing_date(world.clock[0] + 2 * DAY)
    world.refuse(text(recovery_day))
    world.tick(0)
    row = mover.archive["segments"][RELATIVE]
    assert world.events() == []                     # a refused upload is not sent again at once
    # 115 holds the segment, so the host's copy is gone; each file owes 123, and says why:
    # provider code and its own wording, no account id.
    assert len(world.owed()) == len(identity.artifact_paths(RELATIVE))
    assert "code 5120" in world.reasons() and "检测到您的账号存在异常使用行为" in world.reasons()
    assert ACCOUNT not in world.reasons() and ACCOUNT not in json.dumps(mover.archive, ensure_ascii=False)
    assert all(item.get("proof") for item in row["files"].values())      # 115 is proven
    assert not any(place.get("proof") for place in world.places())
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    # Stall attempts of an earlier day are used up already (the 75 reuploads of 12-05).
    for place in world.places():
        place["reuploads"] = [{"reason": "CD2_UPLOAD_STALLED", "reset_at_epoch": 1.0}] * 3
    started = [place["copy_started_at_epoch"] for place in world.places()]

    for hours in (2, 18, 20):                       # 2h, 20h, 40h: inside the window
        world.tick(hours * HOUR)
        assert "code 5120" in world.reasons()
    assert world.events() == []
    assert [place["copy_started_at_epoch"] for place in world.places()] == started
    assert all(len(place["reuploads"]) == 3 and "refusal_reuploads" not in place for place in world.places())

    world.tick(3 * DAY)                             # window over: one probe, not five uploads
    authorized = [event for event in world.events() if event["event"] == "CLOUD_REUPLOAD_AUTHORIZED"]
    assert [event["reason"] for event in authorized] == ["PROVIDER_REFUSAL_WINDOW_ELAPSED"]
    assert sum(len(place.get("refusal_reuploads", [])) for place in world.places()) == 1
    assert all(len(place["reuploads"]) == 3 for place in world.places())  # attempts not spent
    assert "123 provider refusal window is over; uploading again" in world.reasons()

    world.lift()                                    # the provider takes uploads again
    world.settle()
    assert world.ledger()["recovered_at_epoch"] > world.ledger()["refused_at_epoch"]
    assert all(place.get("proof") for place in world.places())
    assert world.owed() == {}                       # every debt is paid, from the 115 originals
    assert identity.verified_segment(identity.read_json(mover.state_path), mover.archive, RELATIVE)
    assert all(not (mover.spool / name).exists() for name in identity.artifact_paths(RELATIVE))
    for name in identity.artifact_paths(RELATIVE):
        assert (mover.backup_root / identity.ROOM / name).read_bytes() == (
            mover.archive_root / identity.ROOM / name).read_bytes()


def test_a_new_segment_is_not_copied_to_cd2_inside_or_before_the_probe_after_the_window(provider):
    world, state = provider
    mover = world.mover
    world.refuse(text(beijing_date(world.clock[0] + DAY)))
    world.tick(0)
    # A second sealed recording arrives while 123 refuses.
    for name in identity.artifact_paths(SECOND):
        (mover.spool / name).write_bytes(("sealed bytes for " + name).encode())
    source = mover.spool / SECOND
    state["webhook_files"][SECOND] = {"status": "CLOSED", "file_size": source.stat().st_size}
    state["finalized"][SECOND] = {
        "source_size": source.stat().st_size, "source_mtime_ns": source.stat().st_mtime_ns,
        "target_sha256": identity.sha256_file(source.with_suffix(".mp4")),
        "target": "/adapter/Videos/22966160/" + SECOND[:-4] + ".mp4", "finalized_at": "2026-10-24T23:00:00Z"}
    identity.atomic_json(mover.state_path, state)
    world.refuse(text(beijing_date(world.clock[0] + DAY)), relative=SECOND)

    world.tick(HOUR)
    second = mover.archive["segments"][SECOND]
    assert all(item.get("proof") for item in second["files"].values())          # 115 goes on
    assert "code 5120" in world.reasons(SECOND)
    backup = mover.backup_root / identity.ROOM
    assert not any((backup / name).exists() for name in identity.artifact_paths(SECOND))

    world.tick(2 * DAY)                             # window over, first segment's probe runs first
    world.tick()
    assert not any((backup / name).exists() for name in identity.artifact_paths(SECOND))
    assert world.ledger()["probe"]["cloud_path"] in world.dests(mover.backup_root)


def test_refusal_without_a_date_backs_off_and_keeps_doubling(provider):
    world, _ = provider
    world.refuse(text())                            # code, but no recovery time
    world.tick(0)
    record = world.ledger()
    assert record["code"] == "5120" and record["hold_until_epoch"] - record["refused_at_epoch"] == HOUR
    world.tick(30 * 60)
    assert world.events() == []                     # inside the first hour: nothing is sent again
    for strikes in (2, 3):
        world.tick(2 ** (strikes - 1) * HOUR)       # past the previous window
        world.tick()                                # the probe copy goes to CD2 and is refused again
        world.tick()
        record = world.ledger()
        assert record["strikes"] == strikes
        assert record["hold_until_epoch"] - record["refused_at_epoch"] == 2 ** (strikes - 1) * HOUR
    assert [event["reason"] for event in world.events() if event["event"] == "CLOUD_REUPLOAD_AUTHORIZED"] == [
        "PROVIDER_REFUSAL_WINDOW_ELAPSED"] * 2
    assert all(len(place.get("reuploads", [])) == 0 for place in world.places())


def test_a_stale_stated_date_does_not_hold_forever(provider):
    world, _ = provider
    world.refuse(text("2020-01-01"))
    world.tick(0)
    record = world.ledger()
    assert record["hold_until_epoch"] - record["refused_at_epoch"] == HOUR


def test_a_fatal_error_without_code_or_date_is_still_a_bounded_stall(provider):
    world, _ = provider
    world.refuse("api error: upload failed")
    for _ in range(60):
        world.tick()
    assert "CD2 re-upload attempts exhausted; 123 copy stays owed" in world.reasons()
    assert len(world.owed()) == len(identity.artifact_paths(RELATIVE))      # still owed, nothing staged locally
    assert all(len(place["reuploads"]) == spool_module.REUPLOAD_ATTEMPTS for place in world.places())
    assert world.ledger() is None
    assert all("refusal_reuploads" not in place for place in world.places())


def test_115_keeps_the_stall_rules_even_for_a_refusal_text(provider):
    world, _ = provider
    world.refuse(text("2099-01-01"), root=world.mover.archive_root)
    world.tick(0)
    row = world.mover.archive["segments"][RELATIVE]
    assert row["reason"] == "CD2 upload stalled; uploading again"
    assert world.ledger() is None
    assert all(item["reuploads"][0]["reason"] == "CD2_UPLOAD_STALLED" for item in row["files"].values())
    for _ in range(14):
        world.tick()
    assert all(len(item["reuploads"]) == spool_module.REUPLOAD_ATTEMPTS for item in row["files"].values())
    assert row["reason"] == "CD2 re-upload attempts exhausted; local copy kept"


def test_stall_of_a_live_task_is_not_a_refusal(provider):
    world, _ = provider
    world.client.stuck.update(world.dests(world.mover.backup_root))
    world.tick(0)
    world.tick(HOUR)
    assert world.ledger() is None
    assert any(event["reason"] == "CD2_UPLOAD_STALLED" for event in world.events()
               if event["event"] == "CLOUD_REUPLOAD_AUTHORIZED")


# classify(): provider wordings the mover has never seen.
EXPECT = [
    (text("2026-12-07"), "5120", datetime(2026, 12, 8, tzinfo=BEIJING)),
    ("code: 429, message: rate limited, retry after 2026-12-09 10:00", "429",
     datetime(2026, 12, 9, 10, 0, tzinfo=BEIJING)),
    ("错误码 20008 账号已封禁，解封时间：2026/12/09 08:30:00", "20008",
     datetime(2026, 12, 9, 8, 30, tzinfo=BEIJING)),
    ("上传暂停，预计2026年12月09日恢复", None, datetime(2026, 12, 10, tzinfo=BEIJING)),
    ('{"code":31034,"message":"今日上传额度已用完"}', "31034", None),
]


@pytest.mark.parametrize("message,code,recovers", EXPECT)
def test_classify_reads_unseen_provider_wordings(message, code, recovers):
    found = refusal_module.classify({"statusEnum": 10, "errorMessage": message})
    assert found is not None and found.code == code
    assert found.recover_at_epoch == (None if recovers is None else recovers.timestamp())


@pytest.mark.parametrize("upload", [
    {"statusEnum": 10, "errorMessage": "disk error"},
    {"statusEnum": 10, "errorMessage": ""},
    {"statusEnum": 3, "errorMessage": text("2026-12-07")},          # not FatalError
    {"statusEnum": 10, "errorMessage": "see 2026-12-07 for the release notes"},
])
def test_classify_leaves_everything_else_to_the_stall_rules(upload):
    assert refusal_module.classify(upload) is None


def test_redact_drops_ids_urls_and_tokens_but_keeps_the_wording():
    kept = refusal_module.redact(f"user {ACCOUNT} at https://x.example/a?t=abc "
                                 "tok AbCdEfGhIjKlMnOpQrStUvWxYz012345 账号异常 code: 5120")
    assert kept == "user <id> at <url> tok <token> 账号异常 code: 5120"


def test_the_gate_says_so_once_per_placement_when_it_holds_a_new_123_copy_back(provider, capsys):
    # The gate held the copy back silently before: nothing in the log said why 123 got no new copy.
    world, state = provider
    mover = world.mover
    world.refuse(text(beijing_date(world.clock[0] + DAY)))
    world.tick(0)
    for name in identity.artifact_paths(SECOND):
        (mover.spool / name).write_bytes(("sealed bytes for " + name).encode())
    source = mover.spool / SECOND
    state["webhook_files"][SECOND] = {"status": "CLOSED", "file_size": source.stat().st_size}
    state["finalized"][SECOND] = {
        "source_size": source.stat().st_size, "source_mtime_ns": source.stat().st_mtime_ns,
        "target_sha256": identity.sha256_file(source.with_suffix(".mp4")),
        "target": "/adapter/Videos/22966160/" + SECOND[:-4] + ".mp4", "finalized_at": "2026-10-24T23:00:00Z"}
    identity.atomic_json(mover.state_path, state)
    world.refuse(text(beijing_date(world.clock[0] + DAY)), relative=SECOND)
    capsys.readouterr()
    world.tick(HOUR)
    world.tick(HOUR + 5)
    lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("BACKUP_COPY_DEFERRED")]
    paths = {line.split("path=")[1].split(" ")[0] for line in lines}
    assert len(lines) == len(paths) == len(identity.artifact_paths(SECOND))     # one line per file, not per pass
    assert all("reason=PROVIDER_REFUSAL_WINDOW" in line and "hold_until_epoch=" in line for line in lines)
    assert all("provider refused" not in line for line in lines)                  # the provider's text stays out
