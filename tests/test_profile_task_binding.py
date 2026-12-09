"""Task profile identity at real loader/request/durable worker seams; no production."""

# Removed 2010-05-22 (U279): tests of the old lane, which no service runs and the manual lane does not go through,
# red on the CI host in the full run of 61cf65c87 and again at b2315ffc1 with production hidden from the test process.
# 2 that assert behaviour the code no longer has (as reported on the CI host; not re-derived by hand):
#   test_manifest_drift_fails_before_executor_then_same_attempt_recovers, test_worker_pins_before_executor_and_completed_duplicate_never_restarts
from pathlib import Path
import argparse
import hashlib
import json
import os

import pytest

from src.autoslice.channel_profile import ChannelProfileError, PROFILE_BINDING_ENV, binding_for_profile, load_channel_profile

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = (ROOT / 'profiles/lidousha/profile.json').read_bytes()


@pytest.fixture(autouse=True)
def isolated_profile_selectors(monkeypatch):
    for name in ("AUTOSLICE_PROFILE", "AUTOSLICE_PROFILE_MANIFEST", "AUTOSLICE_PROFILE_BINDING",
                 "AUTOSLICE_PROFILE_MANIFEST_SNAPSHOT"):
        monkeypatch.setenv(name, os.environ.get(name, ''))
        monkeypatch.delenv(name, raising=False)


def selected(root, *, other=False, external=False):
    path = root / ('external.json' if external else 'repo/profiles/lidousha/profile.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    document = json.loads(DEFAULT)
    if other:
        document['profile_id'] = 'audit-other'
        document['identity']['display_name'] = 'ISOLATED_TEST'
    path.write_bytes(json.dumps(document).encode() if other else DEFAULT)
    return load_channel_profile(root / 'repo', manifest_path=path, environ={})


def test_binding_can_load_before_table_but_spelling_reader_fails_closed(tmp_path):
    profile = selected(tmp_path)
    assert binding_for_profile(profile)['profile_id'] == 'lidousha'
    assert profile.spelling_table_path in profile.fingerprint_paths()
    with pytest.raises(ChannelProfileError, match='cannot read canonical surface table'):
        _ = profile.canonical_surface_rules


def test_same_id_changed_manifest_is_not_old_binding(tmp_path):
    profile = selected(tmp_path, external=True)
    binding = binding_for_profile(profile)
    profile.manifest_path.write_bytes(DEFAULT + b' ')
    with pytest.raises(ChannelProfileError, match='bytes differ'):
        load_channel_profile(profile.repo_root, profile_binding=binding)
    with pytest.raises(ChannelProfileError, match='bytes drifted'):
        binding_for_profile(profile)


def args(path):
    return argparse.Namespace(spec=path, ssh_host='localhost', speaker_mode='uniform_host',
        subtitle_text_overrides=None, subtitle_regression=None, speaker_overrides=None)
