"""How a chat line is matched against what was said: the text normal form, its similarity score and the
earliest delay at which a spoken reading can follow a send.

Split out of chat_evidence and chat_repair so the lane reuses the same match without loading the chat authority;
both re-export the names for their existing importers."""
from __future__ import annotations

from .text.chat_read_aloud_match import normalize_chat_text as normalize_chat_text  # noqa: F401
