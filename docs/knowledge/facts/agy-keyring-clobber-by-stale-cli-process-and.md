---
id: FACT-agy-keyring-clobber-by-stale-cli-process-and
type: fact
title: Agy keyring clobber by stale CLI process and sandbox hooks schema
status: active
created: 2026-11-30
updated: 2026-11-30
verified: 2026-11-30
lang: en
authors: [antigravity]
adr: [ADR-0011, ADR-0012]
evidence:
  - path:project/src/agent/agy_runner.py
  - path:project/src/ops/breakers.py
summary: Worker agy processes inherit Windows Credential Manager gemini:antigravity, so any stale interactive agy session silently overwrites active credentials on its hourly OAuth refresh; sandbox hooks.json only loads from ~/.gemini/config/hooks.json in named-hook schema.
---

# FACT-agy-keyring-clobber-by-stale-cli-process-and — Agy keyring clobber by stale CLI process and sandbox hooks schema

## Fact

1. Headless `agy` workers spawned by `AgyRunner` isolate `USERPROFILE`, `HOME`, and `ANTIGRAVITY_APP_DATA_DIR`, yet still share the Windows Credential Manager entry `LegacyGeneric:target=gemini:antigravity`. A long-lived interactive `agy.exe` session refreshes its in-memory OAuth token roughly every 60 minutes (`browser.go:265] token refreshed`). That refresh overwrites the shared keyring entry, reverting headless workers to the exhausted account until another active session refreshes back.
2. Antigravity CLI (`agy` v1.5.20) ignores `<profile>/config/hooks.json` and rejects a flat `{"hooks": [{"event": "PreToolUse", "decision": "deny"}]}` schema (`loaded 0 named hooks from 0 hooks.json file(s)`). Hooks only load from `<profile>/.gemini/config/hooks.json` using the named-hook map format (`{"zero-tool-guard": {"enabled": true, "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", ...}]}]}}`). On Windows, `cmd /c` quote-escapes inline JSON strings, so the hook must read a static payload file (`type zero_tool_deny.json`).

## Why

- On 2026-11-30, after switching to a fresh consumer account at `08:59`, an idle `agy.exe` CLI process started on 2026-11-26 (`08:55`) refreshed the exhausted account's token at `09:56:34` and `10:56:34`. Consequently, `W11300957` (`09:59:49`) failed immediately with HTTP 429 (`Resets in 92h1m30s`) right after two waves succeeded on the new account.
- Because `build_sandbox_profile()` previously wrote the wrong `hooks.json` path and schema, every worker ran with zero defensive `PreToolUse` hooks (`loaded 0 named hooks`), relying solely on agent frontmatter `tools: []`.

## How to Apply

- When switching `agy` subscription accounts on Windows, close all stale interactive `agy.exe` terminals before signing into the new account and issuing `/reset agy`.
- Keep `build_sandbox_profile()` writing `<profile>/.gemini/config/hooks.json` + `zero_tool_deny.json` and assert both real `cmd /c` JSON output and `hooks_manager.go` hook loading when upgrading `agy`.
