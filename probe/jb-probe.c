/*
 * jb-probe: a real-time latency probe and fault injector for QNX 8.0.
 *
 * A periodic high-priority "control loop" thread wakes every --period-us microseconds, does a little work
 * (optionally taking a shared mutex or sending a message to a server thread), and measures two numbers:
 *   wake latency   = how late the thread woke up compared with when it asked to
 *   response time  = time from the planned wake-up to the end of that cycle's work
 * A cycle whose response time is above --deadline-us is a deadline miss.
 *
 * --scenario injects a classic real-time bug so you can see it and its fix:
 *   none          only the probe runs
 *   inversion     low-prio thread holds a mutex, mid-prio thread hogs the CPU, mutex has NO priority inheritance
 *   inversion-pi  the same, but the mutex uses PTHREAD_PRIO_INHERIT (the QNX default): bounded latency
 *   hog           a thread ABOVE the probe's priority burns CPU in bursts (plain preemption)
 *   ipc           the probe sends a request to a low-priority server; on QNX the channel is created with
 *                 _NTO_CHF_FIXED_PRIORITY so the server does NOT inherit the client's priority (the bug)
 *   ipc-fixed     the same, but a normal channel: QNX message passing lends the client's priority (the fix)
 *
 * All threads are pinned to CPU 0 so the scenarios are reproducible on multi-core machines.
 * Output is JSON Lines on stdout: one "report" per second, one "miss" per missed deadline, one "summary" at the end.
 * On QNX every miss is also written into the kernel trace with trace_logf(), so the Jitterbug host tool can line
 * up each miss with the kernel events around it.
 *
 * Builds on QNX 8.0 (qcc) and on Linux (gcc) for development. Linux needs root or CAP_SYS_NICE for SCHED_FIFO;
 * without it the probe still runs, with "rt":false in its output.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <getopt.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifdef __QNXNTO__
#include <sys/neutrino.h>
#include <sys/trace.h>
#else
#include <sys/socket.h>
#endif

/* ---------- configuration ---------- */

enum scenario { SC_NONE, SC_INVERSION, SC_INVERSION_PI, SC_HOG, SC_IPC, SC_IPC_FIXED };
static const char *scenario_names[] = {"none", "inversion", "inversion-pi", "hog", "ipc", "ipc-fixed"};

static struct {
    enum scenario scenario;
    int64_t period_ns, deadline_ns, duration_ns;
    int64_t cs_ns;        /* probe's critical section / request work */
    int64_t low_hold_ns;  /* how long the low thread holds the mutex */
    int64_t burst_ns, burst_every_ns;
    int prio_hi, prio_mid, prio_low;
    int cpu;
} cfg = {
    .scenario = SC_NONE,
    .period_ns = 1000000,       /* 1 ms control loop */
    .deadline_ns = 2000000,     /* must finish within 2 ms of its planned wake-up (QNX timers tick every 1 ms) */
    .duration_ns = 10000000000, /* 10 s */
    .cs_ns = 50000,
    .low_hold_ns = 1500000,  /* spans a clock tick; with inheritance the probe still meets its deadline */
    .burst_ns = 6000000,
    .burst_every_ns = 25000000,
    .prio_hi = 40, .prio_mid = 25, .prio_low = 10,
    .cpu = 0,
};

static atomic_bool stop_flag;
static atomic_bool rt_ok = true;

/* ---------- time helpers ---------- */

static inline int64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}

static inline struct timespec to_ts(int64_t ns) {
    struct timespec ts = {.tv_sec = ns / 1000000000, .tv_nsec = ns % 1000000000};
    return ts;
}

static void sleep_until(int64_t t) {
    struct timespec ts = to_ts(t);
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {}
}

/* Burn CPU for ns nanoseconds (simulates computation; a sleep would give the CPU away). */
static void busy(int64_t ns) {
    int64_t end = now_ns() + ns;
    while (now_ns() < end) {}
}

/* ---------- thread setup ---------- */

static void pin_to_cpu(int cpu) {
#ifdef __QNXNTO__
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)(1u << cpu));
#else
    cpu_set_t set;
    CPU_ZERO(&set);
    CPU_SET(cpu, &set);
    pthread_setaffinity_np(pthread_self(), sizeof set, &set);
#endif
}

struct thread_spec {
    const char *name;
    int prio;
    void *(*fn)(void *);
};

static void *thread_entry(void *arg) {
    struct thread_spec *s = arg;
    pin_to_cpu(cfg.cpu);
    pthread_setname_np(pthread_self(), s->name);
    return s->fn(NULL);
}

/* Start a SCHED_FIFO thread at the given priority; fall back to a normal thread if not permitted. */
static pthread_t spawn(struct thread_spec *s) {
    pthread_t t;
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setinheritsched(&a, PTHREAD_EXPLICIT_SCHED);
    pthread_attr_setschedpolicy(&a, SCHED_FIFO);
    struct sched_param sp = {.sched_priority = s->prio};
    pthread_attr_setschedparam(&a, &sp);
    int err = pthread_create(&t, &a, thread_entry, s);
    if (err == EPERM) {
        atomic_store(&rt_ok, false);
        fprintf(stderr, "jb-probe: no permission for SCHED_FIFO; running %s as a normal thread\n", s->name);
        err = pthread_create(&t, NULL, thread_entry, s);
    }
    if (err) {
        fprintf(stderr, "jb-probe: pthread_create(%s): %s\n", s->name, strerror(err));
        exit(1);
    }
    pthread_attr_destroy(&a);
    return t;
}

/* ---------- shared mutex (inversion scenarios) ---------- */

static pthread_mutex_t shared_mutex;

static void init_shared_mutex(int protocol) {
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    pthread_mutexattr_setprotocol(&ma, protocol);
    pthread_mutex_init(&shared_mutex, &ma);
    pthread_mutexattr_destroy(&ma);
}

/* Low priority: repeatedly takes the mutex and works while holding it. */
static void *low_thread(void *unused) {
    (void)unused;
    /* Hold and rest times vary +-50% (fixed seed, so runs are repeatable). With constant times, all threads lock
     * into step with the 1 ms clock tick and the mid thread's bursts either always or never land while the mutex
     * is held, which made the inversion appear in some runs and not others. */
    uint32_t rng = 12345;
    while (!atomic_load(&stop_flag)) {
        rng = rng * 1664525u + 1013904223u;
        int64_t hold = cfg.low_hold_ns / 2 + (int64_t)((rng >> 8) % (uint32_t)(cfg.low_hold_ns / 1000 + 1)) * 1000;
        pthread_mutex_lock(&shared_mutex);
        busy(hold);
        pthread_mutex_unlock(&shared_mutex);
        rng = rng * 1664525u + 1013904223u;
        sleep_until(now_ns() + cfg.low_hold_ns / 2 + (int64_t)((rng >> 8) % (uint32_t)(cfg.low_hold_ns / 1000 + 1)) * 1000);
    }
    return NULL;
}

/* Burner: wakes every burst_every_ns and burns burst_ns of CPU. Used at mid priority (inversion, ipc)
 * and above the probe's priority (hog). */
static void *burner_thread(void *unused) {
    (void)unused;
    int64_t next = now_ns() + cfg.burst_every_ns / 3;
    while (!atomic_load(&stop_flag)) {
        sleep_until(next);
        busy(cfg.burst_ns);
        next += cfg.burst_every_ns;
    }
    return NULL;
}

/* ---------- request/response server (ipc scenarios) ---------- */

#ifdef __QNXNTO__
static int chid = -1, coid = -1;

static void *server_thread(void *unused) {
    (void)unused;
    char msg[8];
    while (!atomic_load(&stop_flag)) {
        int rcvid = MsgReceive(chid, msg, sizeof msg, NULL);
        if (rcvid <= 0) continue; /* pulse or error */
        busy(cfg.cs_ns);
        MsgReply(rcvid, 0, NULL, 0);
    }
    return NULL;
}

static void ipc_setup(int fixed_priority) {
    chid = ChannelCreate(fixed_priority ? _NTO_CHF_FIXED_PRIORITY : 0);
    coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
}

static void ipc_request(void) {
    char req = 1;
    MsgSend(coid, &req, 1, NULL, 0);
}
#else
/* Linux stand-in for QNX message passing: a socketpair. Linux has no priority lending for this,
 * so on Linux both ipc variants behave like the QNX fixed-priority (buggy) case. */
static int sv[2];

static void *server_thread(void *unused) {
    (void)unused;
    char b;
    while (!atomic_load(&stop_flag)) {
        if (read(sv[1], &b, 1) != 1) break;
        busy(cfg.cs_ns);
        if (write(sv[1], &b, 1) != 1) break;
    }
    return NULL;
}

static void ipc_setup(int fixed_priority) {
    (void)fixed_priority;
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, sv)) { perror("socketpair"); exit(1); }
}

static void ipc_request(void) {
    char b = 1;
    if (write(sv[0], &b, 1) == 1 && read(sv[0], &b, 1) == 1) {}
}
#endif

/* ---------- statistics shared between the probe and the reporter ---------- */

#define HIST_BUCKET_NS 10000 /* 10 us buckets */
#define HIST_BUCKETS 2000    /* up to 20 ms; the last bucket holds everything above */

static struct {
    atomic_uint_fast64_t cycles, misses, overruns;
    atomic_int_fast64_t max_wake_ns, max_resp_ns;
    atomic_uint_fast64_t resp_hist[HIST_BUCKETS];
} st;

/* Single-producer single-consumer ring of misses, so the RT thread never blocks on printing. */
struct miss { uint64_t cycle; int64_t planned_ns, wake_ns, done_ns; };
#define RING 1024
static struct miss ring[RING];
static atomic_uint ring_head, ring_tail;

static void push_miss(struct miss m) {
    unsigned h = atomic_load_explicit(&ring_head, memory_order_relaxed);
    if (h - atomic_load_explicit(&ring_tail, memory_order_acquire) >= RING) return; /* full: drop */
    ring[h % RING] = m;
    atomic_store_explicit(&ring_head, h + 1, memory_order_release);
}

static void atomic_max(atomic_int_fast64_t *a, int64_t v) {
    int64_t cur = atomic_load(a);
    while (v > cur && !atomic_compare_exchange_weak(a, &cur, v)) {}
}

/* ---------- the probe (the "control loop") ---------- */

static void *probe_thread(void *unused) {
    (void)unused;
    int64_t planned = now_ns() + cfg.period_ns;
#ifdef __QNXNTO__
    /* QNX timers expire on clock ticks (1 ms by default, and QNX 8.0 doesn't let us change it). If our planned
     * start falls just after a tick, every wake-up is almost a full tick late, and the run measures that phase
     * instead of the scheduler. So align once: sleep, note when the tick woke us, and plan every cycle to start
     * slightly (align_ns) before a tick. Wake latency then reflects real scheduling delays. */
    {
        const int64_t align_ns = 100000;
        sleep_until(planned);
        planned = now_ns() + cfg.period_ns - align_ns;
    }
#endif
    for (uint64_t cycle = 0; !atomic_load(&stop_flag); cycle++) {
        sleep_until(planned);
        int64_t wake = now_ns();

        switch (cfg.scenario) {
        case SC_INVERSION:
        case SC_INVERSION_PI:
            pthread_mutex_lock(&shared_mutex);
            busy(cfg.cs_ns);
            pthread_mutex_unlock(&shared_mutex);
            break;
        case SC_IPC:
        case SC_IPC_FIXED:
            ipc_request();
            break;
        default:
            busy(cfg.cs_ns);
        }

        int64_t done = now_ns();
        int64_t wake_lat = wake - planned, resp = done - planned;
        atomic_fetch_add(&st.cycles, 1);
        atomic_max(&st.max_wake_ns, wake_lat);
        atomic_max(&st.max_resp_ns, resp);
        int64_t b = resp / HIST_BUCKET_NS;
        atomic_fetch_add(&st.resp_hist[b < HIST_BUCKETS ? b : HIST_BUCKETS - 1], 1);

        if (resp > cfg.deadline_ns) {
            atomic_fetch_add(&st.misses, 1);
            push_miss((struct miss){cycle, planned, wake, done});
#ifdef __QNXNTO__
            /* Marker in the kernel trace: the host lines this up with scheduler events. */
            trace_logf(_NTO_TRACE_USERFIRST, "jb-miss cycle=%llu planned=%lld resp_us=%lld",
                       (unsigned long long)cycle, (long long)planned, (long long)(resp / 1000));
#endif
        }

        planned += cfg.period_ns;
        int64_t t = now_ns();
        if (planned < t) { /* we fell more than a whole period behind: skip missed slots */
            int64_t skipped = (t - planned) / cfg.period_ns + 1;
            atomic_fetch_add(&st.overruns, (uint64_t)skipped);
            planned += skipped * cfg.period_ns;
        }
    }
    return NULL;
}

/* ---------- reporting ---------- */

static int64_t percentile_ns(const uint64_t *h, uint64_t total, double p) {
    if (!total) return 0;
    uint64_t want = (uint64_t)(p * (double)total), seen = 0;
    for (int i = 0; i < HIST_BUCKETS; i++) {
        seen += h[i];
        if (seen > want) return (int64_t)(i + 1) * HIST_BUCKET_NS;
    }
    return (int64_t)HIST_BUCKETS * HIST_BUCKET_NS;
}

static void print_stats(const char *kind, int64_t t0) {
    static uint64_t h[HIST_BUCKETS];
    uint64_t total = 0;
    for (int i = 0; i < HIST_BUCKETS; i++) total += (h[i] = atomic_load(&st.resp_hist[i]));
    printf("{\"type\":\"%s\",\"t_s\":%.3f,\"scenario\":\"%s\",\"rt\":%s,\"cycles\":%llu,\"misses\":%llu,"
           "\"overruns\":%llu,\"max_wake_us\":%.1f,\"max_resp_us\":%.1f,\"p50_resp_us\":%.0f,\"p99_resp_us\":%.0f,"
           "\"p999_resp_us\":%.0f,\"period_us\":%lld,\"deadline_us\":%lld}\n",
           kind, (now_ns() - t0) / 1e9, scenario_names[cfg.scenario], atomic_load(&rt_ok) ? "true" : "false",
           (unsigned long long)atomic_load(&st.cycles), (unsigned long long)atomic_load(&st.misses),
           (unsigned long long)atomic_load(&st.overruns), atomic_load(&st.max_wake_ns) / 1e3,
           atomic_load(&st.max_resp_ns) / 1e3, percentile_ns(h, total, 0.50) / 1e3,
           percentile_ns(h, total, 0.99) / 1e3, percentile_ns(h, total, 0.999) / 1e3,
           (long long)(cfg.period_ns / 1000), (long long)(cfg.deadline_ns / 1000));
}

static void drain_misses(int64_t t0) {
    unsigned t = atomic_load_explicit(&ring_tail, memory_order_relaxed);
    unsigned h = atomic_load_explicit(&ring_head, memory_order_acquire);
    for (; t != h; t++) {
        struct miss m = ring[t % RING];
        printf("{\"type\":\"miss\",\"cycle\":%llu,\"planned_ns\":%lld,\"wake_us\":%.1f,\"resp_us\":%.1f,\"t_s\":%.6f}\n",
               (unsigned long long)m.cycle, (long long)m.planned_ns, (m.wake_ns - m.planned_ns) / 1e3,
               (m.done_ns - m.planned_ns) / 1e3, (m.planned_ns - t0) / 1e9);
    }
    atomic_store_explicit(&ring_tail, t, memory_order_release);
}

/* ---------- main ---------- */

static void on_signal(int sig) { (void)sig; atomic_store(&stop_flag, true); }

static void usage(void) {
    fprintf(stderr,
            "usage: jb-probe [--scenario none|inversion|inversion-pi|hog|ipc|ipc-fixed] [--period-us N]\n"
            "                [--deadline-us N] [--duration-s N] [--prio-hi N] [--prio-mid N] [--prio-low N]\n"
            "                [--hold-us N] [--burst-us N] [--burst-every-us N] [--cs-us N] [--cpu N]\n"
            "                [--tick-us N]   (QNX: set the system clock period for the run, restored on exit)\n");
    exit(2);
}

int main(int argc, char **argv) {
    static struct option opts[] = {
        {"scenario", 1, 0, 's'}, {"period-us", 1, 0, 'p'}, {"deadline-us", 1, 0, 'd'},
        {"duration-s", 1, 0, 'D'}, {"prio-hi", 1, 0, 'H'}, {"prio-mid", 1, 0, 'M'}, {"prio-low", 1, 0, 'L'},
        {"hold-us", 1, 0, 'h'}, {"burst-us", 1, 0, 'b'}, {"burst-every-us", 1, 0, 'e'}, {"cs-us", 1, 0, 'c'},
        {"cpu", 1, 0, 'C'}, {"tick-us", 1, 0, 'T'}, {0, 0, 0, 0}};
    long tick_us = 0;
    int o;
    while ((o = getopt_long(argc, argv, "", opts, NULL)) != -1) {
        switch (o) {
        case 's': {
            int found = 0;
            for (int i = 0; i <= SC_IPC_FIXED; i++)
                if (!strcmp(optarg, scenario_names[i])) { cfg.scenario = i; found = 1; }
            if (!found) usage();
            break;
        }
        case 'p': cfg.period_ns = atoll(optarg) * 1000; break;
        case 'd': cfg.deadline_ns = atoll(optarg) * 1000; break;
        case 'D': cfg.duration_ns = (int64_t)(atof(optarg) * 1e9); break;
        case 'H': cfg.prio_hi = atoi(optarg); break;
        case 'M': cfg.prio_mid = atoi(optarg); break;
        case 'L': cfg.prio_low = atoi(optarg); break;
        case 'h': cfg.low_hold_ns = atoll(optarg) * 1000; break;
        case 'b': cfg.burst_ns = atoll(optarg) * 1000; break;
        case 'e': cfg.burst_every_ns = atoll(optarg) * 1000; break;
        case 'c': cfg.cs_ns = atoll(optarg) * 1000; break;
        case 'C': cfg.cpu = atoi(optarg); break;
        case 'T': tick_us = atol(optarg); break;
        default: usage();
        }
    }
    if (cfg.period_ns <= 0 || cfg.deadline_ns <= 0) usage();

#ifdef __QNXNTO__
    /* Timers fire on clock ticks: with the default tick a 1 ms loop wakes up to a tick late. */
    struct _clockperiod old_tick = {0}, new_tick = {0};
    int tick_set = 0;
    ClockPeriod(CLOCK_REALTIME, NULL, &old_tick, 0);
    if (tick_us > 0) {
        new_tick.nsec = tick_us * 1000;
        tick_set = ClockPeriod(CLOCK_REALTIME, &new_tick, NULL, 0) == 0;
        if (!tick_set) perror("ClockPeriod");
    }
    fprintf(stderr, "jb-probe: clock period %lu ns%s\n", (unsigned long)(tick_set ? new_tick.nsec : old_tick.nsec),
            tick_set ? " (set for this run)" : "");
#else
    (void)tick_us;
#endif
    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN); /* Linux ipc stand-in: a write after shutdown must not kill us */
    setvbuf(stdout, NULL, _IOLBF, 0);
    pin_to_cpu(cfg.cpu);

    static struct thread_spec probe = {"jb-control", 0, probe_thread};
    static struct thread_spec low = {"jb-low", 0, low_thread};
    static struct thread_spec mid = {"jb-mid-burner", 0, burner_thread};
    static struct thread_spec hog = {"jb-hi-hog", 0, burner_thread};
    static struct thread_spec server = {"jb-server", 0, server_thread};
    probe.prio = cfg.prio_hi;
    low.prio = server.prio = cfg.prio_low;
    mid.prio = cfg.prio_mid;
    hog.prio = cfg.prio_hi + 5;

    pthread_t th[4];
    int n = 0;
    switch (cfg.scenario) {
    case SC_INVERSION:
    case SC_INVERSION_PI:
        init_shared_mutex(cfg.scenario == SC_INVERSION ? PTHREAD_PRIO_NONE : PTHREAD_PRIO_INHERIT);
        th[n++] = spawn(&low);
        th[n++] = spawn(&mid);
        break;
    case SC_HOG:
        th[n++] = spawn(&hog);
        break;
    case SC_IPC:
    case SC_IPC_FIXED:
        ipc_setup(cfg.scenario == SC_IPC);
        th[n++] = spawn(&server);
        th[n++] = spawn(&mid);
        break;
    default:
        break;
    }
    th[n++] = spawn(&probe);

    int64_t t0 = now_ns(), end = t0 + cfg.duration_ns, next_report = t0 + 1000000000;
    while (!atomic_load(&stop_flag) && now_ns() < end) {
        sleep_until(now_ns() + 100000000 < next_report ? now_ns() + 100000000 : next_report);
        drain_misses(t0);
        if (now_ns() >= next_report) {
            print_stats("report", t0);
            next_report += 1000000000;
        }
    }
    atomic_store(&stop_flag, true);
    if (cfg.scenario == SC_IPC || cfg.scenario == SC_IPC_FIXED) {
        /* Unblock the server so it can be joined. */
#ifdef __QNXNTO__
        ChannelDestroy(chid);
#else
        shutdown(sv[0], SHUT_RDWR);
#endif
    }
    for (int i = n - 1; i >= 0; i--) pthread_join(th[i], NULL);
    drain_misses(t0);
    print_stats("summary", t0);
#ifdef __QNXNTO__
    if (tick_set) ClockPeriod(CLOCK_REALTIME, &old_tick, NULL, 0);
#endif
    return 0;
}
