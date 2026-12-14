"""Hash-bound source-piece cutting and concatenation for the producer."""

from __future__ import annotations


from src.autoslice.producer_media import run  # noqa: F401
from src.autoslice.source_media_concat import _concat_piece_command as _concat_piece_command


MULTI_PIECE_MATERIALIZATION = "independent-decoded-audio-copyts.v1"
