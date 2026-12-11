"""Evaluator tests: the numeric threshold path and the auth boundary.

Run with:  uv run --with pytest pytest -q
No LLM key is needed — these exercise the no-key fallbacks that decide whether
an alarm fires in production.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alarm_mcp.evaluator import _heuristic, evaluate  # noqa: E402

PRICE_SNAPSHOT = "[price snapshot]\nbitcoin: $46,674\nbtc: $46,674\nethereum: $1,520\neth: $1,520"


def run(condition: str, snapshot: str):
    return asyncio.run(evaluate(condition, snapshot))


# --- numeric thresholds -----------------------------------------------------

def test_above_fires_when_true():
    v = run("BTC is above $46,000", PRICE_SNAPSHOT)
    assert v.fired is True
    assert v.confidence >= 0.6


def test_below_fires_when_true():
    v = run("ETH drops below $2,000", PRICE_SNAPSHOT)
    assert v.fired is True
    assert "1,520" in v.summary


def test_threshold_not_crossed_does_not_fire():
    v = run("BTC is above $50,000", PRICE_SNAPSHOT)
    assert v.fired is False
    assert v.confidence < 0.6


def test_asset_alias_resolves_to_snapshot_row():
    """CoinGecko keys are API ids; conditions use the user's word."""
    v = run("ETH drops below $2,000", PRICE_SNAPSHOT)
    assert v.evidence.startswith("eth:") or v.evidence.startswith("ethereum:")


def test_unknown_asset_does_not_borrow_another_row():
    v = run("DOGE is above $1", PRICE_SNAPSHOT)
    assert v.fired is False
    assert "no 'doge' value" in v.summary


def test_suffix_scaling():
    fired = run("BTC drops below 47k", PRICE_SNAPSHOT)
    assert fired.fired is True


def test_no_dollar_figures_returns_none_and_falls_through():
    v = run("BTC is above $50,000", "[news] nothing priced here")
    assert v.fired is False


# --- keyword heuristic still reachable --------------------------------------

def test_heuristic_needs_a_proper_noun():
    # The keyword list matches "bat" in the condition, so the snapshot must also
    # contain a bat-family word — this is the heuristic's real behaviour.
    v = _heuristic("wake me when Rishabh Pant comes to bat",
                   "striker: Rishabh Pant 12(8) batting")
    assert v.fired is True


def test_heuristic_rejects_unrelated_snapshot():
    v = _heuristic("wake me when Rishabh Pant comes to bat", "striker: KL Rahul 40(30)")
    assert v.fired is False


# --- HTTP surface ------------------------------------------------------------

def test_auth_boundary_and_health(tmp_path):
    from starlette.testclient import TestClient

    from alarm_mcp.server import _build_http_app

    client = TestClient(_build_http_app())
    assert client.get("/health").status_code == 200
    assert client.get("/mcp").status_code == 401
    assert client.post("/devices/register", json={"token": "x" * 40}).status_code == 401


# --- both creation paths route the same way ---------------------------------

def test_create_alarm_tool_classifies_without_a_hint():
    """The MCP tool path used to skip the classifier that POST /alarms uses."""
    import asyncio

    from alarm_mcp import server

    async def run():
        return await server.create_alarm("ETH drops below $2,000")

    alarm = asyncio.run(run())
    assert alarm["source_hint"] == "price:ethereum"
    assert alarm["poll_seconds"] == 60


def test_explicit_hint_overrides_the_classifier():
    import asyncio

    from alarm_mcp import server

    async def run():
        return await server.create_alarm(
            "ETH drops below $2,000", source_hint="cricket", poll_seconds=90
        )

    alarm = asyncio.run(run())
    assert alarm["source_hint"] == "cricket"
    assert alarm["poll_seconds"] == 90


# --- device token persistence ------------------------------------------------

def test_token_store_roundtrip_and_corrupt_file(tmp_path):
    """Tokens must survive a restart, and a corrupt file must not kill startup."""
    from pathlib import Path

    from alarm_mcp.apns import TokenStore

    path = tmp_path / "apns_tokens.json"
    store = TokenStore(path)
    store.add("tok-abc", meta={"platform": "ios"})
    store.add("  tok-def  ")          # whitespace stripped on write
    assert sorted(store.all()) == ["tok-abc", "tok-def"]

    reloaded = TokenStore(path)       # fresh process reads the same file
    assert sorted(reloaded.all()) == ["tok-abc", "tok-def"]

    reloaded.remove("tok-abc")
    assert reloaded.all() == ["tok-def"]

    path.write_text("{not json")
    assert TokenStore(path).all() == []
