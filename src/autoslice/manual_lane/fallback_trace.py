"""What a model spent before the call moved on to its fallback model, in the words of the PROCESS line (REQUIREMENTS §8).

The line used to carry only the last error, which read as "asked once and given up" when the model had been asked ten times
and had waited half an hour (2010-06-09, the title judges on Neon: 10 tries, 1932-2003 s, then Hydrogen answered in 49 s)."""
from __future__ import annotations

from collections.abc import Mapping


def spent_line(requests: int, elapsed_s: float, record: Mapping[str, object]) -> str:
    """"；已试 N 次、累计 T s" for the model that did not answer: `requests` HTTP requests it made over `elapsed_s` seconds,
    and the busy window's part in it when the model's shared window (cpa_busy_window.py) decided anything."""
    sent = 0 if record.get("attempts") == 0 else requests         # a call the window stopped before it asked sent nothing
    line = f"；已试 {sent} 次、累计 {elapsed_s:.1f} s"
    window = record.get("busy_window")
    if isinstance(window, Mapping):
        line += "、繁忙窗口内只探测 1 次" if window.get("started_inside") else "、首次失败后只探测 1 次"
        if window.get("refused"):
            line += f"（{window['refused']}）"
    return line
