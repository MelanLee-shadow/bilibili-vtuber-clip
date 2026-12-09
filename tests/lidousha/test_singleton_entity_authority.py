from pathlib import Path

from src.autoslice.chat_evidence import load_referent_groups
from src.autoslice.term_authority import protected_terms, respell_pairs


REPO_ROOT = Path(__file__).resolve().parents[2]
ENTITY_CONFUSABLES = REPO_ROOT / "assets/lidousha/entity_confusables.json"


def _nancho_group():
    return next(
        group
        for group in load_referent_groups(ENTITY_CONFUSABLES, include_singletons=True)
        if {entity.canonical for entity in group.entities} == {"南町"}
    )


def _srt(text: str) -> str:
    return f"1\n00:00:00,000 --> 00:00:02,000\n{text}\n"


def test_singleton_confusable_pairs_reach_shared_term_authority():
    pairs = respell_pairs()

    assert ("南天", "南町") in pairs
    assert ("大白老师", "南町") in pairs
    assert {"南町", "南天", "大白老师"} <= protected_terms()
