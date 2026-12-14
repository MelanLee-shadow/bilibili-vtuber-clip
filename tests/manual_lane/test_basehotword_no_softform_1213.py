"""The channel's base MAI hot-word table never carries a softened curse form (h1213-basehotword-softform-lock).

The base table goes with every whole-clip MAI request, and the heavy-curse rule counts syllables on that whole-clip
MAI reading (curse_rule.py).  A softened form (`heavy_curse.softened` in profiles/<id>/manual_lane_channel.json) on the
table would let MAI, told the word, alone satisfy the rule's softening step: a recogniser told a word is not independent
evidence for it (docs/pipeline/40-subtitle-text.md).  Dynamic hot words go only to per-line re-listening and are not here.

The table is read by the production loader (`mai_hotwords.channel_hotwords`), the forms by the production reader
(`channel.heavy_curse`), for every profile directory; forms are compared as the rule compares them: whitespace removed,
case folded.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.autoslice import mai_hotwords
from src.autoslice.manual_lane import channel
from src.autoslice.profile.channel_profile import ChannelProfileError, load_channel_profile

ROOT = Path(__file__).resolve().parents[2]
PROFILES = ROOT / "profiles"
PROFILE_IDS = sorted(p.name for p in PROFILES.iterdir()
                     if p.is_dir() and ((p / "profile.json").is_file() or (p / channel.TEXT_FILE).is_file()))


def _flat(text: str) -> str:
    return re.sub(r"\s+", "", text).casefold()


def softened_forms_on_table(phrases, forms) -> list[tuple[str, str]]:
    """(phrase, form) for every table phrase that carries a softened form."""
    return [(p, f) for p in phrases for f in forms if _flat(f) and _flat(f) in _flat(p)]


def _forms(heavy_curse: dict) -> list[str]:
    return [f for s in heavy_curse["softened"] for f in s["forms"]]


def _channel_forms(profile) -> list[str]:
    """`channel.heavy_curse()` as production reads it, for `profile` instead of the active one."""
    saved = channel.profile, channel.text
    channel.profile, channel.text = (lambda: profile), channel.text.__wrapped__
    try:
        return _forms(channel.heavy_curse())
    finally:
        channel.profile, channel.text = saved


def _channel_table(profile) -> tuple[str, ...]:
    """`mai_hotwords.channel_hotwords` (the production loader) for `profile`."""
    saved = mai_hotwords.load_channel_profile
    mai_hotwords.load_channel_profile = lambda _root: profile
    try:
        return mai_hotwords.channel_hotwords(ROOT)
    finally:
        mai_hotwords.load_channel_profile = saved


@pytest.mark.parametrize("profile_id", PROFILE_IDS)
def test_no_softened_curse_form_is_on_the_base_hotword_table(profile_id):
    try:
        profile = load_channel_profile(ROOT, profile_id=profile_id, environ={})
    except ChannelProfileError:
        # a profile that cannot be loaded (the template, not a channel) has no table; it must not ship a form either
        manifest = json.loads((PROFILES / profile_id / "profile.json").read_text("utf-8"))
        assert "mai_hotwords" not in manifest["assets"]
        text = json.loads((PROFILES / profile_id / channel.TEXT_FILE).read_text("utf-8"))
        assert _forms({"softened": (text.get("heavy_curse") or {}).get("softened") or []}) == []
        return
    assert profile.profile_id == profile_id
    found = softened_forms_on_table(_channel_table(profile), _channel_forms(profile))
    assert not found, (f"{profile_id}: softened curse form(s) on the base MAI hot-word table {found}; the whole-clip MAI "
                       "reading feeds the heavy-curse syllable count, so it must not be told the softened word")


def test_the_lock_is_not_vacuous_it_covers_the_channel_that_has_both_a_table_and_forms():
    profile = load_channel_profile(ROOT, profile_id="lidousha", environ={})
    assert len(_channel_table(profile)) > 0 and "捏麻麻滴" in _channel_forms(profile)
    assert {"lidousha", "huali", "sumi", "sumire"} <= set(PROFILE_IDS)


def test_a_table_copy_with_the_softened_form_added_is_caught(tmp_path):
    profile = load_channel_profile(ROOT, profile_id="lidousha", environ={})
    document = json.loads(profile.asset_file("mai_hotwords").read_text("utf-8"))
    document["phrases"] = [*document["phrases"], "捏 麻麻滴"]            # spaces: compared as the rule compares
    copy = tmp_path / "mai_hotwords.json"
    copy.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
    patched = SimpleNamespace(asset_files={mai_hotwords.HOTWORDS_ASSET_KEY: copy}, asset_file=lambda key: copy)
    assert softened_forms_on_table(_channel_table(patched), _channel_forms(profile)) == [("捏 麻麻滴", "捏麻麻滴")]
