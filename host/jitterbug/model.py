"""The data Jitterbug works on: thread state changes (from the QNX kernel trace) and deadline misses (from jb-probe).

The real source is `tracelogger` on the QNX target, decoded by `traceprinter`. The simulator in sim.py produces exactly
the same records, so the detectors can be tested without a QNX machine.
"""
from __future__ import annotations

from dataclasses import dataclass

# QNX thread states we care about (names as in the THREAD trace class: THRUNNING, THREADY, ...).
RUNNING, READY = "RUNNING", "READY"
MUTEX = "MUTEX"                      # blocked on a mutex
SEM = "SEM"                          # blocked on a semaphore (no owner, so no priority inheritance)
SEND, REPLY = "SEND", "REPLY"        # client side of QNX message passing
RECEIVE = "RECEIVE"                  # server waiting for a message
NANOSLEEP = "NANOSLEEP"              # waiting for its next period
BLOCKED_ON_OTHERS = {MUTEX, SEM, SEND, REPLY}


@dataclass(frozen=True)
class StateChange:
    """At time t_ns, thread (pid, tid) entered `state`, with effective priority `prio`.
    A record whose state is unchanged but whose prio differs is a priority change (e.g. priority inheritance)."""
    t_ns: int
    cpu: int
    pid: int
    tid: int
    state: str
    prio: int | None = None


@dataclass(frozen=True)
class Miss:
    """One cycle of the probed thread that finished after its deadline."""
    pid: int
    tid: int
    planned_ns: int   # when the cycle should have started
    done_ns: int      # when it actually finished

    @property
    def late_us(self) -> float:
        return (self.done_ns - self.planned_ns) / 1000


@dataclass
class Diagnosis:
    kind: str                 # inversion | preemption | ipc-stall | overrun | unknown
    summary: str              # one plain-English sentence
    evidence: list[str]       # facts from the trace that support it
    fix: str                  # what to change
    culprits: list[int]       # tids involved, victim first
