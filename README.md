# Jitterbug: a timing doctor for QNX 8.0

Your 1 kHz control loop usually finishes in 100 µs, but now and then it finishes 5 ms late. Jitterbug tells you why,
in plain words, with the evidence from the kernel trace:

```
[inversion] x4: jb-control (tid 3, prio 40) finished 5.40 ms after its planned start: priority inversion.
It waited on a mutex held by jb-low (tid 1, prio 10), and jb-mid-burner (tid 2, prio 25) kept that owner off the CPU.
    - jb-control was blocked on the mutex for 5.35 ms
    - the owner jb-low ran only 0.01 ms of that and sat READY for 5.34 ms
    - jb-mid-burner ran for 5.34 ms with a priority between the owner's (10) and the victim's (40)
    - the owner's priority never rose above 10: no priority inheritance on this mutex
    fix: Give the mutex priority inheritance (PTHREAD_PRIO_INHERIT, the QNX default ...) or a priority ceiling ...
```

> Status: work in progress for the QNX Global Hackathon (deadline 15 Dec 2026).

## Parts
| Part | Where it runs | What it does |
|---|---|---|
| `probe/jb-probe.c` | QNX target (also builds on Linux) | cyclictest-style latency probe; injects priority inversion, preemption and message-passing stalls on demand; marks each miss in the kernel trace with `trace_logf()` |
| `host/jitterbug/` | Linux / macOS / Windows host | rebuilds each thread's timeline from QNX kernel trace events and diagnoses every deadline miss |
| `host/jitterbug/sim.py` | host | a small fixed-priority scheduler that produces the same events, for testing the diagnoser without hardware |

## Try it now (no QNX needed)
```sh
cd host
python -m jitterbug sim inversion      # priority inversion, diagnosed
python -m jitterbug sim inversion-pi   # the same with priority inheritance: no misses
python -m jitterbug sim hog            # plain preemption by a higher-priority thread
python -m jitterbug sim ipc            # server on a _NTO_CHF_FIXED_PRIORITY channel stalls the client
python -m jitterbug sim ipc-fixed      # normal QNX channel: the server inherits priority, no misses
python -m pytest -q
```

## On QNX
```sh
source ~/qnx800/qnxsdp-env.sh
make -C probe qnx                      # -> probe/jb-probe-x86_64 for the QEMU target
# on the target:
./jb-probe-x86_64 --scenario inversion --duration-s 10
```
Live kernel-trace capture and the dashboard are next.

## Licence
MIT
