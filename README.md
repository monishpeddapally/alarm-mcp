# alarm-mcp

An MCP server that turns a plain-English condition into a real alarm. A model calls `create_alarm`; the server polls the source on a cadence, asks an LLM whether the condition is now true, and fires whatever output is configured — APNs push to the iOS app, ntfy, a webhook, or a Shortcuts bridge into the real Clock alarm.

```
> wake me when Rishabh Pant comes to bat
> alert me if BTC drops below $50,000
```

Runs as a deployed HTTP service, not a local demo: bearer-token auth, an unauthenticated `/health` endpoint wired to the container healthcheck, persisted alarm and device state, and structured error evidence on every failed check. The streaming transport is served by raw ASGI middleware — see [The streaming bug](#the-streaming-bug).

Live: `https://monish-alarms.fly.dev` · 29 tests in CI · [postmortem](docs/postmortem-price-alarms.md) for the bug that made price alarms silently never fire.

Two creation paths share one classifier: `POST /alarms` for HTTP clients and the `create_alarm` MCP tool for LLM clients, so a condition routes to the same source and cadence either way.

## Tools

| Tool            | Purpose                                                   |
| --------------- | --------------------------------------------------------- |
| `create_alarm`  | Register a natural-language condition                     |
| `list_alarms`   | List alarms and current state                             |
| `get_alarm`     | Detail for one alarm                                      |
| `check_now`     | Run one immediate check instead of waiting for the poll   |
| `test_trigger`  | Force-fire, to verify sound / Shortcut / device delivery  |
| `cancel_alarm`  | Delete an alarm                                           |

## Quickstart

```bash
docker build -t alarm-mcp .
docker run --rm -p 8000:8000 \
  -e ALARM_MCP_TOKEN=$(openssl rand -hex 24) \
  -e ANTHROPIC_API_KEY=sk-ant-... \
  -v "$PWD/data:/data" \
  alarm-mcp
```

```bash
curl -s localhost:8000/health                       # 200, no auth
curl -s localhost:8000/mcp                          # 401, no token
curl -s -H "Authorization: Bearer $ALARM_MCP_TOKEN" localhost:8000/mcp
```

Local stdio instead of HTTP (laptop only):

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -e .
ANTHROPIC_API_KEY=sk-ant-... alarm-mcp
```

Config is entirely environment variables — see [.env.example](.env.example). Phone setup is in [DEPLOY.md](DEPLOY.md).

## Architecture

```
LLM client ──tool call (Bearer)──▶ BearerAuthASGI ──▶ FastMCP (streamable HTTP)
                                        │
                                        ├─ /health, /, /.well-known  → unauthenticated
                                        └─ everything else           → 401 without token
                              background poll loop (per-alarm cadence)
                                        ├─ source plugin (cricket, price, web)
                                        ├─ LLM evaluator → {fired, confidence, evidence}
                                        └─ outputs: APNs, ntfy, Shortcut, webhook
```

One background task walks every registered alarm on its own interval (default 30 s). Evaluations below 0.6 confidence don't fire; failed checks write `error`, `last_checked_at` and `check_count` onto the alarm so a stuck alarm is visible in `list_alarms` rather than silent. Alarm and APNs-token state persist to `ALARM_MCP_STATE_DIR` (default `~/.alarm-mcp`, `/data` in the image).

## The streaming bug

The MCP streamable-HTTP transport holds the response open and writes each chunk as tool output is produced. Auth started life as a `BaseHTTPMiddleware`, which wraps the response body in an anyio task group and drains it into memory before anything reaches the socket — so a long-lived MCP session delivered its first byte only when the call finished, and mobile clients dropped the connection on slow evaluations.

Diagnosis: the same route with the middleware removed streamed incrementally, which put the fault on the wrapper rather than the transport; the fix was to stop wrapping.

Implementation: a raw ASGI middleware — one `__call__(scope, receive, send)` that passes non-HTTP scopes (websocket, lifespan) straight through, checks the bearer token against `scope["headers"]` before awaiting the app, and returns 401 as its own `JSONResponse` without touching the downstream body.

```python
async def __call__(self, scope, receive, send):
    if scope["type"] != "http":
        await self.app(scope, receive, send)          # websocket/lifespan untouched
        return
    path = scope.get("path", "")
    if path in ("/health", "/") or path.startswith("/.well-known/"):
        await self.app(scope, receive, send)          # healthcheck + discovery stay open
        return
    if not expected_token:                            # misconfigured, not open
        await JSONResponse({"error": "server is missing ALARM_MCP_TOKEN env var"},
                           status_code=503)(scope, receive, send)
        return
    headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
    auth = headers.get("authorization", "")
    if not (auth.lower().startswith("bearer ")
            and auth.split(None, 1)[1].strip() == expected_token):
        await JSONResponse({"error": "unauthorized"}, status_code=401)(scope, receive, send)
        return
    await self.app(scope, receive, send)              # body never buffered
```

Tradeoff: the raw version gives up middleware conveniences — central request logging and CORS headers have to be added per route instead of once. Correctness of the transport outranks both.

Still missing: no test asserts first-byte latency, so this can regress silently. First test to write: hit `/mcp` with a token, assert the first chunk arrives before the last.

## Auth

`ALARM_MCP_TOKEN` is required for every non-health path; the server returns 503 rather than running open if it is unset. Comparisons are against the exact bearer value, with all HTTP scopes funnelled through the check above. `/health`, `/` and `/.well-known/*` stay open so healthchecks and MCP discovery work unauthenticated.

Device registration (`POST /devices/register`, `POST /devices/unregister`) and `POST /alarms/dismiss` sit behind the same middleware, so a device token can't be injected from outside; `/debug/test-push` exists solely to prove delivery end to end.

## Health

`GET /health` returns `ok` as plain text and is what `HEALTHCHECK` in the [Dockerfile](Dockerfile) polls every 30 s, with a 10 s start period and three retries. Bind is `0.0.0.0:8000` in the image; `fly.toml` maps it.

## Deploy

Fly.io with a mounted volume for state — [DEPLOY.md](DEPLOY.md). Live at `https://monish-alarms.fly.dev` (shared-cpu-1x, 256 MB, auto-stop off so the poll loop keeps running); `/health` is checked every 30 s and `/mcp` returns 401 without a token.

## Tests

```bash
uv sync --group dev && uv run pytest -q
```

29 tests cover the paths that decide whether an alarm fires in production: numeric thresholds (above/below, alias resolution, unknown-asset guard, `47k` scaling), the keyword heuristic's proper-noun requirement, the prompt classifier, the authenticated `POST /alarms` endpoint, APNs token persistence across restarts, and the HTTP auth boundary (`/health` open, `/mcp` 401 without a token). CI runs them before every Fly deploy.

No LLM key is needed — these exercise the no-key fallbacks. Both creation paths are covered: `POST /alarms` and the `create_alarm` MCP tool now share one classifier, so a condition routes to the same source and cadence either way, and an explicit `source_hint` still wins.

How the suite came to exist, and what it caught: [docs/postmortem-price-alarms.md](docs/postmortem-price-alarms.md).

## Limits

- Data freshness is whatever the source page gives; cricket a few seconds behind broadcast, news minutes. Nothing here is second-critical.
- Each poll is one evaluator call. At 30 s that is ~120/hour per alarm — use longer intervals for non-urgent conditions.
- Cricket evaluation needs cricbuzz reachable; if Cloudflare blocks the direct endpoints the server falls back to a cricbuzz mirror, and with both down it logs and retries rather than firing blind.
- Apple exposes no Alarm API, so the real Clock alarm goes through a Shortcut (below).
- Without `ANTHROPIC_API_KEY` only numeric thresholds and proper-noun keyword matches fire; arbitrary conditions ("Trump is speaking live") need the LLM.

## Bridging to the real iOS alarm

Shortcuts is the only supported bridge:

1. New Shortcut named exactly `Fire Alarm MCP`.
2. Actions: **Get Dictionary from Input** → **Get Value for `label`** → **Create Alarm** at now+30s with that label.
3. Set `ALARM_MCP_SHORTCUT="Fire Alarm MCP"`.

Pushcut works the same way with a URL trigger and a better alarm UI.

## Extending

Sources are plugins in [`alarm_mcp/sources.py`](alarm_mcp/sources.py): return a text snapshot and add a routing case in `fetch_snapshot`. Everything downstream is source-agnostic.
