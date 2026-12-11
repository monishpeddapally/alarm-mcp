# Postmortem: price alarms never fired

**Date:** 2026-12-11 · **Service:** alarm-mcp (Fly.io, `monish-alarms`) · **Severity:** silent — no errors, no alerts, wrong answers

## Impact

Every price alarm the server accepted stayed `armed` forever. The service looked healthy: `/health` returned ok, checks ran on schedule, `error` was null, and `check_count` climbed. A user asking "wake me when BTC drops below $45,000" got a stored alarm that would never fire, and nothing in the logs said so. Cricket alarms with a proper-noun condition still fired, which is why the bug survived — the service was half-working, not broken.

Two distinct faults, found in one session by running the thing rather than reading it:

1. The evaluator's only no-key path could not fire on a numeric condition at all.
2. The two creation paths routed the same condition differently.

## Fault 1 — the heuristic had no way to compare numbers

The fallback evaluator (`_heuristic`, used whenever `ANTHROPIC_API_KEY` is unset) requires a capitalised proper noun in the condition *and* a keyword match in the snapshot. "BTC drops below $45,000" has no proper noun, so `name_hit` was always False and the verdict was always False — with live CoinGecko data sitting in the snapshot.

Worse, the failure was invisible. `_check_one` writes `last_check_summary` and `check_count` but leaves `error` null unless an exception is raised, so a permanently-unfireable alarm looked identical to a working one waiting for its threshold.

**Fix:** a numeric-threshold evaluator that runs before the heuristic when the condition matches `<asset> <comparator> <number>`:

- comparators: above/over/exceeds/hits/reaches/at least → `>=` or `>`; below/under/drops below/falls below → `<`
- asset aliases (`btc`→bitcoin, `eth`→ethereum, `sol`→solana) resolved against the snapshot row
- suffix scaling: `47k`, `1.5m`, `2b`
- an unknown asset returns "snapshot has no 'x' value" instead of borrowing another row's number — the bug this nearly reintroduced was comparing ETH's threshold against bitcoin's price

The price source now emits both the API id and the common alias (`ethereum:` and `eth:`), so a condition matches on the word the user actually typed.

## Fault 2 — two creation paths, one classifier

Upstream added a rules-based classifier producing `source_hint="price:ethereum"` and a category cadence, wired into `POST /alarms`. The `create_alarm` MCP tool did not import it, so:

| Path | `source_hint` stored | Cadence |
| --- | --- | --- |
| `POST /alarms` | `price:ethereum` | 60 s |
| `create_alarm` tool | `None` | caller default |

Same condition, different routing. An LLM client creating an alarm got keyword routing and whatever poll interval it guessed; an HTTP client got the parsed hint. Both were "correct" against their own code.

**Fix:** the tool classifies when the caller passes no `source_hint`, and adopts the suggested cadence unless the caller asked for something faster. Explicit hints still win.

## Detection

Neither fault alerted. What found them:

- starting the server locally and calling the tools over HTTP, which showed `status: armed` after several checks with `last_check_summary: "heuristic fallback (no ANTHROPIC_API_KEY set)"`
- a test asserting the fired state, which failed on the first run and forced the root cause out

That is the gap worth naming: **the service had no assertion about the outcome it exists to produce.** Health checked that the process was up, not that an alarm could fire.

## What changed

- Numeric-threshold evaluator plus alias resolution and unknown-asset guard
- Alias rows emitted from the price source
- Shared classifier across both creation paths
- 28 tests covering thresholds, aliases, the heuristic's proper-noun rule, the classifier, the authenticated endpoint, and the auth boundary
- CI runs the suite before every Fly deploy, so a regression in firing behaviour now blocks the release

## Verification

End to end against the running server, no LLM key:

```
create_alarm("ETH drops below $2,000")
  → source_hint: price:ethereum, poll_seconds: 60
  → status: triggered
  → last_check_summary: "drops below $2,000.00: actual $1,443.03"
  → last_evidence: "ethereum: $1443.03"
```

## Follow-ups

- Assert first-byte latency on `/mcp` so the streaming fix cannot regress silently.
- Alert on "alarm armed for N polls without firing" — the signal that would have caught fault 1 on day one.
- Emit a metric per check outcome (fired / not-fired / unroutable) so the failure mode is visible in a dashboard rather than in a log line nobody reads.
- The APNs push path is untested end to end; it needs a real device token.
- The CI deploy job fails on every push because `FLY_API_TOKEN` is not set as a repository secret. Tests gate the deploy correctly, but nothing has actually shipped from CI yet — set the secret with `fly tokens create deploy`.
