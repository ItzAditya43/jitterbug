# Jitterbug: a timing doctor for QNX 8.0

Your 1 kHz control loop usually finishes in 150 µs, but now and then it finishes 6 ms late. Jitterbug reads the QNX
kernel trace and tells you why, in plain words, with the evidence. This is real output from a QNX 8.0 target:

```
22 deadline misses.

[inversion] x20: jb-control (tid 4, prio 40) finished 6.16 ms after its planned start: priority inversion.
It waited on a mutex held by jb-low (tid 2, prio 10), and jb-mid-burner (tid 3, prio 25) kept that owner off the CPU.
    - jb-control (tid 4, prio 40) was blocked on the mutex for 6.01 ms
    - the owner jb-low (tid 2, prio 10) ran only 0.00 ms of that and sat READY for 6.01 ms
    - jb-mid-burner (tid 3, prio 25) ran for 6.01 ms with a priority between the owner's (10) and the victim's (40)
    - the owner's priority never rose above 10: no priority inheritance on this mutex
    fix: Give the mutex priority inheritance (PTHREAD_PRIO_INHERIT, the QNX default; look for
    pthread_mutexattr_setprotocol(..., PTHREAD_PRIO_NONE)) or a priority ceiling (PTHREAD_PRIO_PROTECT) ...

[late-wakeup] x2: jb-control (tid 4, prio 40) finished 3.73 ms after its planned start: it was still asleep.
Its timer fired 3.67 ms after the planned start, so nothing in its own process delayed it.
```

It also writes a one-file HTML report with a colour-coded thread timeline of the worst miss
(examples in [`docs/examples/`](docs/examples/)).

## How it works
1. **`jb-probe`** (C, runs on QNX) is a periodic high-priority thread that measures how late each cycle finishes. It
   can inject the classic real-time bugs on demand, and it writes a `jb-miss` marker into the kernel trace with
   `trace_logf()` for every deadline it misses.
2. **`tracelogger`** (part of QNX) records the instrumented kernel's thread events while the probe runs; **`traceprinter`**
   decodes them on the host.
3. **`jitterbug`** (Python, runs on the host) rebuilds every thread's timeline (running, ready, blocked on a mutex,
   send/reply-blocked, asleep) and, for each miss, splits the victim's late time by state. The biggest share names
   the cause, and the rules check it against the other threads:

| Victim mostly... | Diagnosis | Evidence it checks |
|---|---|---|
| READY | preemption | who held the CPU, at what priority |
| blocked on a MUTEX | priority inversion | the owner sat READY while a middle-priority thread ran, and the owner's priority never rose |
| SEND/REPLY blocked | IPC stall | the server ran below the client's priority (channel made with `_NTO_CHF_FIXED_PRIORITY`) while a middle thread ran |
| still asleep | late wake-up | nothing in the process delayed it: the timer fired late |
| RUNNING | overrun | the cycle's own work was too long |

Every sentence comes with the numbers behind it. No guessing, no model inventing causes.

## Results on QNX 8.0 (x86_64, QEMU/KVM, 2 CPUs), 1.5 s trace per scenario
| Scenario (what the probe injects) | Misses | Jitterbug's diagnosis |
|---|---|---|
| `inversion`: mutex without priority inheritance + a mid-priority CPU burner | 22 | 20 priority inversion, 2 late wake-up |
| `inversion-pi`: same, mutex with `PTHREAD_PRIO_INHERIT` (the QNX default) | 2 | 2 late wake-up |
| `hog`: a thread above the loop's priority burns CPU in bursts | 60 | 60 preemption by jb-hi-hog |
| `ipc`: server on a `_NTO_CHF_FIXED_PRIORITY` channel + mid-priority burner | 61 | 60 IPC stall, 1 late wake-up |
| `ipc-fixed`: normal channel, the server inherits the client's priority | 2 | 2 late wake-up |
| `none` | 1 | 1 late wake-up |

The late wake-ups in the fixed runs come from outside the process (in a VM, most likely the host delaying the
guest); Jitterbug correctly says nothing in the process caused them.

## Run it
No QNX needed (built-in scheduler simulation that emits the same events):
```sh
cd host
python -m jitterbug sim inversion                     # diagnose in the terminal
python -m jitterbug sim inversion --html report.html  # the HTML report
python -m pytest -q                                   # includes two real QNX 8.0 traces
```

On a QNX 8.0 target (the script assumes the `mkqnximage` QEMU image with ssh on localhost:2222):
```sh
source ~/qnx800/qnxsdp-env.sh
make -C probe qnx                                     # -> probe/jb-probe-x86_64
scripts/capture.sh inversion root@127.0.0.1 2222 <ssh key>
# runs the probe with tracelogger on the target, brings back the trace, decodes it, prints the diagnosis
# and writes traces/jb-inversion.html
```
Any traceprinter output works: `python -m jitterbug trace run.txt [--html out.html]`.

## Things learned on real QNX 8.0
- QNX timers expire on the 1 ms clock tick, and QNX 8.0 doesn't allow changing the period (`ClockPeriod()` returns
  "Not supported"). A loop planned just after a tick wakes almost a full tick late on every cycle, so the probe aligns
  its schedule to the tick first.
- With fixed sleep times all the threads lock into step with the tick, and the inversion then shows up in some runs
  and not others. The low-priority thread's timing is randomised (fixed seed) so every run reproduces it.

## Parts
| Part | Runs on | |
|---|---|---|
| `probe/jb-probe.c` | QNX 8.0 (also builds on Linux) | latency probe and fault injector |
| `host/jitterbug/tracefile.py` | host | traceprinter parser |
| `host/jitterbug/diagnose.py` | host | the rules |
| `host/jitterbug/report.py` | host | HTML report |
| `host/jitterbug/sim.py` | host | small fixed-priority scheduler for tests without hardware |
| `scripts/capture.sh` | host | one-command capture from a target |

## Licence
MIT
