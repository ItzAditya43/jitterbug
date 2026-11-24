"""jitterbug: explain real-time deadline misses.

    python -m jitterbug sim <scenario>     run the built-in scheduler simulation and diagnose its misses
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
        print(report(tl, sim.misses))
        return 0
    print(__doc__)
    print("scenarios:", ", ".join(SCENARIOS))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
