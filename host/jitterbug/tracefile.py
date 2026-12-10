"""Read a real QNX kernel trace, as decoded by `traceprinter`, into Jitterbug's records.

Capture on the target (instrumented kernel, the QNX default):
    jb-probe --scenario inversion --duration-s 3 &  tracelogger -w -n 0 -s 1.5 -F1 -F2 -f /tmp/run.kev
Decode on the host (traceprinter ships with QNX SDP 8.0):
    traceprinter -f run.kev > run.txt
Lines we use (format checked against QNX 8.0 traceprinter 1.02):
    TRACE_CYCLES_PER_SEC:: 3194057873
    t:0xffd65a87e0 CPU:01 THREAD          :THRUNNING          pid:2822166 tid:1 priority:10 policy:2
    t:0xffd65ada80 CPU:01 PROCESS         :PROCTHREAD_NAME     (then indented pid:, tid:, name: lines)
    t:0xffd8690100 CPU:00 USREVENT        :EVENT:0            STR:"jb-miss cycle=427 planned=... resp_us=6161", ...
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .model import Miss, StateChange

_EV = re.compile(r"^t:0x([0-9a-f]+) CPU:(\d+) (\S+)\s+:(\S+)\s*(.*)$")
_KV = re.compile(r"(\w+):(-?\d+)")
_MISS = re.compile(r'STR:"jb-miss cycle=(\d+) planned=(-?\d+) resp_us=(\d+)"')
_CPS = re.compile(r"TRACE_CYCLES_PER_SEC::\s*(\d+)")

# QNX thread states (THREAD class event names) -> Jitterbug states. Others keep their name without the TH prefix.
STATES = {"THRUNNING": "RUNNING", "THREADY": "READY", "THMUTEX": "MUTEX", "THSEND": "SEND", "THREPLY": "REPLY",
          "THRECEIVE": "RECEIVE", "THNANOSLEEP": "NANOSLEEP", "THSEM": "SEM"}
SKIP = {"THCREATE", "THDESTROY", "THTRACEBUFFER"}  # not state changes


@dataclass
class Trace:
    events: list[StateChange] = field(default_factory=list)
    misses: list[Miss] = field(default_factory=list)
    names: dict[int, str] = field(default_factory=dict)   # key -> thread name
    keys: dict[tuple[int, int], int] = field(default_factory=dict)  # (pid, tid) -> key
    start_ns: int = 0
    end_ns: int = 0
    probe_pid: int | None = None
    proc_names: dict[int, str] = field(default_factory=dict)  # pid -> process path

    def fill_names(self) -> None:
        """Unnamed threads get 'process/tid' so every row in a report says where it came from."""
        for (pid, tid), k in self.keys.items():
            if k not in self.names:
                proc = self.proc_names.get(pid, f"pid {pid}").rsplit("/", 1)[-1]
                self.names[k] = f"{proc}/{tid}"

    def key(self, pid: int, tid: int) -> int:
        """Timelines are keyed by one integer; QNX tids repeat across processes, so give each (pid, tid) its own."""
        k = self.keys.get((pid, tid))
        if k is None:
            k = self.keys[(pid, tid)] = len(self.keys) + 1
        return k


def parse(text: str, probe_only: bool = True) -> Trace:
    """Parse traceprinter output. With probe_only, keep just the threads of the process that wrote jb-miss markers
    (the probe pins all its threads to one CPU, so the diagnosis compares like with like)."""
    lines = text.splitlines()
    m = _CPS.search(text)
    if not m:
        raise ValueError("not traceprinter output: no TRACE_CYCLES_PER_SEC header")
    cps = int(m.group(1))
    to_ns = lambda cyc: cyc * 1_000_000_000 // cps

    tr = Trace()
    raw: list[tuple[int, int, int, int, str, int | None]] = []
    marker_pid_tid: list[tuple[int, int]] = []
    running_on: dict[int, tuple[int, int]] = {}  # cpu -> (pid, tid) currently running (to attribute user events)
    pending_name: dict | None = None
    first = None
    for ln in lines:
        if pending_name is not None and ln.startswith(" "):
            k, _, v = ln.strip().partition(":")
            pending_name[k] = v
            if pending_name.get("_kind") == "proc" and "name" in pending_name and "pid" in pending_name:
                tr.proc_names[int(pending_name["pid"])] = pending_name["name"]
                pending_name = None
            elif "name" in pending_name and "pid" in pending_name and "tid" in pending_name:
                tr.names[tr.key(int(pending_name["pid"]), int(pending_name["tid"]))] = pending_name["name"]
                pending_name = None
            continue
        pending_name = None
        e = _EV.match(ln)
        if not e:
            continue
        t = to_ns(int(e.group(1), 16))
        first = t if first is None else first
        tr.end_ns = max(tr.end_ns, t)
        cpu, cls, ev, rest = int(e.group(2)), e.group(3), e.group(4), e.group(5)
        if cls == "PROCESS" and ev == "PROCTHREAD_NAME":
            pending_name = {}
        elif cls == "PROCESS" and ev == "PROCCREATE_NAME":
            pending_name = {"_kind": "proc"}
        elif cls == "THREAD" and ev not in SKIP:
            kv = {k: int(v) for k, v in _KV.findall(rest)}
            if "pid" in kv and "tid" in kv:
                state = STATES.get(ev, ev[2:] if ev.startswith("TH") else ev)
                raw.append((t, cpu, kv["pid"], kv["tid"], state, kv.get("priority")))
                if state == "RUNNING":
                    running_on[cpu] = (kv["pid"], kv["tid"])
        elif cls == "USREVENT":
            mm = _MISS.search(rest)
            if mm and cpu in running_on:
                pid, tid = running_on[cpu]
                resp_ns = int(mm.group(3)) * 1000
                marker_pid_tid.append((pid, tid))
                tr.misses.append(Miss(pid, tr.key(pid, tid), t - resp_ns, t))
    tr.start_ns = first or 0
    if marker_pid_tid:
        tr.probe_pid = marker_pid_tid[0][0]
    for t, cpu, pid, tid, state, prio in raw:
        if probe_only and tr.probe_pid is not None and pid != tr.probe_pid:
            continue
        tr.events.append(StateChange(t, cpu, pid, tr.key(pid, tid), state, prio))
    # a miss that started before the trace did can't be explained from it
    tr.misses = [m for m in tr.misses if m.planned_ns >= tr.start_ns]
    tr.fill_names()
    return tr
