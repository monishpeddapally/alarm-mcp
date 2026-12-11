"""Decide whether an alarm condition is satisfied by a data snapshot.

Uses Anthropic Claude by default (ANTHROPIC_API_KEY). Falls back to a tiny
keyword heuristic if no key is configured, so the server still functions.
"""
from __future__ import annotations

import json
import operator
import os
import re
from dataclasses import dataclass
from typing import Optional


@dataclass
class Verdict:
    fired: bool
    confidence: float
    evidence: str
    summary: str


SYSTEM = """You are an alarm-trigger evaluator. Given a user CONDITION (in
natural language) and a DATA SNAPSHOT pulled from a live source, decide
whether the condition is currently TRUE.

Be conservative: only fire when the snapshot clearly shows the condition has
just happened or is happening right now. Do NOT fire on speculation, on
"about to" wording, or on stale historical references.

Respond ONLY with strict JSON of the form:
{"fired": true|false, "confidence": 0.0-1.0, "evidence": "<≤30 word quote from snapshot>", "summary": "<≤25 word reason>"}
"""


async def evaluate(condition: str, snapshot: str) -> Verdict:
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    model = os.environ.get("ALARM_MCP_MODEL", "claude-3-5-haiku-latest")

    if api_key:
        try:
            return await _evaluate_claude(condition, snapshot, api_key, model)
        except Exception as e:
            # fall back rather than crash the polling loop
            return _heuristic(condition, snapshot, fallback_reason=f"llm error: {e}")

    numeric = _numeric_threshold(condition, snapshot)
    if numeric is not None:
        return numeric

    return _heuristic(condition, snapshot, fallback_reason="no ANTHROPIC_API_KEY set")


# ---------------------------------------------------------------------------
# Numeric threshold path (used when no LLM key is configured)
# ---------------------------------------------------------------------------

_COMPARATORS = {
    "above": operator.gt, "over": operator.gt, "greater than": operator.gt,
    "more than": operator.gt, "exceeds": operator.gt, "hits": operator.ge,
    "reaches": operator.ge, "at least": operator.ge, "below": operator.lt,
    "under": operator.lt, "less than": operator.lt, "drops below": operator.lt,
    "falls below": operator.lt, "underneath": operator.lt, "drops under": operator.lt,
}


def _numeric_threshold(condition: str, snapshot: str) -> Optional[Verdict]:
    """Fire on a plain 'X above/below N' condition without an LLM.

    Handles the price-style conditions the keyword heuristic can never fire
    on: there is no capitalised proper noun and no cricket keyword, so the
    heuristic always returned False even with live data in hand.
    """
    m = re.search(
        r"(?P<asset>[A-Za-z][\w ]*?)\s*"
        r"(?P<op>above|over|greater than|more than|exceeds|hits|reaches|"
        r"at least|below|under|less than|drops below|falls below|drops under)\s*\$?\s*"
        r"(?P<num>[\d,]+(?:\.\d+)?)\s*(?P<suffix>k|m|b|thousand|million|billion)?\b",
        condition, flags=re.I,
    )
    if not m:
        return None

    # "BTC is above $50,000" → asset "btc"; strip the copula so it isn't captured.
    raw_asset = re.sub(r"\b(is|are|goes|go|currently|now|right now)\b", " ",
                       m.group("asset"), flags=re.I)
    words = re.findall(r"[a-z]+", raw_asset.lower())
    asset = words[-1] if words else ""
    aliases = {"btc": "bitcoin", "eth": "ethereum", "sol": "solana"}
    asset = aliases.get(asset, asset)

    line = None
    values: list[float] = []
    if asset and not any(a in asset for a in ("price", "coin", "token")):
        # An unknown asset name must not silently borrow another row's number.
        line = next((ln for ln in snapshot.splitlines() if asset in ln.lower()), None)
        if line is None:
            return Verdict(
                fired=False,
                confidence=0.2,
                evidence=snapshot[:200],
                summary=f"snapshot has no {asset!r} value",
            )
        nums = [float(v.replace(",", "")) for v in re.findall(r"\$([\d,]+(?:\.\d+)?)", line)]
        if not nums:
            return None
        values = [nums[-1]]
    else:
        # No usable asset name: fall back to every dollar figure on the snapshot.
        values = [float(v.replace(",", "")) for v in re.findall(r"\$([\d,]+(?:\.\d+)?)", snapshot)]
        if not values:
            return None

    target = float(m.group("num").replace(",", ""))
    unit = (m.group("suffix") or "").lower()
    scale = {"k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000,
             "b": 1_000_000_000, "billion": 1_000_000_000}.get(unit, 1)
    target *= scale

    compare = _COMPARATORS[m.group("op").lower()]
    actual = max(values) if asset else values[-1]
    fired = compare(actual, target)
    return Verdict(
        fired=fired,
        confidence=0.95 if fired else 0.4,
        evidence=(line.strip()[:200] if line else f"${actual:,.2f}"),
        summary=f"{m.group('op')} ${target:,.2f}: actual ${actual:,.2f}",
    )


async def _evaluate_claude(
    condition: str, snapshot: str, api_key: str, model: str
) -> Verdict:
    # Lazy import so the module loads even without anthropic installed
    from anthropic import AsyncAnthropic

    client = AsyncAnthropic(api_key=api_key)
    msg = await client.messages.create(
        model=model,
        max_tokens=300,
        system=SYSTEM,
        messages=[
            {
                "role": "user",
                "content": (
                    f"CONDITION:\n{condition}\n\n"
                    f"DATA SNAPSHOT:\n{snapshot[:8000]}\n\n"
                    "Respond with JSON only."
                ),
            }
        ],
    )
    text = "".join(getattr(b, "text", "") for b in msg.content).strip()
    # tolerate code fences
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # try to grab the last JSON object in the text
        m = re.search(r"\{.*\}", text, flags=re.S)
        data = json.loads(m.group(0)) if m else {}
    return Verdict(
        fired=bool(data.get("fired")),
        confidence=float(data.get("confidence", 0.0)),
        evidence=str(data.get("evidence", ""))[:400],
        summary=str(data.get("summary", ""))[:400],
    )


def _heuristic(condition: str, snapshot: str, fallback_reason: str = "") -> Verdict:
    """Very crude fallback so the server stays useful without an LLM key.

    Strategy: extract the key noun phrases from the condition (capitalised
    tokens + a few keywords) and require at least one strong match in the
    snapshot. Good enough for 'Rishabh Pant comes to bat' style conditions
    where the snapshot literally contains the striker's name.
    """
    cond = condition.lower()
    snap = snapshot.lower()

    # capture proper nouns from the original (case-preserving) condition
    proper_nouns = re.findall(r"\b[A-Z][a-z]+\b", condition)
    name_hit = any(p.lower() in snap for p in proper_nouns) if proper_nouns else False

    keywords = []
    for kw in ("bat", "wicket", "century", "fifty", "six", "four", "out"):
        if kw in cond:
            keywords.append(kw)
    kw_hit = any(k in snap for k in keywords) if keywords else True

    fired = bool(name_hit and kw_hit) if proper_nouns else False

    return Verdict(
        fired=fired,
        confidence=0.6 if fired else 0.0,
        evidence=("matched: " + ", ".join(proper_nouns)) if fired else "",
        summary=f"heuristic fallback ({fallback_reason})" if fallback_reason else "heuristic fallback",
    )
