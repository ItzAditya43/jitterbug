"""Explain why a deadline was missed, using only the thread timeline.

The rules are deliberately simple and checkable. For the missed cycle [planned, done] of the victim thread:
  1. Where did the victim's time go? (running, ready-but-not-running, blocked on a mutex, blocked in send/reply)
  2. The biggest non-running share names the kind of problem:
       READY        -> preemption: someone with equal or higher priority had the CPU
       MUTEX        -> find the mutex owner (the thread that ran just before the victim was unblocked). If the owner
                       spent the wait READY while a thread with priority between the owner's and the victim's ran,
                       and the owner's priority never rose, that is a priority inversion.
       SEND / REPLY -> find the server (the thread that replied). If the server ran below the victim's priority and
                       a middle-priority thread ran instead, the server did not inherit the client's priority.
       mostly RUNNING -> the cycle's own work overran its budget.
Every claim in a diagnosis comes with the numbers that back it.
"""
from __future__ import annotations

from collections import Counter

from .model import MUTEX, NANOSLEEP, READY, SEM, REPLY, RUNNING, SEND, Diagnosis, Miss
from .timeline import Timeline


def _ms(ns: int) -> str:
    return f"{ns / 1e6:.2f} ms"


def _others_running(tl: Timeline, a: int, b: int, exclude: set[int], cpu: int | None = None) -> dict[int, int]:
    """Who else had the CPU in [a, b), on one CPU if given. Idle threads (priority 0) don't count."""
    return {t: ns for t, ns in tl.runners(a, b, cpu).items() if t not in exclude and tl.base_prio.get(t) != 0}


def _stalled(tl: Timeline, tid: int, a: int, b: int, late: str, waiting_on: str) -> Diagnosis | None:
    """The thread we waited for was 'running' far longer than its usual work: its CPU stalled, not the program."""
    run, usual = tl.time_in(tid, a, b).get(RUNNING, 0), tl.typical_run(tid)
    if usual and run > 10 * usual:
        return Diagnosis("cpu-stall", f"{late}: it waited for {tl.label(tid)}, which was on the CPU for {_ms(run)}, "
                         f"about {run // usual}x its usual {_ms(usual)}. The CPU itself stalled.",
                         [f"{waiting_on} for {_ms(b - a)}",
                          f"{tl.label(tid)} ran {_ms(run)} of that; its median run is {_ms(usual)}"],
                         "Not a scheduling bug in the program. In a VM, the host paused the guest's CPU; on hardware, "
                         "look at interrupt handlers, SMIs or power-management latency.", [tid])
    return None


def _unblocker(tl: Timeline, v: int, blk) -> int | None:
    """Who released the victim at blk.end: the thread running on the CPU that logged the victim's wake-up
    (the kernel logs it on the CPU where the unlock / reply / post happened)."""
    nxt = tl.span_starting(v, blk.end)
    if nxt is not None:
        who = tl.last_runner_before(blk.end, exclude=v, cpu=nxt.cpu)
        if who is not None:
            return who
    return tl.last_runner_before(blk.end, exclude=v)


def diagnose(tl: Timeline, miss: Miss) -> Diagnosis:
    v, a, b = miss.tid, miss.planned_ns, miss.done_ns
    vp = tl.base_prio.get(v, 0)
    V = tl.label(v)
    spent = tl.time_in(v, a, b)
    waits = {s: ns for s, ns in spent.items() if s in (READY, MUTEX, SEM, SEND, REPLY)}
    late = f"{V} finished {miss.late_us / 1000:.2f} ms after its planned start"

    asleep = spent.get(NANOSLEEP, 0)
    TICK = 1_000_000
    if asleep > sum(waits.values()) and asleep > spent.get(RUNNING, 0) and abs(asleep - TICK) < 0.06 * TICK:
        return Diagnosis("tick-slip", f"{late}: it slept exactly one clock tick too long ({_ms(asleep)}). Its "
                         "schedule is drifting against the real tick.",
                         [f"asleep (NANOSLEEP) for {_ms(asleep)} of the cycle: one 1 ms tick",
                          "QNX timers expire on clock ticks, and on a PC the tick is not exactly what ClockPeriod() "
                          "reports (measured on QEMU: 999.76 us). A wake-up planned just after a tick waits for the "
                          "next one."],
                         "Plan each cycle a little before the tick you expect and re-lock the schedule to the tick you "
                         "actually woke on (see Leash's next_release()), or use a period that is a multiple of the "
                         "measured tick.", [v])
    if asleep > sum(waits.values()) and asleep > spent.get(RUNNING, 0):
        return Diagnosis("late-wakeup", f"{late}: it was still asleep. Its timer fired {_ms(asleep)} after the "
                         "planned start, so nothing in its own process delayed it.",
                         [f"asleep (NANOSLEEP) for {_ms(asleep)} of the cycle, running {_ms(spent.get(RUNNING, 0))}",
                          "no thread of the process held it up"],
                         "Timers fire on clock ticks: plan cycles on the tick grid. If it persists, look for interrupt "
                         "load or higher-priority threads in other processes; in a VM, the host can delay the guest.",
                         [v])

    run = spent.get(RUNNING, 0)
    usual = tl.typical_run(v)
    if usual and run > 10 * usual and run >= sum(waits.values()):
        return Diagnosis("cpu-stall", f"{late}: it was on the CPU for {_ms(run)}, about {run // usual}x its usual "
                         f"{_ms(usual)} of work, and no other thread ran. The CPU itself stalled.",
                         [f"running for {_ms(run)} of the cycle; its median run is {_ms(usual)}",
                          "no thread was waiting on it or preempting it"],
                         "Not a scheduling bug in the program. In a VM, the host paused the guest's CPU; on hardware, "
                         "look at interrupt handlers, SMIs or power-management latency.", [v])

    if not waits or run >= sum(waits.values()):
        return Diagnosis("overrun", f"{late}: its own work took too long.",
                         [f"it was running for {_ms(spent.get(RUNNING, 0))} of the cycle"],
                         "Shorten the work done each cycle or lengthen the period.", [v])

    dom = max(waits, key=waits.get)

    if dom == READY:
        ready = [s for s in tl.spans[v] if s.state == READY and s.overlap(a, b)]
        ra, rb = min(s.start for s in ready), max(s.end for s in ready)
        others = _others_running(tl, max(ra, a), min(rb, b), {v}, tl.cpu_of(v, rb))
        if others:
            top = max(others, key=others.get)
            tp = tl.max_prio(top, a, b)
            return Diagnosis(
                "preemption",
                f"{late}: it was ready to run but {tl.label(top)} held the CPU.",
                [f"{V} waited READY for {_ms(waits[READY])}",
                 f"{tl.label(top)} ran for {_ms(others[top])} in that time at priority {tp} (victim: {vp})"],
                f"Lower {tl.names.get(top, 'that thread')}'s priority below {vp}, shorten its bursts, "
                f"or move it to another CPU or adaptive partition.",
                [v, top])

    if dom == SEM:
        blk = max(tl.blocked_intervals(v, SEM, a, b), key=lambda s: s.overlap(a, b))
        wa, wb = max(blk.start, a), min(blk.end, b)
        poster = _unblocker(tl, v, blk)
        if poster is not None:
            pp = tl.base_prio.get(poster, 0)
            p_time = tl.time_in(poster, wa, wb)
            middle = {t: ns for t, ns in _others_running(tl, wa, wb, {v, poster}, tl.cpu_of(poster, wb)).items()
                      if pp < (tl.max_prio(t, wa, wb) or 0) < vp}
            ev = [f"{V} was blocked on a semaphore for {_ms(wb - wa)}",
                  f"{tl.label(poster)} posted it; it ran only {_ms(p_time.get(RUNNING, 0))} of that and sat READY "
                  f"for {_ms(p_time.get(READY, 0))}"]
            fix = ("A semaphore has no owner, so QNX cannot lend the waiter's priority to whoever will post it. "
                   "If it is used as a lock, use a pthread mutex instead (priority inheritance is the QNX default); "
                   "otherwise raise the poster's priority or keep it off this CPU.")
            if middle:
                mid = max(middle, key=middle.get)
                return Diagnosis(
                    "semaphore-inversion",
                    f"{late}: priority inversion through a semaphore. {tl.label(poster)} had to post it, and "
                    f"{tl.label(mid)} kept it off the CPU.",
                    ev + [f"{tl.label(mid)} ran for {_ms(middle[mid])} with a priority between the poster's ({pp}) "
                          f"and the victim's ({vp})",
                          "semaphores never lend priority, so nothing could stop this"],
                    fix, [v, poster, mid])
            return Diagnosis("semaphore-wait", f"{late}: it waited on a semaphore posted late by {tl.label(poster)}.",
                             ev, fix, [v, poster])

    if dom == MUTEX:
        blk = max(tl.blocked_intervals(v, MUTEX, a, b), key=lambda s: s.overlap(a, b))
        wa, wb = max(blk.start, a), min(blk.end, b)
        owner = _unblocker(tl, v, blk)
        if owner is not None:
            op_base = tl.base_prio.get(owner, 0)
            op_max = tl.max_prio(owner, wa, wb) or op_base
            o_time = tl.time_in(owner, wa, wb)
            middle = {t: ns for t, ns in _others_running(tl, wa, wb, {v, owner}, tl.cpu_of(owner, wb)).items()
                      if op_base < (tl.max_prio(t, wa, wb) or 0) < vp}
            if middle and op_max < vp:
                mid = max(middle, key=middle.get)
                return Diagnosis(
                    "inversion",
                    f"{late}: priority inversion. It waited on a mutex held by {tl.label(owner)}, "
                    f"and {tl.label(mid)} kept that owner off the CPU.",
                    [f"{V} was blocked on the mutex for {_ms(wb - wa)}",
                     f"the owner {tl.label(owner)} ran only {_ms(o_time.get(RUNNING, 0))} of that and sat READY for "
                     f"{_ms(o_time.get(READY, 0))}",
                     f"{tl.label(mid)} ran for {_ms(middle[mid])} with a priority between the owner's ({op_base}) "
                     f"and the victim's ({vp})",
                     f"the owner's priority never rose above {op_max}: no priority inheritance on this mutex"],
                    "Give the mutex priority inheritance (PTHREAD_PRIO_INHERIT, the QNX default; look for "
                    "pthread_mutexattr_setprotocol(..., PTHREAD_PRIO_NONE)) or a priority ceiling "
                    "(PTHREAD_PRIO_PROTECT), and keep the critical section short.",
                    [v, owner, mid])
            st = _stalled(tl, owner, wa, wb, late, f"{V} was blocked on the mutex")
            if st:
                st.culprits = [v, owner]
                return st
            return Diagnosis(
                "long-critical-section",
                f"{late}: it waited on a mutex that {tl.label(owner)} held for a long time.",
                [f"{V} was blocked on the mutex for {_ms(wb - wa)}",
                 f"{tl.label(owner)} was running for {_ms(o_time.get(RUNNING, 0))} of that"
                 + (f" (boosted to priority {op_max} by inheritance)" if op_max > op_base else "")],
                "Move work out of the critical section, or split the lock.",
                [v, owner])

    if dom in (SEND, REPLY):
        blk = max([s for s in tl.spans[v] if s.state in (SEND, REPLY) and s.overlap(a, b)],
                  key=lambda s: s.overlap(a, b))
        wa, wb = max(blk.start, a), min(blk.end, b)
        server = _unblocker(tl, v, blk)
        if server is not None:
            sp_max = tl.max_prio(server, wa, wb) or tl.base_prio.get(server, 0)
            s_time = tl.time_in(server, wa, wb)
            others = {t: ns for t, ns in _others_running(tl, wa, wb, {v, server}, tl.cpu_of(server, wb)).items()
                      if (tl.max_prio(t, wa, wb) or 0) > sp_max}
            if others and sp_max < vp:
                mid = max(others, key=others.get)
                return Diagnosis(
                    "ipc-stall",
                    f"{late}: its message to {tl.label(server)} stalled because the server kept its own low "
                    f"priority and {tl.label(mid)} ran first.",
                    [f"{V} was blocked in {dom} for {_ms(wb - wa)}",
                     f"the server ran at priority {sp_max} (the client is {vp}) and sat READY for "
                     f"{_ms(s_time.get(READY, 0))}",
                     f"{tl.label(mid)} ran for {_ms(others[mid])} meanwhile"],
                    "Let the server inherit the client's priority: create the channel without "
                    "_NTO_CHF_FIXED_PRIORITY (QNX message passing then lends the client's priority), "
                    "or raise the server's priority.",
                    [v, server, mid])
            st = _stalled(tl, server, wa, wb, late, f"{V} was blocked in {dom}")
            if st:
                st.culprits = [v, server]
                return st
            return Diagnosis(
                "slow-server",
                f"{late}: {tl.label(server)} took a long time to reply.",
                [f"{V} was blocked in {dom} for {_ms(wb - wa)}",
                 f"the server was running for {_ms(s_time.get(RUNNING, 0))} of that"],
                "Speed up the server's handler or reply earlier and finish the work afterwards.",
                [v, server])

    return Diagnosis("unknown", f"{late}; no single cause stands out.",
                     [f"{s}: {_ms(ns)}" for s, ns in sorted(spent.items(), key=lambda x: -x[1])],
                     "Capture a longer trace around the miss.", [v])


def summarize(tl: Timeline, misses: list[Miss]) -> list[tuple[Diagnosis, int]]:
    """Diagnose every miss and group identical causes: [(example diagnosis, count)], most frequent first."""
    groups: dict[tuple, list[Diagnosis]] = {}
    for m in misses:
        d = diagnose(tl, m)
        groups.setdefault((d.kind, tuple(d.culprits)), []).append(d)
    out = [(max(ds, key=lambda d: len(d.evidence)), len(ds)) for ds in groups.values()]
    return sorted(out, key=lambda x: -x[1])


def kinds(tl: Timeline, misses: list[Miss]) -> Counter:
    return Counter(diagnose(tl, m).kind for m in misses)
