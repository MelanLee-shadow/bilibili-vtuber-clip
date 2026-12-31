"""The CPA /v1/responses body of one request with audio, and what a call's records keep of it: one definition for the
two requests that send audio there (assets/manual_lane/remote/listen_windows.py's dictation, step 4's astra_who.body).
Standard library only: the media-host tool imports it from the deployed repo."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import TypedDict


class Turn(TypedDict):
    role: str
    content: list[dict[str, str]]           # input_text {"type", "text"}, input_audio {"type", "audio_url": a base64 data URL}


class Body(TypedDict):
    model: str
    instructions: str
    reasoning: dict[str, str]
    max_output_tokens: int
    store: bool
    input: list[Turn]


class AudioKept(TypedDict):
    type: str
    mime_type: str
    bytes: int


class TurnKept(TypedDict):
    role: str
    content: list[dict[str, str] | AudioKept]


class Record(TypedDict):
    model: str
    instructions: str
    reasoning: dict[str, str]
    max_output_tokens: int
    store: bool
    input: list[TurnKept]


def body(model: str, instructions: str, effort: str, max_output_tokens: int, content: Iterable[Mapping[str, str]]) -> Body:
    """The body of one request: `content` its parts in order (Turn)."""
    return {"model": model, "instructions": instructions, "reasoning": {"effort": effort}, "max_output_tokens": max_output_tokens,
            "store": False, "input": [{"role": "user", "content": [dict(x) for x in content]}]}


def record(sent: Body) -> Record:
    """What a call's records keep of the body it sent: all of it, each input_audio part as its media type and its size in
    bytes instead of its data."""
    def kept(part: dict[str, str]) -> dict[str, str] | AudioKept:
        if part["type"] != "input_audio":
            return dict(part)
        head, b64 = part["audio_url"].split(",", 1)
        return {"type": "input_audio", "mime_type": head.removeprefix("data:").split(";", 1)[0],
                "bytes": len(b64) // 4 * 3 - (len(b64) - len(b64.rstrip("=")))}

    return {"model": sent["model"], "instructions": sent["instructions"], "reasoning": sent["reasoning"],
            "max_output_tokens": sent["max_output_tokens"], "store": sent["store"],
            "input": [{"role": t["role"], "content": [kept(x) for x in t["content"]]} for t in sent["input"]]}
