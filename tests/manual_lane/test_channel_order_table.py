"""The channel order of a Gemini call, locked as one table, and the one door to the Antigravity channel (cleanup order L,
class 6: concurrency capped by hand, channel order wrong, fallback onto a dearer model -- each came back after it was fixed
once in prose).

维护者 2010-06-10 (U668) for Gemini calls: Antigravity subscription -> CPA free key -> CPA relay -> the Google paid key's monthly
credit -> the paid key's real money.  The CPA server owns the order inside CPA; what the repo can lock is (a) the table below
agrees with the lane's one price table, so a channel moved to the wrong price, or a new dearer channel placed before a
cheaper one, turns this red, and (b) no module outside the four clients calls Antigravity itself.  The credit/real-money split
of the last level is not a channel of the price table (both bill as cpa_gemini_paid_key); that is recorded as a known gap in
the report of this test's task, not guessed here.  The never-dearer fallback is locked in tests/test_fallback_never_dearer.py
and the one order of a call's channels in tests/manual_lane/test_one_channel_chain.py; this file adds what they do not."""
from __future__ import annotations

import ast
from decimal import Decimal
from pathlib import Path

import pytest

from src.autoslice.manual_lane.cost_summary import price_table

ROOT = Path(__file__).resolve().parents[2]
# (channel of the price table, what it is) -- cheapest first; the first three cost nothing, then the relay, then the paid key
GEMINI_CHANNEL_ORDER = (
    ("agy", "Antigravity subscription"),
    ("cpa_gemini_free", "CPA free key"),
    ("cpa_gemini_relay", "CPA relay"),
    ("cpa_gemini_paid_key", "Google paid key (credit first, then money)"),
)
FAMILIES = ("neon", "hydrogen")


def _cny_per_million(channel: str, family: str) -> Decimal:
    table = price_table()
    rates = table.routes[table.channels[channel]]
    rate = rates.get(family) or rates["*"]
    return rate.output * (table.usd_cny if rate.currency == "USD" else Decimal(1))


def test_every_channel_of_the_order_is_in_the_price_table():
    assert {name for name, _ in GEMINI_CHANNEL_ORDER} <= set(price_table().channels)


@pytest.mark.parametrize("family", FAMILIES)
def test_no_channel_of_the_order_costs_less_than_the_one_before_it(family):
    prices = [(name, _cny_per_million(name, family)) for name, _ in GEMINI_CHANNEL_ORDER]
    for (cheaper, low), (dearer, high) in zip(prices, prices[1:]):
        assert low <= high, f"{dearer} ({high} CNY) is placed after {cheaper} ({low} CNY) but costs less: the order is wrong"
    assert [p for _, p in prices[:2]] == [0, 0], "the subscription and the free key must cost nothing"
    assert prices[2][1] > 0 and prices[3][1] > prices[2][1], "the relay and the paid key are paid, the paid key the dearer"


def test_the_unknown_channel_is_priced_as_the_dearer_pool_never_as_free():
    """cost_summary bills a call whose channel it cannot name as the relay (cpa_gemini_unknown), not as zero."""
    table = price_table()
    for family in FAMILIES:
        assert _cny_per_million("cpa_gemini_unknown", family) == _cny_per_million("cpa_gemini_relay", family) > 0
    assert table.channels["gemini_unknown_channel"] == table.channels["cpa_gemini_relay"]


# ----- a recorded chain that stopped one level short ----------------------------------------------------------------------
# 2010-06-10 03:52Z, production clip 1533470_m, step 9 wide review window 2 (administrator's read-only check of the clip's
# PROCESS.md): Sol answered HTTP 403 (CPA_QUOTA_REFUSED), the fallback model gemini-4-neon was asked; Antigravity was cooling
# down for neon (AGY_FALLBACK_TO_CPA: cooldown neon), so it went to CPA and the relay answered 403 as well.  The run stopped on
# CPA_FALLBACK_FAILED.  The order above has one more level after the relay, the paid key's credit, which was never asked.
CASE_1533470 = {"stopped_on": "CPA_FALLBACK_FAILED", "asked": ["cpa_gemini_relay"], "skipped": {"agy": "cooldown"},
                "failed_with": 403}


def levels_never_asked(asked: list[str], skipped: dict[str, str]) -> list[str]:
    """The levels of the order after the last one asked that were neither asked nor skipped for a stated reason."""
    names = [name for name, _ in GEMINI_CHANNEL_ORDER]
    last = max(names.index(a) for a in asked)
    return [n for n in names[last + 1:] if n not in asked and n not in skipped]


def test_the_table_recognises_the_chain_of_1533470_as_stopped_before_the_paid_key():
    """This is how a missing level shows up in CI: the case lists what was asked, the table says what was left.  It does not
    change any routing; the missing level is a finding for the administrator (cleanup order F, class 6), not a failure here."""
    left = levels_never_asked(CASE_1533470["asked"], CASE_1533470["skipped"])
    assert left == ["cpa_gemini_paid_key"]
    assert CASE_1533470["stopped_on"] == "CPA_FALLBACK_FAILED"


def test_a_chain_that_walked_every_level_or_stopped_on_a_stated_skip_leaves_nothing():
    assert levels_never_asked(["cpa_gemini_paid_key"], {}) == []
    assert levels_never_asked(["cpa_gemini_relay"], {"cpa_gemini_paid_key": "credit used up, money not allowed"}) == []


# ----- one door to the Antigravity channel -----------------------------------------------------------------------------
AGY_CALLS = {"ask_vision", "listen_audio", "invoke_agy", "run_text_cli"}
# the module of the channel, and the three remote clients that ask it through provider_failure_class.agy_first
THE_DOOR = {
    "assets/manual_lane/remote/agy_cli.py",
    "assets/manual_lane/remote/cover_vision.py",
    "assets/manual_lane/remote/listen_windows.py",
    "assets/manual_lane/remote/pick_frame.py",
}
THE_LOADER = "src/autoslice/provider_failure_class.py"       # load_agy_cli: the one place that imports agy_cli


def _agy_users(root: Path = ROOT, tops: tuple[str, ...] = ("src", "assets", "scripts", "ops")) -> dict[str, set[str]]:
    users: dict[str, set[str]] = {}
    for top in tops:
        for path in (root / top).rglob("*.py"):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            found: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    f = node.func
                    name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
                    if name in AGY_CALLS:
                        found.add(name)
                elif isinstance(node, ast.Import) and any(a.name == "agy_cli" for a in node.names):
                    found.add("import agy_cli")
                elif isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[-1] == "agy_cli":
                    found.add("from agy_cli")
            if found:
                users[path.relative_to(root).as_posix()] = found
    return users


def test_only_the_four_clients_call_antigravity_and_only_the_one_loader_imports_it():
    users = _agy_users()
    stray = {path: calls for path, calls in users.items() if path not in THE_DOOR | {THE_LOADER}}
    assert not stray, f"a module asks the Antigravity channel itself, outside the one order of channels: {stray}"
    importers = sorted(path for path, calls in users.items() if calls & {"import agy_cli", "from agy_cli"})
    assert importers == [THE_LOADER], importers


def test_the_scan_sees_a_stray_caller(tmp_path):
    """The scan above is not blind: a module that imports agy_cli and calls ask_vision itself is found."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src/stray.py").write_text("import agy_cli\nagy_cli.ask_vision('q', [], 'm')\n", encoding="utf-8")
    (tmp_path / "src/clean.py").write_text("def ask_something(x):\n    return x\n", encoding="utf-8")
    assert _agy_users(tmp_path, ("src",)) == {"src/stray.py": {"ask_vision", "import agy_cli"}}
