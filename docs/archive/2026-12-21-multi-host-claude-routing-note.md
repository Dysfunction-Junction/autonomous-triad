# Multi-Host Claude Routing Before Cross-Family Failover (Spec Note)
**Tags:** routing, advisor, cost, failover
**Links:** triad/advisors.json, triad/advisor_manager.py, triad/circuit.py, triad/guard.py, triad/competition.py, triad/procutil.py, docs/ZERO_PAYG_ROUTER_PROPOSAL.md, skills/claude-advisor/advisor.py
**Queries:** "how to route Claude across multiple subscription hosts before cross-family failover", "how to separate model family from host CLI seat", "why multi-host Claude routing still fails on shared quota pools or breaker granularity", "why advisor.py hangs on --diff-file in non-TTY shell"

> **Status:** Finished. The routing was built in PR #22 and the bug in section 7 was fixed in PR #21, on 2026-12-24 and 2026-12-25. The code decides where this note differs. The text below is as written on 2026-12-21.
>
> Triggered by owner note on 2026-12-21. Expanded after checking live code in `triad/advisors.json` (schema v3), `triad/advisor_manager.py`, `triad/circuit.py`, `triad/guard.py`, `triad/competition.py`, `triad/procutil.py`, and `skills/claude-advisor/advisor.py`.

---

## 1. Problem Statement

Today, `triad/advisors.json` (`schema_version: 3`) binds the `claude` model family 1:1 to the `claude` CLI subscription seat (`vendor: "anthropic"`, `billing: "subscription"`, `priority: 1`). When Claude Code hits a 5-hour session limit or weekly cap, Triad immediately fails over out of the Claude model family (e.g., to `codex` or `antigravity` native) even when other installed `$0`-incremental-cost subscription CLIs/hosts can also serve Claude models.

Routing Claude across multiple subscription hosts before failing over cross-family is the right direction—**but naive host failover alone will NOT fix five concrete failure modes** unless they are designed into the schema, breaker, classifier, review selector, and guardrails up front.

---

## 2. Verified Current-State Baseline (from Disk)

| File | Current Behavior Verified | Gap for Multi-Host Routing |
|---|---|---|
| `triad/advisors.json` | `schema_version: 3`; flat advisor entries with `name`, `vendor`, `billing`, `roles`, `lazy_load`, `deny_env`, `enabled`, `priority`, `strengths`, `lanes`, `capability_probe`. | No `host`, `host_vendor`, `model_vendor`, `model_family`, `quota_pool`, `routes`, `limit_patterns`, `zero_payg_verified`, or `tos_automation_verified`. |
| `triad/advisor_manager.py` | `LIMIT_MARKERS = ("session limit", "rate limit", "usage limit", "weekly limit")` (line 85). `_format_nonzero_advisor_exit` (lines 1168–1170) scans only the first `[:5]` non-empty lines of `stderr` and `output`, emitting `[{display_name} Session Limit]: ...`. | Misses alternate CLI limit phrasing (`429`, `quota exceeded`, `credits exhausted`, `try again at ...`), ignores lines 6–20, and cannot classify cooldown duration or parse `reset_at`. |
| `triad/circuit.py` | Flat JSON map keyed by `advisor_name.lower()`. `_DEFAULT_COOLDOWNS = {"limit": 1800, "error": 45, "timeout": 90, "empty": 45}` (lines 92–97); `TRIP_AFTER = {"limit": 1, "error": 2, "timeout": 2, "empty": 2}` (lines 106–111). Stale-completion protection already tracks `last_failure`, `last_failure_start`, `last_success`, `last_success_start`, `last_call_start`. | Flat key blocks an entire host CLI (e.g., tripping `antigravity` blocks Gemini too); no `quota_pool` breaker; all limit kinds share one flat 1800s cooldown. |
| `triad/procutil.py` | `classify_advisor_response` (lines 116–146) inspects only the leading bracketed tag (`s[1:close].lower()`); maps `("session limit", "rate limit", "usage limit", "weekly limit")` to `"limit"`. | Needs structured `limit_class` passthrough without breaking existing `is_failed_advisor_response` callers. |
| `triad/guard.py` | `SCHEMA_VERSION_CURRENT = 3`, `VALID_BILLING_CLASSES = {"subscription", "free_tier", "local"}`, `GLOBAL_DENY_ENV` (API keys + base URLs). `get_advisor_deny_env` unions global + advisor `deny_env`; `strip_metered_env` strips unless `TRIAD_<NAME>_ALLOW_API_KEY` / `ALLOW_BASE_URL` is truthy. | No per-route `zero_payg_verified` / `tos_automation_verified` gates; no check ensuring alternate-host Claude routes strip *all* metered keys (including `ANTHROPIC_API_KEY` and host provider keys). |
| `triad/competition.py` | `select_competition_pair` (lines 131–169) and `select_judge` (lines 172–187) deduplicate and exclude by advisor `name` only. | Blind cross-vendor review / judging could select `claude-on-antigravity` to review or judge `claude-on-claude`. |

---

## 3. Five Failure Modes Multi-Host Routing Will NOT Fix Without Explicit Design

### 3.1 Shared-Bucket Illusion (`quota_pool`)
If a second CLI simply authenticates back into the same Anthropic Claude Pro/Max account (or shares a single billing seat), both routes draw from the **exact same quota bucket**. When route A hits its cap, Triad fails over to route B and fails back-to-back—wasting latency, tokens, and session slots.

- **Design requirement:** Every `(host, model_family)` route carries a `quota_pool` tag (opaque redacted identifier such as `"anthropic-primary-sub"` or `"google-agy-sub"`).
- When a route trips on a quota/session/weekly limit, Triad opens the breaker for **both** the `route_id` and its `quota_pool`.
- Failover **skips every remaining route sharing an open `quota_pool`** and only falls through to independent pools.

### 3.2 Breaker Granularity & Weekly Caps (`triad/circuit.py`, `triad/advisor_manager.py`)
Two separate defects exist today:
1. **Flat advisor-name keying:** If Claude served via `antigravity` hits a limit, tripping `"antigravity"` also blocks `antigravity`'s native Gemini route. Breakers must be scoped by `route_id` (`<host>:<model_family>`) and `quota_pool` (never blindly by host CLI name alone).
2. **One-size-fits-all 1800s limit cooldown:** `LIMIT_MARKERS` currently treats `"rate limit"`, `"session limit"`, and `"weekly limit"` identically with `_DEFAULT_COOLDOWNS["limit"] = 1800` (30 min). On a weekly cap or explicit reset timestamp, Triad would wake up every 30 minutes to burn another failed call for days.

- **Design requirement:** Split limit cooldowns into distinct classes (see Schema 2):
  - `rate_limit`: `300s` (5 min, transient per-minute/burst throttle)
  - `session_limit`: `1800s` (30 min, rolling 5-hour window)
  - `weekly_limit`: `21600s` (6 h default floor) or parsed `reset_at` timestamp, **capped at `604800s` (7 days)**
  - Non-limit failures retain existing `error`: `45s`, `timeout`: `90s`, `empty`: `45s` with `TRIP_AFTER = 2`.
- Keep `_compute_open_cooldown`'s monotonicity invariant: a shorter `error` (45s) or `rate_limit` (300s) must never shorten an already-open `session_limit` or `weekly_limit`.

### 3.3 Different Limit Strings Per Host
`triad/advisor_manager.py` currently scans only `[:5]` lines of `stderr`/`output` against 4 hardcoded markers (`"session limit"`, `"rate limit"`, `"usage limit"`, `"weekly limit"`). Alternate CLIs phrase quota exhaustion differently—for example `quota exceeded`, `credits exhausted`, `resource_exhausted`, `HTTP 429`, `try again at <time>`, or `resets <date>`—and may emit them after banner/header lines. Without per-host rules, those failures are misclassified as generic `error` (2 strikes, 45s retry loop) instead of `limit` (1 strike, pool-scoped cooldown).

- **Design requirement:** Add per-host `limit_patterns` with `scan_lines: 20` (default), structured `limit_class` mapping, and optional `reset_at_regex` parsing.
- Maintain `classify_advisor_response`'s leading-tag safety: only scan subprocess output on **nonzero exit** (or explicit host error envelope), never on a successful review body that happens to discuss "rate limit" in code.

### 3.4 Cross-Vendor Blind Review Integrity
Triad's review and competition rules require an independent model vendor from the builder/peer. Comparing only advisor `name` (`"claude"` vs `"antigravity"`) or host vendor (`"anthropic"` vs `"google"`) breaks that guarantee because `claude-on-antigravity` has `host_vendor: "google"` but `model_vendor: "anthropic"`.

- **Design requirement:** Track `host_vendor` and `model_vendor` separately on every route and telemetry record.
- Cross-vendor blind review, `select_competition_pair`, and `select_judge` MUST exclude any route whose `model_vendor` matches the builder's or competing peer's `model_vendor` (unless explicitly overridden by the owner in single-vendor degraded mode).

### 3.5 Zero-PAYG / Credit-Drain Guardrails
Multi-model CLIs can silently fall back to metered API keys or token-credit billing when a subscription tier runs dry. Adding an alternate Claude host without explicit guardrails risks unexpected spend.

- **Design requirement:**
  - Preserve `GLOBAL_DENY_ENV` stripping and compute `effective_deny_env = GLOBAL_DENY_ENV ∪ host.deny_env ∪ route.deny_env` (union, never replace).
  - Require explicit `zero_payg_verified: true` (confirmed `$0` subscription-only behavior with no silent credit/PAYG fallback) and `tos_automation_verified: true` (terms allow headless non-interactive CLI use) before a route can be enabled.
  - Default every new alternate `(host, model_family)` route to `enabled: false` until verified by owner.
  - Preserve MCP/tool stripping, sanitized egress diffs, lazy capability probing, and `GLOBAL_MODEL_SESSION_LIMITER` (`max_concurrent=2`).

---

## 4. Proposed JSON Schemas

> All identifiers, pool names, and model slugs below are redacted placeholders. Keep real owner `host -> model_slug` mappings in `advisors.local.json` (gitignored), never in tracked defaults.

### Schema 1: `advisors.json` v4 Extension + `advisors.local.json` Overlay

Tracked `triad/advisors.json` (`schema_version: 4`) declares the host seat defaults and capability metadata with `routes` defaulting alternate Claude seats to `enabled: false` and `model: null`.

```json
{
  "schema_version": 4,
  "advisors": [
    {
      "name": "claude",
      "host": "claude-cli",
      "host_vendor": "anthropic",
      "vendor": "anthropic",
      "model_vendor": "anthropic",
      "model_family": "claude",
      "billing": "subscription",
      "quota_pool": "pool_anthropic_primary",
      "roles": ["advisor", "reviewer"],
      "lazy_load": true,
      "deny_env": ["ANTHROPIC_API_KEY"],
      "zero_payg_verified": true,
      "tos_automation_verified": true,
      "enabled": true,
      "priority": 1,
      "limit_patterns_ref": "claude-cli"
    },
    {
      "name": "antigravity",
      "host": "agy-cli",
      "host_vendor": "google",
      "vendor": "google",
      "billing": "subscription",
      "roles": ["advisor", "reviewer"],
      "lazy_load": true,
      "deny_env": ["GEMINI_API_KEY", "GOOGLE_API_KEY", "GOOGLE_GENAI_API_KEY", "ANTHROPIC_API_KEY"],
      "enabled": true,
      "priority": 3,
      "limit_patterns_ref": "agy-cli",
      "routes": [
        {
          "route_id": "antigravity:gemini",
          "model_family": "gemini",
          "model_vendor": "google",
          "quota_pool": "pool_google_agy_primary",
          "model": null,
          "priority": 3,
          "zero_payg_verified": true,
          "tos_automation_verified": true,
          "enabled": true
        },
        {
          "route_id": "antigravity:claude",
          "model_family": "claude",
          "model_vendor": "anthropic",
          "quota_pool": "pool_google_agy_claude",
          "model": null,
          "priority": 2,
          "deny_env": ["ANTHROPIC_API_KEY"],
          "zero_payg_verified": false,
          "tos_automation_verified": false,
          "enabled": false,
          "notes": "Enable only in advisors.local.json after verifying independent quota pool, headless flags, $0-only billing, and ToS."
        }
      ]
    }
  ]
}
```

Local overlay `~/.agents/triad/advisors.local.json` (untracked, merged by `load_config` with `deny_env` union):

```json
{
  "schema_version": 4,
  "advisors": [
    {
      "name": "antigravity",
      "routes": [
        {
          "route_id": "antigravity:claude",
          "model": "<local-verified-claude-model-slug>",
          "model_flag": "--model",
          "quota_pool": "<redacted-independent-pool-id>",
          "zero_payg_verified": true,
          "tos_automation_verified": true,
          "enabled": true
        }
      ]
    }
  ]
}
```

**Backward compatibility:** Legacy v3 entries without `routes[]` normalize at load time into a single synthetic route with `route_id = "<name>:<model_family>"`, `host = name`, `host_vendor = vendor`, `model_vendor = vendor`, `model_family = name`, and `quota_pool = "pool_<name>_default"`.

---

### Schema 2: Per-Host `limit_patterns` & Cooldown Class Table

```json
{
  "cooldown_classes": {
    "rate_limit":    { "seconds": 300,    "trip_after": 1, "scope": "route", "env_override": "TRIAD_CIRCUIT_RATE_LIMIT_SECONDS" },
    "session_limit": { "seconds": 1800,   "trip_after": 1, "scope": "pool",  "env_override": "TRIAD_CIRCUIT_LIMIT_SECONDS" },
    "weekly_limit":  { "seconds": 21600,  "trip_after": 1, "scope": "pool",  "env_override": "TRIAD_CIRCUIT_WEEKLY_LIMIT_SECONDS", "max_reset_seconds": 604800 },
    "error":         { "seconds": 45,     "trip_after": 2, "scope": "route", "env_override": "TRIAD_CIRCUIT_ERROR_SECONDS" },
    "timeout":       { "seconds": 90,     "trip_after": 2, "scope": "route", "env_override": "TRIAD_CIRCUIT_TIMEOUT_SECONDS" },
    "empty":         { "seconds": 45,     "trip_after": 2, "scope": "route", "env_override": "TRIAD_CIRCUIT_ERROR_SECONDS" }
  },
  "limit_patterns": {
    "claude-cli": {
      "scan_lines": 20,
      "rules": [
        { "class": "weekly_limit",  "contains": ["weekly limit"], "reset_at_regex": "(?:resets|try again)\\s+(?:at|on)\\s+([^\\n.]+)" },
        { "class": "session_limit", "contains": ["session limit", "usage limit"], "reset_at_regex": "(?:resets|try again)\\s+at\\s+([^\\n.]+)" },
        { "class": "rate_limit",    "contains": ["rate limit", "429", "too many requests"] }
      ]
    },
    "agy-cli": {
      "scan_lines": 20,
      "rules": [
        { "class": "weekly_limit",  "contains": ["weekly quota", "monthly quota", "credits exhausted"], "reset_at_regex": "(?:resets|try again)\\s+(?:at|on)\\s+([^\\n.]+)" },
        { "class": "session_limit", "contains": ["quota exceeded", "resource_exhausted", "session limit", "usage limit"] },
        { "class": "rate_limit",    "contains": ["rate limit", "429", "too many requests"] }
      ]
    },
    "default": {
      "scan_lines": 20,
      "rules": [
        { "class": "weekly_limit",  "contains": ["weekly limit"] },
        { "class": "session_limit", "contains": ["session limit", "usage limit", "quota exceeded"] },
        { "class": "rate_limit",    "contains": ["rate limit", "429"] }
      ]
    }
  }
}
```

Evaluation order: check `weekly_limit` rules first, then `session_limit`, then `rate_limit` (most severe class wins when a message matches multiple substrings). When `reset_at_regex` parses a future timestamp, compute `until = min(parsed_ts, now + max_reset_seconds)` where `max_reset_seconds = 604800` (7 days). On parse failure or past timestamp, fall back to the class's default `seconds`.

---

### Schema 3: `circuit_state.json` v2 + Clean v1 → v2 Migration

```json
{
  "schema_version": 2,
  "routes": {
    "claude:claude": {
      "state": "open",
      "reason": "session_limit",
      "limit_class": "session_limit",
      "failures": 1,
      "until": 1790001800.0,
      "until_iso": "2026-12-21T23:59:59Z",
      "reset_at_source": "default_cooldown",
      "last_failure": 1790000000.0,
      "last_failure_start": 1789999995.0,
      "last_success": 1789999000.0,
      "last_success_start": 1789998990.0,
      "last_call_start": 1789999995.0
    },
    "antigravity:gemini": {
      "state": "closed",
      "reason": null,
      "limit_class": null,
      "failures": 0,
      "until": 0,
      "last_failure": null,
      "last_failure_start": null,
      "last_success": 1789999800.0,
      "last_success_start": 1789999792.0,
      "last_call_start": 1789999792.0
    }
  },
  "pools": {
    "pool_anthropic_primary": {
      "state": "open",
      "reason": "session_limit",
      "limit_class": "session_limit",
      "tripped_by": "claude:claude",
      "until": 1790001800.0,
      "until_iso": "2026-12-21T23:59:59Z",
      "last_failure": 1790000000.0,
      "last_failure_start": 1789999995.0
    }
  }
}
```

**Clean v1 → v2 migration (idempotent on read, written on next mutation):**
1. If root dict lacks `"schema_version"` (or `< 2`), treat every top-level key whose value is a dict as a legacy v1 advisor entry.
2. Map legacy key `name` → `routes["<name>:<model_family>"]` (preserving `state`, `reason`, `failures`, `until`, `until_iso`, and all stale-completion fields: `last_failure`, `last_failure_start`, `last_success`, `last_success_start`, `last_call_start`).
3. If `state == "open"` and `reason == "limit"`, promote `limit_class = "session_limit"` and also seed `pools[default_pool_for(name)]` with the same `until` and `tripped_by`.
4. `snapshot_circuits()` continues exposing a derived `advisors` summary for backward compatibility alongside `routes` and `pools`.

---

### Schema 4: `advisor_calls.jsonl` Telemetry Extension

Extends `_build_telemetry_record` in `triad/advisor_manager.py` (additive optional fields only; existing readers unaffected):

```json
{
  "timestamp": "2026-12-21T23:50:12Z",
  "call_id": "a1b2c3d4e5f6",
  "parent_call_id": "f6e5d4c3b2a1",
  "attempt": 2,
  "advisor": "antigravity",
  "route_id": "antigravity:claude",
  "host": "agy-cli",
  "host_vendor": "google",
  "model_vendor": "anthropic",
  "model_family": "claude",
  "model": "<redacted-model-slug>",
  "quota_pool": "pool_google_agy_claude",
  "billing": "subscription",
  "lane": "architecture",
  "role": "reviewer",
  "mode": "review_diff",
  "status": "ok",
  "limit_class": null,
  "failover_tier": "tier1_same_family",
  "skipped_pools": ["pool_anthropic_primary"],
  "elapsed_seconds": 14.2,
  "prompt_chars": 8420,
  "input_tokens": 2406,
  "output_tokens": 412,
  "cached_tokens": 0,
  "token_source": "estimated",
  "output_chars": 1442,
  "repo": "example-repo"
}
```

New fields: `route_id`, `host`, `host_vendor`, `model_vendor`, `model_family`, `quota_pool`, `limit_class`, `failover_tier` (`"primary" | "tier1_same_family" | "tier2_cross_family"`), `skipped_pools` (list of `quota_pool` IDs bypassed due to open breakers during this resolution).

---

## 5. Deterministic Two-Tier Resolution & Failover Algorithm

Given `(requested_family_or_auto, task_lane, role, builder_vendor)`:

1. **Expand & normalize candidates:**
   - Flatten all advisor entries and their `routes[]` into candidate route objects.
   - Drop any route where:
     - `enabled` is `false`, or `dispatch_allowed(host)` is `false`.
     - For alternate `(host != primary_host_for_family)` routes: `zero_payg_verified` is not `true` OR `tos_automation_verified` is not `true`.
     - `check_advisor_zero_payg(route)` fails (invalid `billing`, refused metered slug prefix, etc.).
     - `role in ("reviewer", "judge")` and `builder_vendor` is set and `route.model_vendor == builder_vendor` (cross-vendor blind review exclusion).
2. **Filter breakers (recording `skipped_pools`):**
   - Drop any route where `routes[route_id]` is open **OR** `pools[route.quota_pool]` is open.
   - Append each distinct skipped open pool to `skipped_pools` for telemetry.
3. **Readiness probe:**
   - Run the existing parallel `advisor_is_ready` probe (`1.5s` cap) across remaining candidate routes.
4. **Tier 1 — Same `model_family`, independent `quota_pool`s:**
   - Determine target family (`requested_family` if pinned; otherwise the top-ranked family for `task_lane` before breaker filtering).
   - Take remaining ready routes where `route.model_family == target_family`, ordered by `(priority, route_id)`.
   - Attempt each route whose `quota_pool` has not already failed with a pool-scoped limit **in this call**. If one succeeds (`is_failed_advisor_response == False`), return it with `failover_tier = "primary"` (attempt 1) or `"tier1_same_family"` (attempt > 1).
   - If a route fails with `session_limit` or `weekly_limit`, immediately open both `routes[route_id]` and `pools[route.quota_pool]`, add `route.quota_pool` to `skipped_pools`, and skip all remaining routes sharing that pool.
5. **Tier 2 — Cross-family failover:**
   - If no Tier 1 route succeeded, rank remaining ready routes (excluding `target_family` and any pool in `skipped_pools`) using `rank_advisors_for_task(pool, task_lane)`.
   - Attempt in ranked order with `failover_tier = "tier2_cross_family"`.
6. **Exhaustion:**
   - Apply existing `_probe_or_report_open_circuits` fallback (using earliest-expiring route/pool breaker when `force_probe=True`), otherwise return `[Advisor Auto-Failover Exhausted]` with route IDs, `limit_class`, and remaining cooldowns.

Concurrency invariant: Every live invocation across Tier 1 and Tier 2 still acquires a single slot from `GLOBAL_MODEL_SESSION_LIMITER` (`max_concurrent=2`).

---

## 6. Acceptance Test Checklist

- [ ] **1. Shared-bucket skip:** Two routes (`claude:claude`, `otherhost:claude`) share `quota_pool: "pool_shared"`. Trip `claude:claude` with `session_limit` -> next `auto` call skips `otherhost:claude` immediately (`skipped_pools` contains `"pool_shared"`) and goes straight to Tier 2.
- [ ] **2. Breaker granularity:** Trip `antigravity:claude` with `rate_limit` or `session_limit` on its own pool -> `antigravity:gemini` remains `closed` and selectable in the same turn.
- [ ] **3. Cooldown classes & weekly caps:**
  - `rate_limit` opens for `300s` (route scope only).
  - `session_limit` opens for `1800s` (route + pool scope).
  - `weekly_limit` opens for `21600s` (or parsed `reset_at`, capped at `604800s`).
  - A subsequent `error` (45s) or `rate_limit` (300s) never shortens an open `weekly_limit`.
  - v1 `circuit_state.json` migrates cleanly to v2 without losing `last_failure_start` / `last_success_start`.
- [ ] **4. Per-host limit string detection:** A nonzero exit from `agy-cli` emitting `"quota exceeded"` or `"credits exhausted"` on line 14 (past line 5) is classified as `limit` (`session_limit` / `weekly_limit`), NOT generic `error`, and opens the breaker on strike 1. A successful exit (`rc == 0`) mentioning `"quota exceeded"` in review prose is still classified as `ok`.
- [ ] **5. Cross-vendor blind review exclusion:** When `builder_vendor == "anthropic"`, `select_competition_pair` and `select_judge` exclude both `claude:claude` AND `antigravity:claude` (`model_vendor: "anthropic"`), even though `antigravity:claude` has `host_vendor: "google"`.
- [ ] **6. Zero-PAYG & onboarding gates:**
  - Alternate route with `zero_payg_verified: false` or `tos_automation_verified: false` is skipped even if `enabled: true` in local overlay.
  - Subprocess env for `antigravity:claude` strips `GLOBAL_DENY_ENV ∪ host.deny_env ∪ route.deny_env` (including `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `GOOGLE_API_KEY`, `ANTHROPIC_BASE_URL`).
  - Tracked `triad/advisors.json` contains zero real tokens, account identifiers, or ephemeral model slugs, and keeps alternate Claude routes `enabled: false`.
- [ ] **7. Telemetry completeness:** `advisor_calls.jsonl` records `route_id`, `host`, `host_vendor`, `model_vendor`, `model_family`, `quota_pool`, `limit_class`, `failover_tier`, and `skipped_pools` accurately for primary, Tier 1, and Tier 2 calls.

---

## 7. Separate Bug Note: `skills/claude-advisor/advisor.py` Non-TTY Stdin Deadlock

- **Symptom (observed 2026-12-21 on `driver-coach-speed`):** Running `advisor.py --diff-file <path>` without a positional `prompt` inside a non-TTY background shell hung for ~50 minutes waiting on `sys.stdin.read()` EOF.
- **Exact location:** `skills/claude-advisor/advisor.py:366-368` (previously mis-cited as line 355, which is the `prompt` `add_argument` line):
  ```python
  prompt = args.prompt
  if not prompt and not sys.stdin.isatty() and args.diff_file != "-":
      prompt = sys.stdin.read().strip()
  ```
- **Why it hangs:** In a background/piped shell, `sys.stdin.isatty()` is `False` even when no stdin prompt is piped. When `--diff-file <path>` is passed (not `"-"`), `advisor.py` still enters the branch and blocks forever on `sys.stdin.read()`.
- **2-line fix:** Skip stdin read whenever `diff_content` (or `args.diff_file`) is already supplied:
  ```python
  if not prompt and not diff_content and not sys.stdin.isatty() and args.diff_file != "-":
      prompt = sys.stdin.read().strip()
  ```
  (Alternatively, guard with `and not args.diff_file` so even an empty diff file never falls back to blocking on stdin.)
