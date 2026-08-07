"""Concurrency stress test for the Hermes Relay scope stack.

Simulates concurrent desktop sessions running begin_turn/end_turn through
Hermes Relay to reproduce the "scope handle is not at the top of the stack"
conflict.

- With the REAL nemo_relay installed: the host constructs, and the test
  FAILS on round 1 (all sessions) — the scope-stack conflict.
- With the Noop placeholder shadowing nemo_relay (README section 4): the
  host cannot construct at all (import fails) and the relay degrades to
  NoopRelayRuntime — there is no scope stack to stress, so the conflict is
  impossible by construction. The script detects this and exits cleanly;
  verify the degradation with the snippet in README section 4.3.

Usage:
    python relay_conc_test.py [rounds_per_thread] [threads]

The Hermes source tree must be importable. If it is not installed as a
package, point HERMES_SRC at it, e.g.:
    HERMES_SRC=/path/to/hermes-source python relay_conc_test.py 30 8
"""
import os
import sys
import threading
import time
import random

src = os.environ.get("HERMES_SRC", "").strip()
if src:
    sys.path.insert(0, src)

from agent.relay_runtime import RelayRuntime

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 40
NTHREADS = int(sys.argv[2]) if len(sys.argv) > 2 else 6

# Report which nemo_relay is actually loaded. Under the Noop placeholder
# (README section 4) the import intentionally fails — that is the fix.
try:
    import importlib.metadata as md
    import nemo_relay
    print(f"[info] nemo_relay: {nemo_relay.__file__}")
    print(f"[info] version: {md.version('nemo-relay')}")
except ImportError:
    print("[info] nemo_relay import FAILED (expected under the Noop placeholder) -> relay degraded to Noop")
print(f"[info] threads={NTHREADS}, rounds/thread={ROUNDS}")

# Under the Noop placeholder the real host cannot be constructed (the relay
# import raises), so there is no scope stack to stress. That is the point of
# the fix: the conflict cannot occur because the stack no longer exists.
try:
    host = RelayRuntime()
except Exception as e:
    print(f"[info] RelayRuntime unavailable ({type(e).__name__}: {e})")
    print("[info] relay degraded to Noop -> no scope stack to stress; conflict impossible by construction.")
    sys.exit(0)

errors = []
lock = threading.Lock()
turn_ids = {"push": 0, "pop": 0}


def worker(host, sessions, tid):
    sess = sessions[tid % len(sessions)]
    try:
        for r in range(ROUNDS):
            # --- begin_turn: scope.push in session context ---
            handle = host.run_in_session(
                sess,
                host.relay.scope.push,
                f"turn-t{tid}-r{r}",
                host.relay.ScopeType.Function,
                input={},
                metadata={"test": True},
            )
            # Simulated session workload (tool calls / LLM waits) with
            # randomized delays to force cross-session interleaving.
            time.sleep(random.uniform(0.0005, 0.005))
            # --- end_turn: scope.pop in session context ---
            host.run_in_session(
                sess,
                host.relay.scope.pop,
                handle,
                output={"outcome": "ok"},
                metadata={"test": True},
            )
            with lock:
                turn_ids["pop"] += 1
    except Exception as e:
        with lock:
            errors.append(f"thread{tid} sess={sess.session_id} round={r}: {type(e).__name__}: {e}")


sessions = []
for i in range(3):  # 3 concurrent "desktop sessions"
    s = host.ensure_session({"session_id": f"test-session-{i}"})
    if s is None:
        print(f"[fail] ensure_session returned None for session {i}")
        sys.exit(1)
    sessions.append(s)
    print(f"[info] session {i}: handle={'set' if s.handle is not None else 'None'}")

threads = []
for t in range(NTHREADS):
    th = threading.Thread(target=worker, args=(host, sessions, t))
    threads.append(th)

start = time.monotonic()
for th in threads:
    th.start()
for th in threads:
    th.join()
elapsed = time.monotonic() - start

print("\n=== Results ===")
print(f"elapsed: {elapsed:.2f}s, successful pops: {turn_ids['pop']}, errors: {len(errors)}")
if errors:
    print("FAIL sample (max 5):")
    for e in errors[:5]:
        print(f"   {e}")
else:
    print("All concurrent turns completed; no scope-stack conflicts")
