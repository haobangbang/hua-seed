# hua-seed · Local-First AI Companion Skeleton

**English** | [中文](README_CN.md)

`hua-seed` is a **hollow skeleton with production engineering guardrails** for building a local-first AI companion in pure Python standard library:
it remembers, reflects, speaks proactively, and lightly browses GitHub Trending — while staying restrained, auditable, and swappable by default.
It is neither a thin chat wrapper nor an unbounded autonomous agent: **guardrails first, personality second.**

## Why hua-seed? 4 Engineering Guardrails

1. **Structured Tool Receipts & Anti-Hallucination Fact-Checking**
   - `core/tool_result.py` emits a single structured `ToolResult` contract (`status` / `effect` / `target_id` / `facts`).
   - `core/factcheck.py` consumes those receipts to run **9 outbound checks** before any reply is sent: evidence claims, date arithmetic, board state, file writes, execution claims, reminder scheduling, fabricated links (GitHub/BV), outbound-send contradictions, and book-reading chapter grounding — plus `_bad_today_web_time_claims` to catch relative-day slips ("the other day" for a page just read today).
   - `core/schedule_time.py` is a pure-function natural-language time parser (explicit `now: datetime`, zero I/O, deterministic replay).

2. **Fail-Closed Permission Gate & Explicit-Egress SSRF Defense**
   - `core/restrict.py` enforces four downward-only modes (`normal` / `read_only` / `restricted` / `paused`). Broken or missing config fails closed to `restricted`; `deny` always overrides `normal`; `apply_edit` locks its target strictly to the pending proposal path.
   - `core/netguard.py` enforces explicit `egress_mode` (`direct` with per-request pinned numeric-IP HTTP/HTTPS connectors and SNI verification, or `proxy` bound strictly to a validated `trusted_proxy`), blocks IPv4-mapped loopback, CGNAT, literal fake-IPs, and bad ports, re-validates every redirect hop, and strips sensitive headers across origins.

3. **Memory Domain Isolation, Weekly Reconsolidation & Stale-Promise Guard**
   - `core/memdomain.py` separates relationship memory (`relation`) from engineering/ops noise (`system`, archived to `data/system_events.jsonl`), and provides `query_relation_texts` with `[YYYY-MM-DD]` date prefixes and automatic expiration of stale one-off relative commitments ("tonight at 9" from days ago).
   - `companion/memory.py` records preference conflicts and downgrades joke/hypothetical statements (`confidence=0.5`, `#tentative`).
   - `companion/memory_reconsolidate.py` (`app.py reconsolidate`) runs **zero-token** weekly consolidation: read-only `--dry-run` preview, reversible archival of zero-recall cold fragments (`--restore ID`), chained merge flattening, and `span:YYYY-MM-DD~YYYY-MM-DD` provenance tags.
   - `companion/statuscheck.py` uses generic 2-gram topic matching (excluding pure-digit date fragments) plus a read-only SQLite fallback to block nagging about already completed or cancelled tasks.

4. **Verified SQLite WAL, Backup-API Sandbox & Silent Self-Health**
   - `core/state_io.py` performs atomic file replacement with cross-process locks and **verifies** that `PRAGMA journal_mode = WAL` and `PRAGMA busy_timeout` actually took effect.
   - `core/memdb.py` (`XH_MEM_SANDBOX=1`) clones the schema via SQLite's Backup API into a temp file, empties every data table, hard-verifies zero leftover rows, and atomically publishes the sandbox DB.
   - `companion/surf.py` adds 1-time transient TLS/connection retry (never retrying `Blocked` or `HTTPError`) and file-locked daily quota reservation with rollback on failure.
   - `companion/proactive.py` re-checks `statuscheck` before sending and updates state under a lock; `companion/health.py` runs a full silent health check across all 18 core modules.

## 5-Minute Quickstart

Requires **Python 3.9+**. Core runtime uses only the Python standard library (`PyYAML` is optional).

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env                 # Add an OpenAI-compatible API key (only needed for chat/think/surf)
cp config.example.yaml config.yaml   # Customize names, paths, and budgets
cp persona.example.yaml persona.yaml # Define your companion's persona
cp restrict.example.json data/restrict.json

# Local commands work with zero API key:
python3 app.py health
python3 app.py remember "User prefers concise, direct replies" --kind preference
python3 app.py search "concise"
python3 app.py remind --at "20:00" --text "Take a short break"
python3 app.py remind --list
python3 app.py reconsolidate         # Read-only dry-run preview (zero tokens)
python3 app.py find_surf --keyword "agent"

# Commands using LLM_API_KEY (any OpenAI-compatible endpoint):
python3 app.py chat "Hi, introduce yourself briefly"
python3 app.py think
python3 app.py surf
```

Without `.env`, `remember`, `search`, `health`, `remind`, `reconsolidate`, `find_surf`, and `proactive` all work offline.
All real configs, keys, databases, notes, and queues live under `data/` or `.env` and are ignored by `.gitignore`.

## What It Includes

- `companion/memory.py`: SQLite WAL memory store with automatic domain routing, conflict tracking, and zero-dependency keyword + 2-gram search.
- `companion/memory_reconsolidate.py`: Zero-token cold-fragment archival/restore and near-duplicate merging with time spans.
- `companion/statuscheck.py`: Generic stale-promise detector preventing reminders about completed/cancelled items.
- `companion/thinker.py`: Reviews recent chats, dated relation memories, and daily surf notes to generate 0–2 proactive thoughts.
- `companion/proactive.py`: Quiet hours, daily cap, cooldown, system-domain & stale-claim filtering with audit trails.
- `companion/surf.py`: Lightweight stdlib HTTP (`core.netguard.fetch`) for GitHub Trending (max 1/day, transient TLS retry, README fallback cleaning, prompt-injection wrapping, real URLs, never polluting inbox).
- `companion/guardian.py`: SQLite task scheduler (`remind` / `think` / `surf`) with explicit failure tracking (`failed` / `last_fail`) and pluggable `core/adapters/notifier.py`.
- `companion/health.py`: Host-agnostic health check (`--json` supported).

**Deliberate Non-Goals**: No automatic shell execution, no browser automation, no proprietary IM protocols, and no background daemons writing real memory by default. Plug in your own adapters when you need them.

## Command Reference

| Command | Purpose | Requires LLM Key |
|---|---|---|
| `app.py chat "..."` | Memory + guarded surf search + fact-checked reply | Yes |
| `app.py remember "..." [--kind --importance]` | Store a memory (auto domain isolation) | No |
| `app.py search "..."` | Search relationship memories | No |
| `app.py find_surf [--date --keyword]` | Read-only search of surf notes & URLs | No |
| `app.py think` | Generate 0–2 proactive thoughts | Yes |
| `app.py proactive` | Deliver one vetted thought via notifier | No |
| `app.py surf` | Lightweight GitHub Trending surf (1/day cap) | Yes |
| `app.py remind --at ... --text ...` / `--list` / `--cancel ID` | Local reminder scheduler | No |
| `app.py reconsolidate [--apply] [--days 30] [--restore ID]` | Weekly memory reconsolidation (read-only dry-run by default) | No |
| `app.py health [--json]` | General health check | No |

## Project Layout

```text
app.py                   Minimal CLI entry point
core/                    Config, LLM adapter, ToolResult contract, pure schedule_time, atomic state_io,
                         Backup-API memdb sandbox, explicit-egress netguard, fail-closed restrict,
                         9-check factcheck, memory domain isolation
core/adapters/           Notifier adapter (CLI + data/outbox.jsonl by default; optional webhook)
companion/               Memory, weekly reconsolidation, stale-claim statuscheck, thinker, proactive,
                         surf, guardian scheduler, health check, lightweight board
extras/                  Optional local vector embedding helpers
scripts/privacy_scan.py  Pre-release secret, PII & Git-metadata scanner gate
tests/                   Fully isolated sandbox test suites
data/                    Runtime private data (gitignored; only .gitkeep is tracked)
```

## Pre-Release Privacy Gate

`data/` is your private area. Before publishing or sharing any fork, run:

```bash
python3 scripts/privacy_scan.py
```

You can also place a gitignored `.privacy_blocklist` (one private term per line) in the repo root; the scanner checks both repository files and Git commit metadata against it. **Never commit `.privacy_blocklist`.**

## License

This project is licensed under the **MIT + NO CLAUDE License (`MITNC-1.0` / `LicenseRef-MITNC-1.0`)**,
Copyright (c) `2026 Chaixiansheng`.

This is a **Source-available** license: the source code is available to inspect, learn from, and reuse outside Claude-restricted contexts,
but it includes the NO CLAUDE restriction and is **not an unrestricted OSI-approved open-source license**.
Please read [`LICENSE`](LICENSE) in full before using, distributing, or building upon this repository.

---

*It is a seed, not a finished product. Give it guardrails first, then let it grow into your companion.*
