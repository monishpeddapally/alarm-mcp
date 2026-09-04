# Codex + Alarm-MCP demo

This is a deterministic 90-second demo of Codex using Alarm-MCP to create an
event-driven alarm, verify the delivery path, and ring the Wake Up When iOS app.

## One-time setup

1. Rotate `ALARM_MCP_TOKEN` if it has ever appeared in source, logs, or a screen
   recording. Keep the replacement in Fly secrets and local environment only.
2. Copy `demo/codex-config.toml.example` into `~/.codex/config.toml` and export
   the same token in the environment that launches Codex.
3. Restart Codex, run `codex mcp list`, and confirm the `alarms` server is ready.
4. Open Wake Up When on a physical iPhone. Confirm its footer says Connected,
   volume is audible, and Focus mode will not suppress the test.
5. Clear old alarms and notifications. Hide terminal history, secrets, and
   unrelated tabs before recording.

## The prompt

Paste this into Codex:

> Use the alarms server. Create an alarm labeled "OpenAI demo" for "Wake me
> when Bitcoin drops below $50,000", polling every 60 seconds. Then verify the
> end-to-end delivery by test-triggering that alarm. Return only the alarm id,
> status, and delivery channels.

`test_trigger` is intentional: it makes the delivery portion deterministic
without pretending that the market condition happened during the recording.

## 90-second run of show

| Time | Screen | Narration |
| --- | --- | --- |
| 0:00-0:12 | Codex and iPhone in frame | "Time-based alarms are easy. Event-based alarms are not. I built an MCP server that lets an agent wait for a real-world condition." |
| 0:12-0:25 | Type the prompt | "Codex discovers the alarm tools and turns plain English into a structured, persistent alarm." |
| 0:25-0:45 | Approve `create_alarm` | Point out the condition, source, polling cadence, and returned alarm id. |
| 0:45-1:05 | Approve `test_trigger` | "For a reliable demo, I am explicitly testing the delivery path rather than waiting on the market." |
| 1:05-1:20 | iPhone rings | Show the Wake Up When alert and tap **I'm awake**. |
| 1:20-1:30 | Back to Codex | "The same MCP surface supports live polling, inspection, cancellation, and end-to-end dismissal." |

## Pass criteria

- Codex shows `create_alarm` and `test_trigger` as Alarm-MCP tool calls.
- The created alarm has a non-empty id and status `pending` or `armed` before
  the verification trigger.
- The tool reports at least one delivery channel.
- The physical iPhone rings and **I'm awake** stops it.
- No bearer token, APNs key, device token, or notification payload secret is
  visible in the recording.

## Recovery

- If Codex cannot see the tools, run `codex mcp list`, confirm the environment
  contains `ALARM_MCP_TOKEN`, then restart Codex.
- If creation works but the phone does not ring, use the app's **Test alarm**
  button first, then check APNs configuration and device registration.
- If the live server is unavailable, do not improvise on camera. Stop, restore
  `/health`, and rerun the checklist.
