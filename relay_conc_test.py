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
import argparse
import os
import sys
import threading
import time
import random

def positive(text):
    number = int(text)
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("rounds", nargs="?", default=40, type=positive)
    parser.add_argument("threads", nargs="?", default=6, type=positive)
    args = parser.parse_args(argv)
    src = os.environ.get("HERMES_SRC", "").strip()
    if src:
        sys.path.insert(0, src)
    from agent.relay_runtime import RelayRuntime
    try:
        import nemo_relay
    except ImportError:
        from agent.relay_runtime import RelayHostRegistry
        fallback = RelayHostRegistry().for_profile("verify")
        if type(fallback).__name__ == "NoopRelayRuntime":
            print("[skip] verified NoopRelayRuntime; no scope stack to stress")
            return 0
        print("[fail] nemo_relay import failed without verified fallback")
        return 1

    print(f"[info] nemo_relay: {nemo_relay.__file__}")
    print(f"[info] threads={args.threads}, rounds/thread={args.rounds}")
    try:
        host = RelayRuntime()
    except Exception as exc:
        print(f"[fail] RelayRuntime unavailable ({type(exc).__name__}: {exc})")
        return 1
    return stress(host, args.rounds, args.threads)


def stress(host, rounds, nthreads):
    errors = []
    lock = threading.Lock()
    turn_ids = {"pop": 0}


    def worker(host, sessions, tid):
        sess = sessions[tid % len(sessions)]
        try:
            for r in range(rounds):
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
                errors.append(f"thread{tid} sess={getattr(sess, 'session_id', tid)} round={r}: {type(e).__name__}: {e}")


    sessions = []
    for i in range(3):  # 3 concurrent "desktop sessions"
        s = host.ensure_session({"session_id": f"test-session-{i}"})
        if s is None:
            print(f"[fail] ensure_session returned None for session {i}")
            return 1
        sessions.append(s)
        print(f"[info] session {i}: handle={'set' if s.handle is not None else 'None'}")

    threads = []
    for t in range(nthreads):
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
    elif turn_ids["pop"] != rounds * nthreads:
        print("FAIL: incomplete turn count")
    else:
        print("All concurrent turns completed; no scope-stack conflicts")
    return int(bool(errors) or turn_ids["pop"] != rounds * nthreads)


if __name__ == "__main__":
    sys.exit(main())
