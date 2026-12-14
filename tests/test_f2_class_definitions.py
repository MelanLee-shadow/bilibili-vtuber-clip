"""F2 class members through real consumers; no provider/network calls.

Two guards restore the exact responsible main generator, not a reconstructed
old predicate. The same ordinary input must then fail the repaired contract.
"""
import re


def _topic_arguments(prefix):
    return {"current": prefix + "提自己", "proposed": prefix + "买东西",
        "evidence": {"evidence_level": "CURRENT_TEXT_PINYIN_WEAK"},
        "topic_context": "中文讨论"}


def _phoneme_spy(calls):
    def pinyin(text):
        calls.append(text)
        return {"提自己": "ti zi ji", "买东西": "mai dong xi"}[text]
    return pinyin


def test_script_distribution_and_existing_chat_normalization_scope():
    from src.autoslice.text_scripts import script_profile
    from src.autoslice.chat_evidence import normalize_chat_text
    assert script_profile("Abあア아이中文7!") == {
        "latin": 2, "kana": 2, "hangul": 2, "han": 2, "other": 2}
    legacy = re.compile(r"[^0-9a-z\u3040-\u30ff\u3400-\u9fff]+", re.I)
    for text in ("kmx，B站，OK", "あの人", "아이啊", "İıſK", "㐀中文１２3！"):
        assert normalize_chat_text(text) == legacy.sub("", text).lower()
