"""A tiny single-CPU, fixed-priority, preemptive scheduler that behaves like QNX's for the cases Jitterbug diagnoses.

It runs the same scenarios as jb-probe and emits the same records the real kernel trace gives us (thread state changes
plus priority changes), so the detectors can be developed and tested without QNX hardware. It models:
  * strict priority scheduling, FIFO among equal priorities, preemption on every tick
  * mutexes with or without priority inheritance; the highest-priority waiter gets the mutex next
  * QNX message passing: SEND -> REPLY blocking, with the server inheriting the client's priority unless the channel
    was created with _NTO_CHF_FIXED_PRIORITY
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Generator

from .model import MUTEX, NANOSLEEP, READY, RECEIVE, REPLY, RUNNING, SEND, Miss, StateChange

PID = 1
Op = tuple


@dataclass(eq=False)
class Mutex:
    pi: bool
    owner: "Thread | None" = None
    waiters: list["Thread"] = field(default_factory=list)


@dataclass(eq=False)
class Channel:
    fixed_priority: bool
    server: "Thread | None" = None          # server blocked in receive
    queue: list["Thread"] = field(default_factory=list)  # SEND-blocked clients


@dataclass(eq=False)
class Thread:
    tid: int
    name: str
    base: int
    prog: Generator
    eff: int = 0
    state: str = READY
    op: Op | None = None
    remaining: int | None = None
    wake_at: int = 0
    ready_since: int = 0
    client: "Thread | None" = None
    serving: Channel | None = None
    owned: list[Mutex] = field(default_factory=list)


class Sim:
    def __init__(self, tick_ns: int = 10_000):
        self.tick = tick_ns
        self.now = 0
        self.threads: list[Thread] = []
        self.events: list[StateChange] = []
        self.misses: list[Miss] = []
        self.names: dict[int, str] = {}

    # -- setup --
    def thread(self, name: str, prio: int, fn: Callable[["Sim", Thread], Generator]) -> Thread:
        th = Thread(tid=len(self.threads) + 1, name=name, base=prio, prog=None, eff=prio)  # type: ignore[arg-type]
        th.prog = fn(self, th)
        self.threads.append(th)
        self.names[th.tid] = name
        self._emit(th)
        return th

    # -- bookkeeping --
    def _emit(self, th: Thread):
        self.events.append(StateChange(self.now, 0, PID, th.tid, th.state, th.eff))

    def _set_state(self, th: Thread, st: str):
        if th.state != st:
            th.state = st
            if st == READY:
                th.ready_since = self.now
            self._emit(th)

    def _effective(self, th: Thread) -> int:
        p = th.base
        for m in th.owned:
            if m.pi and m.waiters:
                p = max(p, max(w.eff for w in m.waiters))
        if th.client is not None and th.serving is not None and not th.serving.fixed_priority:
            p = max(p, th.client.eff)
        return p

    def _reprio(self, th: Thread):
        p = self._effective(th)
        if p != th.eff:
            th.eff = p
            self._emit(th)

    def _deliver(self, ch: Channel):
        srv = ch.server
        if srv is None or srv.state != RECEIVE or not ch.queue:
            return
        c = max(ch.queue, key=lambda t: t.eff)
        ch.queue.remove(c)
        ch.server = None
        srv.client, srv.serving = c, ch
        self._set_state(c, REPLY)
        self._set_state(srv, READY)
        self._reprio(srv)

    # -- running a thread's program until it needs CPU time or blocks --
    def _advance(self, th: Thread) -> bool:
        while True:
            if th.op is None:
                try:
                    th.op = next(th.prog)
                except StopIteration:
                    self._set_state(th, "DEAD")
                    return False
            kind = th.op[0]
            if kind == "compute":
                if th.remaining is None:
                    th.remaining = th.op[1]
                if th.remaining > 0:
                    return True
                th.op = th.remaining = None
            elif kind == "sleep_until":
                t, th.op = th.op[1], None
                if t > self.now:
                    th.wake_at = t
                    self._set_state(th, NANOSLEEP)
                    return False
            elif kind == "lock":
                m, th.op = th.op[1], None
                if m.owner is None:
                    m.owner = th
                    th.owned.append(m)
                else:
                    m.waiters.append(th)
                    self._set_state(th, MUTEX)
                    self._reprio(m.owner)
                    return False
            elif kind == "unlock":
                m, th.op = th.op[1], None
                th.owned.remove(m)
                m.owner = None
                if m.waiters:
                    w = max(m.waiters, key=lambda t: t.eff)
                    m.waiters.remove(w)
                    m.owner = w
                    w.owned.append(m)
                    self._set_state(w, READY)
                    self._reprio(w)
                self._reprio(th)
            elif kind == "call":
                ch, th.op = th.op[1], None
                ch.queue.append(th)
                self._set_state(th, SEND)
                self._deliver(ch)
                return False
            elif kind == "receive":
                ch, th.op = th.op[1], None
                ch.server = th
                self._set_state(th, RECEIVE)
                self._deliver(ch)
                return False
            elif kind == "reply":
                th.op = None
                c, th.client, th.serving = th.client, None, None
                self._set_state(c, READY)
                self._reprio(th)
            else:
                raise ValueError(f"unknown op {kind}")

    def run(self, until_ns: int):
        running: Thread | None = None
        while self.now < until_ns:
            for th in self.threads:
                if th.state == NANOSLEEP and th.wake_at <= self.now:
                    self._set_state(th, READY)
            for _ in range(100):
                cand = [t for t in self.threads if t.state in (READY, RUNNING)]
                if not cand:
                    running = None
                    break
                top = max(t.eff for t in cand)
                if running is not None and running.state == RUNNING and running.eff == top:
                    pick = running
                else:
                    pick = min((t for t in cand if t.eff == top), key=lambda t: (t.state != RUNNING, t.ready_since))
                if running is not None and running is not pick and running.state == RUNNING:
                    self._set_state(running, READY)
                running = pick
                self._set_state(pick, RUNNING)
                if self._advance(pick):
                    break
                running = None
            if running is not None and running.state == RUNNING and running.remaining is not None:
                running.remaining -= self.tick
            self.now += self.tick


# ---------------------------------------------------------------- scenarios (same names and defaults as jb-probe)

US, MS = 1_000, 1_000_000


def scenario(name: str, duration_ns: int = 200 * MS, period_ns: int = 1 * MS, deadline_ns: int = 500 * US,
             cs_ns: int = 50 * US, hold_ns: int = 300 * US, burst_ns: int = 6 * MS, burst_every_ns: int = 25 * MS,
             prio_hi: int = 40, prio_mid: int = 25, prio_low: int = 10) -> Sim:
    sim = Sim()
    m = Mutex(pi=(name == "inversion-pi"))
    ch = Channel(fixed_priority=(name == "ipc"))

    def probe(s: Sim, th: Thread):
        planned = period_ns
        while True:
            yield ("sleep_until", planned)
            if name.startswith("inversion"):
                yield ("lock", m)
                yield ("compute", cs_ns)
                yield ("unlock", m)
            elif name.startswith("ipc"):
                yield ("call", ch)
            else:
                yield ("compute", cs_ns)
            if s.now - planned > deadline_ns:
                s.misses.append(Miss(PID, th.tid, planned, s.now))
            planned += period_ns
            while planned < s.now:
                planned += period_ns

    def low(s: Sim, th: Thread):
        while True:
            yield ("lock", m)
            yield ("compute", hold_ns)
            yield ("unlock", m)
            yield ("sleep_until", s.now + 2 * MS)

    def burner(s: Sim, th: Thread):
        nxt = burst_every_ns // 3
        while True:
            yield ("sleep_until", nxt)
            yield ("compute", burst_ns)
            nxt += burst_every_ns

    def server(s: Sim, th: Thread):
        while True:
            yield ("receive", ch)
            yield ("compute", cs_ns)
            yield ("reply",)

    if name.startswith("inversion"):
        sim.thread("jb-low", prio_low, low)
        sim.thread("jb-mid-burner", prio_mid, burner)
    elif name == "hog":
        sim.thread("jb-hi-hog", prio_hi + 5, burner)
    elif name.startswith("ipc"):
        sim.thread("jb-server", prio_low, server)
        sim.thread("jb-mid-burner", prio_mid, burner)
    elif name != "none":
        raise ValueError(f"unknown scenario {name}")
    sim.thread("jb-control", prio_hi, probe)
    sim.run(duration_ns)
    return sim


SCENARIOS = ["none", "inversion", "inversion-pi", "hog", "ipc", "ipc-fixed"]
