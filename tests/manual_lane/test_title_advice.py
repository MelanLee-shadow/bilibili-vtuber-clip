"""Community vocabulary in the card read must not penalize a familiar expression."""

from src.autoslice.manual_lane import channel


def test_card_read_recognises_circle_slang_and_resolves_the_channel_glossary():
    # Sumire 12072002: a reader familiar with the community should understand 猪塑.
    text = channel.prompt("title_blind_read.md")
    assert "X塑" in text and "猪塑" in text and "{blind_read_glossary}" not in text
    if channel.PROFILE_ID == "lidousha":
        assert "侄女＝直女" in text
