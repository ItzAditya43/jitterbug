"""Rebuild per-thread timelines from a stream of state changes."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from .model import RUNNING, StateChange


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    state: str
    prio: int | None
    cpu: int

    def overlap(self, a: int, b: int) -> int:
        return max(0, min(self.end, b) - max(self.start, a))


OFFCPU = "OFFCPU"  # stopped running, state not logged (e.g. tracelogger's own threads)


def _close_stale_runs(events: list[StateChange]) -> list[StateChange]:
    """Only one thread runs on a CPU at a time. If a thread starts RUNNING on a CPU whose previous runner never
    logged leaving it, end that runner's RUNNING there (QNX doesn't log some threads' state changes)."""
    out: list[StateChange] = []
    on_cpu: dict[int, int] = {}          # cpu -> tid running there
    state: dict[int, StateChange] = {}   # tid -> its last event
    for e in events:
        if e.state == RUNNING:
            prev = on_cpu.get(e.cpu)
            if prev is not None and prev != e.tid:
                p = state.get(prev)
                if p is not None and p.state == RUNNING and p.cpu == e.cpu:
                    fake = StateChange(e.t_ns, e.cpu, p.pid, prev, OFFCPU, p.prio)
                    out.append(fake)
                    state[prev] = fake
            on_cpu[e.cpu] = e.tid
        out.append(e)
        state[e.tid] = e
    return out


class Timeline:
    def __init__(self, events: list[StateChange], end_ns: int | None = None):
        events = sorted(events, key=lambda e: e.t_ns)
        events = _close_stale_runs(events)
        self.end_ns = end_ns if end_ns is not None else (events[-1].t_ns if events else 0)
        self.spans: dict[int, list[Span]] = defaultdict(list)
        self.base_prio: dict[int, int] = {}
        last: dict[int, StateChange] = {}
        for e in events:
            if e.tid in last:
                p = last[e.tid]
                if e.t_ns > p.t_ns:
                    self.spans[e.tid].append(Span(p.t_ns, e.t_ns, p.state, p.prio, p.cpu))
            last[e.tid] = e

        for tid, p in last.items():
            if self.end_ns > p.t_ns:
                self.spans[tid].append(Span(p.t_ns, self.end_ns, p.state, p.prio, p.cpu))
        # base priority = the priority the thread spent most of its time at. (The first one seen can be a boost from
        # inheritance, or the default before the program set its own.)
        for tid, spans in self.spans.items():
            at: dict[int, int] = defaultdict(int)
            for sp in spans:
                if sp.prio is not None and sp.state != OFFCPU:
                    at[sp.prio] += sp.end - sp.start
            if at:
                self.base_prio[tid] = max(at, key=at.get)
        self.names: dict[int, str] = {}
        self.real_tid: dict[int, int] = {}  # key -> QNX tid, when keys aren't tids (real traces)

    def tids(self) -> list[int]:
        return sorted(self.spans)

    def label(self, tid: int) -> str:
        name = self.names.get(tid)
        prio = self.base_prio.get(tid)
        p = f", prio {prio}" if prio is not None else ""
        t = self.real_tid.get(tid, tid)
        return f"{name} (tid {t}{p})" if name else f"tid {t}{p}"

    def time_in(self, tid: int, a: int, b: int) -> dict[str, int]:
        """Nanoseconds the thread spent in each state during [a, b)."""
        out: dict[str, int] = defaultdict(int)
        for s in self.spans.get(tid, ()):
            if s.end <= a:
                continue
            if s.start >= b:
                break
            out[s.state] += s.overlap(a, b)
        return dict(out)

    def state_at(self, tid: int, t: int) -> Span | None:
        for s in self.spans.get(tid, ()):
            if s.start <= t < s.end:
                return s
        return None

    def runners(self, a: int, b: int, cpu: int | None = None) -> dict[int, int]:
        """Who had the CPU during [a, b): tid -> ns running."""
        out: dict[int, int] = defaultdict(int)
        for tid, spans in self.spans.items():
            for s in spans:
                if s.state == RUNNING and (cpu is None or s.cpu == cpu):
                    o = s.overlap(a, b)
                    if o:
                        out[tid] += o
        return dict(out)

    def max_prio(self, tid: int, a: int, b: int) -> int | None:
        ps = [s.prio for s in self.spans.get(tid, ()) if s.prio is not None and s.overlap(a, b)]
        return max(ps) if ps else None

    def blocked_intervals(self, tid: int, state: str, a: int, b: int) -> list[Span]:
        return [s for s in self.spans.get(tid, ()) if s.state == state and s.overlap(a, b)]

    def typical_run(self, tid: int) -> int:
        """Median length of the thread's RUNNING spans (its usual slice of work), 0 if unknown."""
        runs = sorted(s.end - s.start for s in self.spans.get(tid, ()) if s.state == RUNNING)
        return runs[len(runs) // 2] if runs else 0

    def cpu_of(self, tid: int, t: int) -> int | None:
        """The CPU the thread last ran on at or before t (or its first run after t)."""
        best = None
        for s in self.spans.get(tid, ()):
            if s.state == RUNNING:
                if s.start <= t:
                    best = s.cpu
                elif best is None:
                    return s.cpu
                else:
                    break
        return best

    def span_starting(self, tid: int, t: int) -> Span | None:
        for s in self.spans.get(tid, ()):
            if s.start == t:
                return s
        return None

    def last_runner_before(self, t: int, exclude: int, cpu: int | None = None) -> int | None:
        """The thread that was running just before time t (the one that unblocked someone at t)."""
        best, best_end = None, -1
        for tid, spans in self.spans.items():
            if tid == exclude or self.base_prio.get(tid) == 0:  # skip idle threads
                continue
            for s in spans:
                if s.state == RUNNING and s.start < t and (cpu is None or s.cpu == cpu):
                    end = min(s.end, t)
                    if end > best_end:
                        best, best_end = tid, end
        return best
