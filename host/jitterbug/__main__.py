"""jitterbug: explain real-time deadline misses on QNX.

  python -m jitterbug trace run.txt --thread NAME --deadline-us N [--period-us N] [--html out.html]
        any program: find NAME's cycles from its own sleep/wake events and diagnose the late ones
        (all processes and CPUs are considered; no change to the program)
  python -m jitterbug trace run.txt [--html out.html]
        a trace taken with jb-probe running: use the probe's jb-miss markers
  python -m jitterbug sim SCENARIO [--html out.html]
        no QNX needed: built-in scheduler simulation (none, inversion, inversion-pi, hog, ipc, ipc-fixed)
"""
from __future__ import annotations

import argparse
import os
import sys

from .diagnose import summarize
from .sim import SCENARIOS, scenario
from .timeline import Timeline


def report(tl: Timeline, misses) -> str:
    if not misses:
        return "No deadline misses."
    lines = [f"{len(misses)} deadline misses.\n"]
    for d, n in summarize(tl, misses):
        lines.append(f"[{d.kind}] x{n}: {d.summary}")
        lines += [f"    - {e}" for e in d.evidence]
        lines.append(f"    fix: {d.fix}\n")
    return "\n".join(lines)


def load_trace(path: str, thread: str | None, deadline_us: int | None, period_us: int | None):
    from .tracefile import parse
    import gzip
    with (gzip.open(path, "rt", errors="replace") if path.endswith(".gz") else open(path, errors="replace")) as f:
        tr = parse(f.read(), probe_only=thread is None)
    tl = Timeline(tr.events, tr.end_ns)
    tl.names = tr.names
    tl.real_tid = {k: tid for (pid, tid), k in tr.keys.items()}
    meta = {"source": os.path.basename(path), "mode": "probe markers"}
    if thread is None:
        return tl, tr.misses, meta
    from .cycles import analyze, find_thread
    if not deadline_us:
        raise SystemExit("--thread needs --deadline-us")
    tid = find_thread(tl, thread)
    ms, period, cyc = analyze(tl, tid, deadline_us * 1000, period_us * 1000 if period_us else None)
    meta.update(mode="inferred from the thread's own sleep/wake events", thread=tl.label(tid),
                period_us=period // 1000, deadline_us=deadline_us, cycles=len(cyc), responses=cyc,
                events=len(tr.events), processes=len({pid for pid, _ in tr.keys}))
    return tl, ms, meta


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="jitterbug", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd")
    t = sub.add_parser("trace", help="diagnose a QNX kernel trace (traceprinter output)")
    t.add_argument("file")
    t.add_argument("--thread", help="name of the periodic thread to check (any program)")
    t.add_argument("--deadline-us", type=int, help="its deadline, from the planned start of each cycle")
    t.add_argument("--period-us", type=int, help="its period (default: measured from the trace)")
    t.add_argument("--html", help="also write the HTML report here")
    s = sub.add_parser("sim", help="built-in scheduler simulation, no QNX needed")
    s.add_argument("scenario", choices=SCENARIOS)
    s.add_argument("--html")
    a = ap.parse_args(argv)

    if a.cmd == "sim":
        sim = scenario(a.scenario)
        tl = Timeline(sim.events, sim.now)
        tl.names = sim.names
        ms, meta = sim.misses, {"source": f"simulated '{a.scenario}' scenario", "mode": "simulation",
                                "deadline_us": 2000, "period_us": 1000}
    elif a.cmd == "trace":
        tl, ms, meta = load_trace(a.file, a.thread, a.deadline_us, a.period_us)
        if "cycles" in meta:
            print(f"{meta['thread']}: {meta['cycles']} cycles, period {meta['period_us']} us, "
                  f"deadline {meta['deadline_us']} us")
    else:
        ap.print_help()
        return 2
    print(report(tl, ms))
    if a.html:
        from .report import render
        with open(a.html, "w") as f:
            f.write(render(tl, ms, meta))
        print(f"wrote {a.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
