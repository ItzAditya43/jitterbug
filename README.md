# Jitterbug: why did my QNX thread miss its deadline?

Your 1 kHz control loop usually finishes in 80 µs, but now and then it finishes 6 ms late. Jitterbug reads the
QNX kernel trace and tells you why, in one sentence, with the evidence and the fix. It works on **any program**: give
it the trace, the thread's name and its deadline. No code changes, no instrumentation library.

![Jitterbug report for the motor-control demo](docs/report-motor-sem.png)

```
$ python -m jitterbug trace motor.txt --thread ctl-loop --deadline-us 2000 --html report.html
ctl-loop (tid 1, prio 40): 2441 cycles, period 999 us, deadline 2000 us
9 deadline misses.

[semaphore-inversion] x9: ctl-loop (tid 1, prio 40) finished 6.08 ms after its planned start: priority inversion
through a semaphore. telemetry (tid 3, prio 12) had to post it, and map-update (tid 1, prio 25) kept it off the CPU.
    - ctl-loop (tid 1, prio 40) was blocked on a semaphore for 6.01 ms
    - telemetry (tid 3, prio 12) posted it; it ran only 0.00 ms of that and sat READY for 6.01 ms
    - map-update (tid 1, prio 25) ran for 5.96 ms with a priority between the poster's (12) and the victim's (40)
    - semaphores never lend priority, so nothing could stop this
    fix: A semaphore has no owner, so QNX cannot lend the waiter's priority to whoever will post it. If it is used
    as a lock, use a pthread mutex instead (priority inheritance is the QNX default) ...
```

That's real output from QNX 8.0: `map-update` is in a different process from the control loop.

**New to QNX real-time?** The [codelab](docs/codelab.md) takes you from a free licence to a fixed deadline in an hour.
**Live reports:** [motor demo, bug](https://itzaditya43.github.io/jitterbug/examples/motor-sem.html) ·
[fixed](https://itzaditya43.github.io/jitterbug/examples/motor-mutex.html) ·
[all examples](docs/examples/).

## How it works
1. **Record.** QNX's `tracelogger -w` records the instrumented kernel's thread events (QNX's default kernel is the
   instrumented one); `traceprinter` decodes them on the host.
2. **Rebuild.** Jitterbug rebuilds every thread's timeline on every CPU: running, ready, blocked on a mutex or
   semaphore, send/reply-blocked, asleep. Threads that QNX doesn't log (such as tracelogger's own) are closed off
   when another thread takes their CPU.
3. **Find the cycles.** For the thread you name, each cycle starts when its sleep ends and finishes when it sleeps
   again. The period is measured from the trace and the planned starts are put on that grid, so a late release
   counts too.
4. **Explain each late cycle.** Split the late time by state; the biggest share names the cause, and the rules check
   it against the other threads on the same CPU:

| The late thread was mostly... | Diagnosis | What Jitterbug checks |
|---|---|---|
| READY | preemption | who held its CPU, at what priority |
| blocked on a MUTEX | priority inversion | the owner sat READY while a middle-priority thread ran, and its priority never rose |
| blocked on a SEMAPHORE | semaphore inversion | the same, through a lock the kernel can't boost (no owner) |
| SEND/REPLY blocked | IPC stall | the server ran below the client's priority (`_NTO_CHF_FIXED_PRIORITY`) while a middle thread ran |
| still asleep | late wake-up | nothing in the system held it up: the timer fired late |
| RUNNING | overrun | its own work took too long |

The thread that unblocked the victim (lock owner, poster, server) is the one running on the CPU that logged the
victim's wake-up. Every sentence comes with the numbers behind it; nothing is guessed.

5. **Report.** A one-file HTML post-mortem: the verdict, the chain of blame with priorities, a logic-analyzer view
   of each missed cycle on the 1 ms tick grid, every cycle's response time against the deadline, the evidence and
   the fix.

## Results on QNX 8.0 (x86_64, QEMU/KVM, 2 CPUs)
**The motor-control demo** ([`demo/`](demo/)): three processes, a 1 kHz control loop, a sensor thread, a telemetry
logger sharing a lock with them, an actuator server over QNX message passing, and a path-planning process.

| Lock | `motorctl`'s own count (5 s) | Jitterbug on a 2.5 s trace |
|---|---|---|
| POSIX semaphore (the bug) | 24-27 late, worst 10-11 ms | 9 of 9 misses: semaphore inversion (ctl-loop ← telemetry ← map-update) |
| pthread mutex (the fix) | 2 late (VM host noise), worst 5 ms | no misses |

**Fault injection** ([`probe/`](probe/)), 1.5 s traces, diagnosed from the thread's own events (all processes):

| Scenario | Misses | Diagnosis |
|---|---|---|
| `inversion`: mutex without priority inheritance + mid-priority burner | 20 | 20 priority inversion |
| `inversion-pi`: same mutex with `PTHREAD_PRIO_INHERIT` (QNX default) | 0 | |
| `hog`: a higher-priority thread burns the CPU | 60 | 60 preemption by jb-hi-hog |
| `ipc`: server channel with `_NTO_CHF_FIXED_PRIORITY` + mid-priority burner | 60 | 60 IPC stall |
| `ipc-fixed`: normal channel, the server inherits the client's priority | 0 | |
| `none` | 0 | |

## Run it
No QNX needed (built-in scheduler simulation, and the tests include real QNX 8.0 traces):
```sh
cd host
python -m jitterbug sim inversion --html report.html
python -m pytest -q
```

On QNX 8.0 (see the [codelab](docs/codelab.md) for setting up SDP 8.0 and a QEMU target):
```sh
source ~/qnx800/qnxsdp-env.sh
make -C demo && scripts/demo.sh sem root@127.0.0.1 2222 <ssh key>   # run, trace, decode, diagnose
# your own program: record with tracelogger -w, decode with traceprinter, then
python -m jitterbug trace run.txt --thread <thread name> --deadline-us <N> --html report.html
```

## Things learned on real QNX 8.0
- Timers expire on the 1 ms clock tick, and QNX 8.0 doesn't allow changing it (`ClockPeriod()`: "Not supported").
  A loop planned just after a tick wakes almost a full tick late every cycle, so the demo and the probe align their
  schedule to the tick.
- With fixed timings every thread locks into step with the tick and an inversion appears in some runs and not
  others. The demo's background threads vary their timing (fixed seed), as real ones do.
- `tracelogger` doesn't log its own threads' state changes, so a naive timeline shows it "running" for the whole
  trace and blames it for everything. Jitterbug ends a thread's run when another thread starts on that CPU.

## Parts
| Part | Runs on | |
|---|---|---|
| `host/jitterbug/` | host (Linux, macOS, Windows) | parser, timelines, cycle finder, rules, HTML report, simulator |
| `demo/motorctl.c` | QNX 8.0 | the motor-control demo (`motorctl`, `actuatord`, `mapd`) |
| `probe/jb-probe.c` | QNX 8.0 (also Linux) | fault injector and latency probe |
| `scripts/` | host | `demo.sh`, `capture.sh` (run + trace + diagnose on a target), `run_vm.sh` (boot a QEMU image) |
| `docs/codelab.md` | | step-by-step tutorial |

## Licence
MIT
