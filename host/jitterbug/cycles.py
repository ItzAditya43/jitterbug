"""Find a periodic thread's deadline misses from the kernel trace alone: no probe, no change to the program.

A periodic thread sleeps until its next period, wakes (NANOSLEEP -> READY/RUNNING), does its work and sleeps again.
From the trace we get each release (when the sleep ended) and each finish (when it went back to sleep). The period
is the median gap between releases; the planned starts are a grid at that period, anchored on the earliest
releases, so a release that came late (late timer) counts against the deadline too.
"""
from __future__ import annotations

from statistics import median

from .model import NANOSLEEP, Miss
from .timeline import Timeline


def find_thread(tl: Timeline, name: str) -> int:
    hits = [k for k, n in tl.names.items() if n == name and k in tl.spans] or \
           [k for k, n in tl.names.items() if name in n and k in tl.spans]
    if not hits:
        raise SystemExit(f"no thread named {name!r} in the trace; threads: {sorted(set(tl.names.values()))}")
    return max(hits, key=lambda k: len(tl.spans[k]))  # the busiest match


def cycles(tl: Timeline, tid: int) -> list[tuple[int, int]]:
    """(release, finish) for each complete cycle: release = end of a NANOSLEEP, finish = start of the next one."""
    out, release = [], None
    for s in tl.spans.get(tid, ()):
        if s.state == NANOSLEEP:
            if release is not None and s.start > release:
                out.append((release, s.start))
            release = s.end
    return out


def misses(tl: Timeline, tid: int, deadline_ns: int, period_ns: int | None = None) -> tuple[list[Miss], int, int]:
    """Returns (misses, period_ns, cycles seen)."""
    ms, period, planned = analyze(tl, tid, deadline_ns, period_ns)
    return ms, period, len(planned)


def analyze(tl: Timeline, tid: int, deadline_ns: int, period_ns: int | None = None
            ) -> tuple[list[Miss], int, list[tuple[int, int]]]:
    """Returns (misses, period_ns, [(planned start, finish)] for every cycle)."""
    cyc = cycles(tl, tid)
    if len(cyc) < 3:
        return [], period_ns or 0, []
    if period_ns is None:
        period_ns = int(median(b[0] - a[0] for a, b in zip(cyc, cyc[1:])))
    # anchor the grid on the earliest phase seen among the first releases (those that weren't late)
    r0 = cyc[0][0]
    phase = min((r - r0) % period_ns for r, _ in cyc[:50])
    anchor = r0 + phase
    out, all_cycles, prev, prev_done = [], [], None, None
    for r, f in cyc:
        # nearest grid point at or before the release, allowing a little early jitter (a quarter period)
        planned = anchor + ((r - anchor + period_ns // 4) // period_ns) * period_ns
        planned = min(planned, r)
        # If the previous cycle finished within its period, this one was due one period after it: a later release
        # means the timer fired late. (After an overrun, periodic loops skip the slots they missed: use the grid.)
        if prev is not None and prev_done < prev + period_ns and prev + period_ns < planned:
            planned = prev + period_ns
        prev, prev_done = planned, f
        all_cycles.append((planned, f))
        if f - planned > deadline_ns:
            out.append(Miss(0, tid, planned, f))
    return out, period_ns, all_cycles
