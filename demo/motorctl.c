/*
 * A small motor-control system for QNX 8.0, used to show Jitterbug on a program that knows nothing about it.
 * One source, three programs (build with -DROLE_MOTORCTL, -DROLE_ACTUATORD or -DROLE_MAPD):
 *
 *   actuatord   server process. Receives a motor command over QNX message passing and "drives" the motor (~40 us).
 *   motorctl    the controller. Threads:
 *                 ctl-loop   prio 40, every 1 ms: read the latest encoder sample, run a PID step, MsgSend the
 *                            command to actuatord. Deadline: 2 ms after its planned start.
 *                 sensor     prio 35, every 2 ms: read the encoder, store the sample.
 *                 telemetry  prio 12, every ~10 ms: format the recent samples into a log line.
 *               The shared sample buffer is guarded by a lock. --lock sem (the bug) uses a POSIX semaphore, as
 *               ported code often does; --lock mutex uses a pthread mutex (QNX: priority inheritance by default).
 *   mapd        another process: map/path updates, prio 25, a ~6 ms burst of work every ~20 ms.
 *
 * With --lock sem: telemetry takes the lock, mapd's burst arrives and preempts telemetry (25 > 12), and ctl-loop
 * (40) waits on the semaphore for the whole burst. A semaphore has no owner, so QNX can't lend ctl-loop's priority.
 * With --lock mutex: telemetry inherits priority 40 while ctl-loop waits, finishes, and the deadline holds.
 *
 * All threads are pinned to CPU 0 so the interaction is the same on any machine (as on a single-core ECU).
 */
#include <errno.h>
#include <math.h>
#include <pthread.h>
#include <sched.h>
#include <semaphore.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/dispatch.h>
#include <sys/neutrino.h>

#define MS 1000000LL
#define US 1000LL

static int64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000000000 + ts.tv_nsec;
}
static void sleep_until(int64_t t) {
    struct timespec ts = {.tv_sec = t / 1000000000, .tv_nsec = t % 1000000000};
    while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &ts, NULL) == EINTR) {}
}
static inline void busy(int64_t ns) {
    int64_t end = now_ns() + ns;
    while (now_ns() < end) {}
}
static void pin_cpu0(void) {
    unsigned mask = 1;
    ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)mask);
}
static void set_prio(int prio) {
    struct sched_param sp = {.sched_priority = prio};
    pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
}
/* QNX timers fire on the 1 ms tick; start our schedule just before a tick (see jb-probe.c). */
static inline int64_t tick_aligned_start(int64_t period) {
    sleep_until(now_ns() + MS);
    return now_ns() + period - 100 * US;
}

struct motor_cmd { uint16_t type; int32_t torque_mNm; };
#define CMD_TYPE 0x4d43

/* ------------------------------------------------------------------------------------------------ actuatord */
#ifdef ROLE_ACTUATORD
int main(void) {
    pin_cpu0();
    set_prio(30);
    pthread_setname_np(0, "act-server");
    name_attach_t *att = name_attach(NULL, "actuator", 0);
    if (!att) { perror("name_attach"); return 1; }
    printf("actuatord: ready\n");
    fflush(stdout);
    for (;;) {
        union { struct _pulse p; struct motor_cmd c; } msg;
        int rcvid = MsgReceive(att->chid, &msg, sizeof msg, NULL);
        if (rcvid == 0) continue;                       /* pulse */
        if (rcvid < 0) break;
        if (msg.c.type == _IO_CONNECT) { MsgReply(rcvid, EOK, NULL, 0); continue; }
        busy(40 * US);                                  /* write the PWM registers */
        MsgReply(rcvid, EOK, NULL, 0);
    }
    return 0;
}
#endif

/* ------------------------------------------------------------------------------------------------ mapd */
#ifdef ROLE_MAPD
int main(int argc, char **argv) {
    double secs = argc > 1 ? atof(argv[1]) : 10;
    pin_cpu0();
    set_prio(25);
    pthread_setname_np(0, "map-update");
    int64_t end = now_ns() + (int64_t)(secs * 1e9), next = now_ns() + 7 * MS;
    uint32_t rng = 777;
    while (now_ns() < end) {
        sleep_until(next);
        busy(6 * MS);                                   /* re-plan the path over the local map */
        rng = rng * 1664525u + 1013904223u;
        next += 17 * MS + (int64_t)((rng >> 8) % 6000) * US;
    }
    return 0;
}
#endif

/* ------------------------------------------------------------------------------------------------ motorctl */
#ifdef ROLE_MOTORCTL
static int use_sem;
static sem_t sample_sem;
static pthread_mutex_t sample_mtx = PTHREAD_MUTEX_INITIALIZER;
static double samples[256];
static atomic_uint nsamples;
static atomic_bool stop;
static atomic_uint late, cycles;

static void lock(void) {
    if (use_sem) while (sem_wait(&sample_sem) == -1 && errno == EINTR) {}
    else pthread_mutex_lock(&sample_mtx);
}
static void unlock(void) {
    if (use_sem) sem_post(&sample_sem);
    else pthread_mutex_unlock(&sample_mtx);
}

static void *sensor(void *arg) {
    (void)arg;
    pin_cpu0();
    set_prio(35);
    pthread_setname_np(0, "sensor");
    int64_t t = tick_aligned_start(2 * MS);
    for (double angle = 0; !atomic_load(&stop); angle += 0.01) {
        sleep_until(t);
        lock();
        samples[atomic_fetch_add(&nsamples, 1) % 256] = sin(angle);  /* encoder read */
        unlock();
        t += 2 * MS;
    }
    return NULL;
}

static void *telemetry(void *arg) {
    (void)arg;
    pin_cpu0();
    set_prio(12);
    pthread_setname_np(0, "telemetry");
    uint32_t rng = 4242;
    char line[4096];
    while (!atomic_load(&stop)) {
        lock();
        /* format the last samples into a log line (0.6-1.6 ms under the lock: long enough to span a clock tick) */
        rng = rng * 1664525u + 1013904223u;
        int64_t work = 600 * US + (int64_t)((rng >> 8) % 1000) * US, until = now_ns() + work;
        int n = 0;
        while (now_ns() < until) n = snprintf(line, sizeof line, "t=%u s=%.4f", atomic_load(&nsamples), samples[n % 256]);
        unlock();
        rng = rng * 1664525u + 1013904223u;
        sleep_until(now_ns() + 3 * MS + (int64_t)((rng >> 8) % 4000) * US);
    }
    return NULL;
}

int main(int argc, char **argv) {
    double secs = 10;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--lock") && i + 1 < argc) use_sem = !strcmp(argv[++i], "sem");
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) secs = atof(argv[++i]);
        else { fprintf(stderr, "usage: motorctl [--lock sem|mutex] [--seconds N]\n"); return 2; }
    }
    if (use_sem) sem_init(&sample_sem, 0, 1);
    pin_cpu0();
    int coid = name_open("actuator", 0);
    if (coid < 0) { perror("name_open actuator (start actuatord first)"); return 1; }

    pthread_t ts, tt;
    pthread_create(&ts, NULL, sensor, NULL);
    pthread_create(&tt, NULL, telemetry, NULL);

    set_prio(40);
    pthread_setname_np(0, "ctl-loop");
    double integral = 0, prev = 0;
    int64_t t = tick_aligned_start(MS), end = now_ns() + (int64_t)(secs * 1e9), worst = 0;
    while (now_ns() < end) {
        sleep_until(t);
        lock();
        double pos = samples[(atomic_load(&nsamples) + 255) % 256];
        unlock();
        double err = 0.5 - pos;                         /* PID step toward the set point */
        integral += err * 0.001;
        struct motor_cmd cmd = {CMD_TYPE, (int32_t)(1000 * (2.0 * err + 0.5 * integral + 0.1 * (err - prev)))};
        prev = err;
        MsgSend(coid, &cmd, sizeof cmd, NULL, 0);
        int64_t resp = now_ns() - t;
        if (resp > worst) worst = resp;
        if (resp > 2 * MS) atomic_fetch_add(&late, 1);
        atomic_fetch_add(&cycles, 1);
        t += MS;
        while (t < now_ns()) t += MS;
    }
    atomic_store(&stop, true);
    pthread_join(ts, NULL);
    pthread_join(tt, NULL);
    printf("motorctl (--lock %s): %u cycles, %u late (> 2 ms), worst %.2f ms\n", use_sem ? "sem" : "mutex",
           atomic_load(&cycles), atomic_load(&late), worst / 1e6);
    return 0;
}
#endif
