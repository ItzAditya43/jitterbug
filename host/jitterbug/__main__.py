"""jitterbug: explain real-time deadline misses.

    python -m jitterbug sim <scenario>                  run the built-in scheduler simulation and diagnose its misses
    python -m jitterbug sim <scenario> --html out.html  same, as a self-contained HTML report with a timeline
    python -m jitterbug trace <run.txt> [--html out.html] diagnose a real QNX kernel trace (traceprinter output)
"""
from __future__ import annotations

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


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[0] == "sim" and argv[1] in SCENARIOS:
        sim = scenario(argv[1])
        tl = Timeline(sim.events, sim.now)
        tl.names = sim.names
        if len(argv) >= 4 and argv[2] == "--html":
            from .report import render
            with open(argv[3], "w") as f:
                f.write(render(tl, sim.misses, f"Jitterbug: simulated '{argv[1]}' scenario"))
            print(f"wrote {argv[3]}")
        else:
            print(report(tl, sim.misses))
        return 0
    if len(argv) >= 2 and argv[0] == "trace":
        from .tracefile import parse
        with open(argv[1], errors="replace") as f:
            tr = parse(f.read())
        tl = Timeline(tr.events, tr.end_ns)
        tl.names = tr.names
        tl.real_tid = {k: tid for (pid, tid), k in tr.keys.items()}
        if len(argv) >= 4 and argv[2] == "--html":
            from .report import render
            with open(argv[3], "w") as f:
                f.write(render(tl, tr.misses, f"Jitterbug: QNX trace {__import__('os').path.basename(argv[1])}"))
            print(f"wrote {argv[3]}")
        else:
            print(report(tl, tr.misses))
        return 0
    print(__doc__)
    print("scenarios:", ", ".join(SCENARIOS))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
