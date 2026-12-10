# Codelab: find out why your QNX control loop missed its deadline

**Time:** about 60 minutes (most of it is the one-off SDP download).
**You will need:** a Linux PC (x86_64) with QEMU, Python 3.10+, and a free myQNX account.
**You will learn:**
- how QNX schedules threads (fixed priorities, preemption, the 1 ms clock tick);
- why priority inversion happens, and how QNX mutexes and message passing prevent it (and when they don't);
- how to record the kernel's own view of your program with `tracelogger` and read it with `traceprinter`;
- how to let Jitterbug turn a trace into a plain-English answer.

You'll run a small motor-control system on QNX 8.0, watch its 1 kHz control loop miss deadlines, find the cause
from the kernel trace, fix one line, and prove the fix.

---

## 1. Get QNX SDP 8.0 (free for non-commercial use)

1. Create a myQNX account at <https://www.qnx.com/account/login.html> (**Register Now**). QNX emails you a
   confirmation key; enter it on the activation page.
2. Request the free licence at <https://www.qnx.com/products/everywhere/>: tick the licence agreement, **Submit**.
   Within a few minutes it appears in the myQNX License Manager (<https://www.qnx.com/account/dashboard/>). Click
   **Accept License**, then the product's **Users** field, **Deploy**, enter your own email, **Save**.
3. Download **QNX Software Center** for Linux from <https://www.qnx.com/download/group.html?programid=29178> and run
   it (`chmod +x qnx-setup-*.run && ./qnx-setup-*.run`). Read and accept the licence when asked.
4. Install SDP 8.0 from the command line (the GUI works too):

```sh
CLT=~/qnx/qnxsoftwarecenter/qnxsoftwarecenter/qnxsoftwarecenter_clt   # adjust to where you installed it
$CLT -myqnx.user YOUR_EMAIL -myqnx.password 'YOUR_PASSWORD' -addLicenseKey YOUR_LICENSE_KEY
$CLT -myqnx.user YOUR_EMAIL -myqnx.password 'YOUR_PASSWORD' -installBaseline com.qnx.qnx800 -destination ~/qnx800
source ~/qnx800/qnxsdp-env.sh       # do this in every new terminal: puts qcc, mkqnximage, traceprinter on PATH
```

The licence key is shown when you click the serial number in the License Manager. The install is about 3.6 GB.

## 2. Boot QNX 8.0 in QEMU

`mkqnximage` builds a ready-to-boot QNX image. Give it an ssh key so you can log in as root:

```sh
git clone https://github.com/ItzAditya43/jitterbug && cd jitterbug
ssh-keygen -q -t ed25519 -N '' -f ~/.ssh/qnx_vm
mkdir -p ~/qnxvm && cd ~/qnxvm
mkqnximage --type=qemu --arch=x86_64 --ssh-ident=$HOME/.ssh/qnx_vm.pub --cpu=2 --ram=1G --noprompt
cd - && scripts/run_vm.sh ~/qnxvm &          # headless; ssh forwarded to localhost:2222
ssh -i ~/.ssh/qnx_vm -p 2222 -o StrictHostKeyChecking=no root@127.0.0.1 uname -a
# QNX noname 8.0.0 ... x86pc x86_64
```

`mkqnximage`'s own `--run` uses a network bridge, which needs root. `scripts/run_vm.sh` uses QEMU's user-mode
networking instead, so nothing on your PC needs changing.

> The image boots the **instrumented kernel** (`procnto-smp-instr`) by default. That's what makes kernel tracing
> possible, and it's cheap enough that QNX ships it as the default.

## 3. Meet the motor controller

[`demo/motorctl.c`](../demo/motorctl.c) builds three programs:

| Program | Thread | Priority | Does |
|---|---|---|---|
| `motorctl` | `ctl-loop` | 40 | every 1 ms: read the latest encoder sample, run a PID step, send the command to the actuator. **Must finish within 2 ms.** |
| | `sensor` | 35 | every 2 ms: read the encoder, store the sample |
| | `telemetry` | 12 | every few ms: format recent samples into a log line (0.6-1.6 ms) |
| `actuatord` | `act-server` | 30 | QNX message-passing server: receives a command, drives the motor |
| `mapd` | `map-update` | 25 | another process: a 6 ms burst of path planning every ~20 ms |

The samples are shared, so they're guarded by a lock. The bug is one that turns up in real code ported from other
systems: the lock is a **POSIX semaphore** (`--lock sem`). Build and run it:

```sh
make -C demo                                   # qcc -Vgcc_ntox86_64 ... -> demo/motorctl, actuatord, mapd
scp -O -i ~/.ssh/qnx_vm -P 2222 demo/{motorctl,actuatord,mapd} root@127.0.0.1:/tmp/
ssh -i ~/.ssh/qnx_vm -p 2222 root@127.0.0.1 \
  'cd /tmp; ./actuatord & sleep .3; ./mapd 6 & ./motorctl --lock sem --seconds 5; slay actuatord mapd'
# motorctl (--lock sem): 4856 cycles, 24 late (> 2 ms), worst 10.43 ms
```

Twenty-four cycles finished over 2 ms late, some by 10 ms. In a real motor that's a jolt. Why?

## 4. Record what the kernel saw

`tracelogger` records the instrumented kernel's events. We want thread state changes (running, ready, blocked on
what), so we ask for **wide** events (`-w`, includes priorities) and switch off the noisy kernel-call and interrupt
classes (`-F1 -F2`):

```sh
ssh -i ~/.ssh/qnx_vm -p 2222 root@127.0.0.1 'cd /tmp; ./actuatord & sleep .3; ./mapd 5 &
  ./motorctl --lock sem --seconds 4 & sleep .7
  tracelogger -w -n 0 -s 2.5 -F1 -F2 -f /tmp/motor.kev; wait $!; slay actuatord mapd'
# (scripts/demo.sh does the same but traces the whole run, so every late cycle is covered)
scp -O -i ~/.ssh/qnx_vm -P 2222 root@127.0.0.1:/tmp/motor.kev .
traceprinter -f motor.kev > motor.txt       # traceprinter ships with SDP and runs on Linux
```

`motor.txt` is about 80,000 lines like these:

```
t:0xd089d435f00 CPU:00 THREAD :THRUNNING  pid:5746712 tid:1 priority:40 policy:2
t:0xd089d449560 CPU:00 THREAD :THSEM      pid:5746712 tid:1 priority:40 policy:2
t:0xd089d4499a0 CPU:00 THREAD :THREADY    pid:5746712 tid:3 priority:12 policy:2
```

Every line is a thread changing state, with the time (CPU cycles), the CPU, the process, the thread and its
priority at that moment. Everything you need is in here, but nobody wants to read it by hand.

## 5. Ask Jitterbug

Jitterbug only needs the trace, the thread's name and its deadline. It finds `ctl-loop`'s cycles from its own
sleep/wake events (no changes to the program) and explains each late one:

```sh
cd host
python -m jitterbug trace ../motor.txt --thread ctl-loop --deadline-us 2000 --html ../motor.html
```

```
ctl-loop (tid 1, prio 40): 3338 cycles, period 999 us, deadline 2000 us
28 deadline misses.

[semaphore-inversion] x23: ctl-loop (tid 1, prio 40) finished 6.08 ms after its planned start: priority inversion
through a semaphore. telemetry (tid 3, prio 12) had to post it, and map-update (tid 1, prio 25) kept it off the CPU.
    - ctl-loop (tid 1, prio 40) was blocked on a semaphore for 6.01 ms
    - telemetry (tid 3, prio 12) posted it; it ran only 0.00 ms of that and sat READY for 6.01 ms
    - map-update (tid 1, prio 25) ran for 5.96 ms with a priority between the poster's (12) and the victim's (40)
    - semaphores never lend priority, so nothing could stop this
```

Open `motor.html` for the full report: the verdict, the chain of blame, and a logic-analyzer view of each missed
cycle on the 1 ms tick grid.

![report](report-motor-sem.png)

### What happened, step by step
1. `telemetry` (12) takes the semaphore to format a log line.
2. `mapd`'s burst arrives. `map-update` (25) outranks `telemetry` (12), so QNX preempts `telemetry`, **still holding
   the semaphore**.
3. `ctl-loop` (40) wakes, calls `sem_wait()` and blocks.
4. Now the highest-priority thread in the system waits for the lowest, and the lowest can't run because a middle one
   has the CPU. That's **priority inversion**: `ctl-loop` effectively runs at priority 12 for 6 ms.

### Why a mutex would have saved it
A QNX mutex knows its **owner**. When `ctl-loop` (40) blocks on a mutex that `telemetry` (12) owns, the kernel
raises `telemetry` to 40 until it unlocks (**priority inheritance**, on by default for every QNX mutex). `map-update`
(25) can no longer preempt it, `telemetry` finishes its 1 ms of work and `ctl-loop` gets the lock.
A semaphore is just a counter: it has no owner, so the kernel has nobody to boost.

## 6. Fix it and prove it

The fix is one line: use the mutex (`--lock mutex` switches `lock()`/`unlock()` from `sem_wait`/`sem_post` to
`pthread_mutex_lock`/`unlock`).

```sh
scripts/demo.sh mutex root@127.0.0.1 2222 ~/.ssh/qnx_vm     # runs, traces, decodes and diagnoses in one go
# motorctl (--lock mutex): 3487 cycles, 3 late (> 2 ms), worst 4.84 ms
# ctl-loop (tid 1, prio 40): 3487 cycles, period 999 us, deadline 2000 us
# 3 deadline misses.
# [late-wakeup] x3: ctl-loop ... it was still asleep. Its timer fired 4.86 ms after the planned start ...
```

(`scripts/demo.sh sem ...` does the same for the bug.) The inversion is gone. The three cycles that are still late
were asleep when they should have been running: their timer fired late. Nothing in the program caused that; on a VM
it's the host briefly pausing the guest, and Jitterbug says so rather than blaming a thread.

## 7. Two more ways to miss a deadline

`probe/jb-probe.c` injects the classic cases on purpose, so you can see each one in a trace:

```sh
make -C probe qnx
scripts/capture.sh ipc root@127.0.0.1 2222 ~/.ssh/qnx_vm
scripts/capture.sh ipc-fixed root@127.0.0.1 2222 ~/.ssh/qnx_vm
```

- **`ipc`**: the control loop `MsgSend()`s to a low-priority server. Normally QNX makes the server run at the
  *client's* priority while it handles the message, so message passing doesn't invert priorities. But this
  server's channel was created with `_NTO_CHF_FIXED_PRIORITY`, which turns that off. Jitterbug reports an
  **IPC stall**. `ipc-fixed` uses a normal channel: no misses.
- **`hog`**: a thread *above* the loop's priority burns the CPU. That's not a bug in the locking, it's plain
  **preemption**, and the fix is a priority or CPU budget decision (for example an adaptive partition).

## 8. Something QNX taught me along the way: the clock tick

QNX timers expire on the system clock tick (1 ms by default). A loop that plans its next wake-up for *just after* a
tick sleeps until the following one, almost 1 ms late, every single cycle. On QNX 8.0 you can't shrink the tick
(`ClockPeriod()` returns "Not supported"), so both `jb-probe` and `motorctl` line their schedule up with the tick
before they start:

```c
sleep_until(now_ns() + MS);              /* wake on a tick                     */
planned = now_ns() + period - 100 * US;  /* then plan each cycle just before one */
```

The same tick also made the first version of this demo misbehave in a subtler way: every thread woke on a tick, so
they fell into lock-step and the inversion happened in some runs and never in others. Real systems don't stay in
lock-step, so the demo threads vary their timing slightly (with a fixed seed, so every run is repeatable).

## Recap
- Highest priority READY thread runs; a lower one holding something you need can stall you (inversion).
- QNX mutexes inherit priority by default; **semaphores can't**; message passing lends the client's priority unless
  the channel says `_NTO_CHF_FIXED_PRIORITY`.
- `tracelogger -w` + `traceprinter` give you the kernel's own timeline. Jitterbug reads it for you:
  `python -m jitterbug trace run.txt --thread <name> --deadline-us <N> --html report.html`.
