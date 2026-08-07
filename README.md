# Hermes Multi-Session Concurrency Solution

> **Problem**: When running multiple chat sessions concurrently (e.g. two or more desktop App sessions, or heavy parallel workloads), some replies are silently dropped — they are generated successfully but never delivered to the UI.
>
> **Symptom in logs**:
> ```
> WARNING agent.relay_runtime: Hermes Relay turn finalization failed
> RuntimeError: invalid argument: scope handle is not at the top of the stack
> ```
>
> **Applies to**: All Hermes Agent deployments — local installs (pip/venv), Docker, and remote/NAS setups. This guide is fully generic; a NAS case study is included in §5.3.

---

## 1. Problem

1. Open **2+ sessions** in the desktop App (or trigger concurrent agent turns via gateway platforms).
2. The turn that finishes **first** loses its reply: `agent.log` shows the response was produced (`response_len=1743`, `reason=text_response(finish_reason=stop)`), but the UI never shows it.
3. `errors.log` contains the `scope handle is not at the top of the stack` error above.

## 2. Root Cause Analysis

Hermes desktop clients talk to the agent through **Hermes Relay** (the `nemo_relay` library). Each agent turn executes:

```
begin_turn  → relay.scope.push(scope)
    ... session work (LLM calls, tool execution) ...
end_turn    → relay.scope.pop(scope)      ← crashes here
```

- The scope stack is a **process-global native stack** (native extension `_native_pop_scope`, with a thread-local fallback). It is **not** isolated per session.
- Hermes `run_in_session()` restores per-session context via a `contextvars.copy_context()` snapshot — but **scope-stack mutations are never written back into that snapshot**, and the native stack is outside contextvars isolation entirely.
- Under concurrency: session A pushes → session B pushes (now on top) → session A pops → top of stack is B's scope → **`scope handle is not at the top of the stack`** → turn finalization fails → the reply is dropped.

Hermes is *designed* for concurrent sessions (each session runs its own agent thread; `busy_input_mode=queue` only serializes within one session), but the Relay observability layer breaks that guarantee.

## 3. Why Upgrading nemo-relay Does NOT Fix It

A stress test (6 threads × 3 sessions × 40 rounds, simulating concurrent `begin_turn`/`end_turn`) was run against both versions:

| nemo-relay version | Result |
|--------------------|--------|
| 0.6.0 (shipped) | ❌ Fails on round 1 (all 3 sessions) |
| 0.7.1 (latest on PyPI) | ❌ **Fails identically** |

The bug lives in how Hermes integrates Relay (`run_in_session` context snapshots), not in the library version. **Do not upgrade nemo-relay to 0.7.x** — Hermes pins `>=0.6.0,<0.7` and the fix doesn't help anyway.

## 4. Solution: Force Relay into Noop Mode

**Principle**: make `import nemo_relay` fail → Hermes `relay_runtime` automatically falls back to `NoopRelayRuntime` (`available=False`; every scope operation is skipped) → **turns never touch the scope stack** → the concurrency conflict disappears at the root.

Desktop chat **does not depend on Relay** (it is an observability / tool-intercept / tracing layer). With Noop, message delivery, streaming, tool execution and session persistence all keep working normally.

### 4.1 The Placeholder Package (core)

Create a directory that shadows `nemo_relay` and raises on import:

`<your-pylibs-dir>/nemo_relay/__init__.py`:

```python
# Placeholder package: deliberately fails nemo_relay import so Hermes
# relay_runtime degrades to NoopRelayRuntime (scope stack skipped),
# eliminating multi-session concurrency conflicts.
raise ImportError("nemo-relay disabled by design: scope stack is not thread-safe for concurrent Hermes sessions")
```

### 4.2 Make the Gateway See It

The gateway process must have the placeholder directory **ahead of** the venv site-packages on `sys.path`. The generic, deployment-agnostic way is the `PYTHONPATH` environment variable (it takes precedence over site-packages):

**Method A — `PYTHONPATH` (works everywhere: local, Docker, NAS):**

```bash
export PYTHONPATH=/path/to/pylibs          # any writable path holding the placeholder
hermes gateway run                          # restart the gateway
```

For **Docker Compose** deployments, add it to the service environment so it survives container recreation:

```yaml
# docker-compose.yml → services.<name>.environment
environment:
  - PYTHONPATH=/path/to/pylibs
```

**Method B — Local installs with a writable venv (even simpler):**

If you own the Python environment (local pip install), just remove the package — the same fallback triggers:

```bash
pip uninstall nemo-relay          # Hermes lazily imports it; failure → Noop
# or, to keep a version marker: pip install --force-reinstall nemo-relay==<version-with-raise>
```

### 4.3 Verify the Fallback Is Active

```bash
PYTHONPATH=/path/to/pylibs python -c "
import sys; sys.path.insert(0, '<hermes-repo>')   # only if not installed as a package
try:
    import nemo_relay                       # expected to fail
except ImportError:
    pass
from agent.relay_runtime import RelayHostRegistry
host = RelayHostRegistry().for_profile('verify')
print(type(host).__name__)                  # expect: NoopRelayRuntime
"
```

### 4.4 Concurrency Stress Test

[`relay_conc_test.py`](relay_conc_test.py) (included in this repo) — 8 threads × 3 sessions × 30 rounds of concurrent `begin_turn` → `end_turn`. Run it with `HERMES_SRC` pointing at the Hermes source (or with Hermes installed as a package):

```
HERMES_SRC=/path/to/hermes-source python relay_conc_test.py 30 8
```

- **With the real `nemo_relay` (0.6.0 / 0.7.1)**: the host constructs and the test **fails on round 1** (all sessions) — the scope-stack conflict reproduced.
- **With the Noop placeholder active (this solution)**: `nemo_relay` cannot be imported, so `RelayRuntime` cannot construct — there is no scope stack to stress and the conflict is impossible by construction. The script detects the degraded runtime and exits cleanly:

```
[info] nemo_relay import FAILED (expected under the Noop placeholder) -> relay degraded to Noop
[info] RelayRuntime unavailable (ImportError: nemo-relay disabled by design: ...)
[info] relay degraded to Noop -> no scope stack to stress; conflict impossible by construction.
```

Verify the degradation itself with the snippet in §4.3 (expect `NoopRelayRuntime`).

## 5. Deployment Examples

### 5.1 Local installation (pip/venv)

Use **Method B** (`pip uninstall nemo-relay`) or Method A with `PYTHONPATH` in your shell profile / service unit. Restart the gateway (or the desktop client if it embeds one). No container or compose changes needed.

### 5.2 Docker Compose (self-managed)

Add `PYTHONPATH` to the service `environment`, mount your placeholder directory into the container (or bake it into the image), `docker compose up -d` to recreate, verify with §4.3.

### 5.3 NAS app-store managed (case study)

For NAS deployments where the container is managed by the app store and the compose file lives under the store's config directory, the procedure is:

1. Backup the compose file.
2. Add `- PYTHONPATH=/path/to/pylibs` to the service `environment` (the app data volume should persist across container recreation).
3. Validate: `docker compose config -q`.
4. Recreate: `docker compose up -d` (container restart; desktop clients reconnect).
5. Verify: container env → gateway process `environ` contains `PYTHONPATH=/path/to/pylibs`.

> ⚠️ App-store updates may reset compose edits (both `PYTHONPATH` and resource limits). If the symptom returns after an upgrade, re-apply the environment variable.

## 6. Rollback

Remove the placeholder and the `PYTHONPATH`, then restart:

```bash
rm -rf /path/to/pylibs                     # or: pip install nemo-relay>=0.6.0,<0.7
# remove PYTHONPATH from compose / shell profile
# recreate container / restart gateway
```

## Appendix — Reference Environment (from the case study)

| Item | Value |
|------|-------|
| Deployment | NAS container, app-store managed |
| Hermes | 0.20.0 (dev) |
| nemo-relay | 0.6.0 → degraded to Noop (0.7.1 tested, ineffective) |
| Host | 8-core / 16 GB RAM |
| Data volume | mounted at a persistent path (survives container recreation) |
| Concurrency knobs | `delegation.max_concurrent_children: 5`; relay Noop (this doc) |
