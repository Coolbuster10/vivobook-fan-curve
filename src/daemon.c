/* Copyright (C) 2026 Coolbuster10. Added 2026-12-28.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * The fan curve service. Temperatures come from hwmon, one duty goes to both
 * fans, and every way out of this file ends with the EC in control again.
 * fan-curve.service covers the ways out that this file cannot see.
 * Changed 2026-12-29: a curve of the user's own, checked and saved here. */
#define _GNU_SOURCE

#include "daemon.h"

#include "curve.h"
#include "ec.h"
#include "fan.h"
#include "healthy.h"
#include "util.h"

#include <errno.h>
#include <glob.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#ifndef HWMON
#define HWMON           "/sys/class/hwmon"
#endif
#ifndef NOTIFY
#define NOTIFY          "/usr/local/lib/fan-curve/notify"
#endif

#define CHECK_EVERY     2       /* seconds; GPU load is sampled every second */
#define HOT             85      /* from here on, do not wait for the average */
#define DROP            5       /* degrees to cool down before slowing down */
#define GPU_BUSY        80
#define GPU_BUSY_FOR    3
#define GPU_PERCENT     55
#define TRIES           3
#define SENSOR_WAIT     20      /* drivers may still be loading at startup */
/* Limits of the user's own curve, together with MIN_PERCENT. */
#define COOLEST         30
#define HOTTEST         90      /* 100% at the latest from here on */
#define APART           2       /* degrees between two points */

/* The first point is where control goes back to ASUS when cooling down, the
 * second, 2 degrees later, is where it is taken when warming up. */
typedef struct {
    const char *name;
    point_t p[7];
} profile_t;

/* The user's own curve has 5 or 6 points, and control is taken at the same
 * distance from its first one. */
typedef struct {
    int n;
    point_t p[6];
} curve_t;

static const profile_t PROFILES[] = {
    { "normal", { {48, 22}, {50, 25}, {60, 32}, {68, 45}, {75, 65}, {80, 80}, {85, 100} } },
    { "quiet",  { {58, 22}, {60, 25}, {70, 32}, {78, 45}, {84, 65}, {87, 80}, {90, 100} } },
    { "max",    { {0} } },
    { "asus",   { {0} } },
    { "custom", { {0} } },      /* its points are in state_t */
};
/* Normal with 6 points: what the user's curve is before it is saved. */
static const curve_t COPY = { 6, { {48, 22}, {50, 25}, {60, 32}, {68, 45}, {80, 80}, {85, 100} } };
/* Slowing down: at most this many percent per so many seconds. */
static const struct { double above; int percent, seconds; } SLOWING[] = {
    { 65, 5, 4 }, { 49.9, 8, 2 }, { -1, 12, 2 },
};
enum { NORMAL, QUIET, MAX, ASUS, CUSTOM, NPROFILES };
#define LENGTH(a) ((int)(sizeof (a) / sizeof (a)[0]))
#define FEWEST 5

typedef struct {
    hy_t *h;
    int count;
    int profile;
    bool released;              /* the EC confirmed that it is in control */
    bool notified;
    int percent;                /* what we last set; only valid if !released */
    double changed;             /* when percent last changed */
    int busy_samples;           /* in a row, one per second */
    int previous;               /* the reading before this one, 0 = none */
    curve_t custom;             /* always passed parse_curve */
    bool saved;                 /* and is on the disk */
    char fault[160];
    char cpu[300], gpu[300], busy[300];
} state_t;

static volatile sig_atomic_t stop_flag;

static void on_stop(int sig)
{
    (void)sig;
    stop_flag = 1;
}

static double now(void)
{
    struct timespec ts;

    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + (double)ts.tv_nsec / 1e9;
}

static void tell_systemd(const char *text)
{
    const char *path = getenv("NOTIFY_SOCKET");
    struct sockaddr_un to = { .sun_family = AF_UNIX };
    size_t len = path ? strlen(path) : 0;
    int fd;

    if (!len || len >= sizeof to.sun_path)
        return;
    memcpy(to.sun_path, path, len);
    if (path[0] == '@')
        to.sun_path[0] = '\0';
    fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0)
        return;
    if (sendto(fd, text, strlen(text), MSG_NOSIGNAL, (struct sockaddr *)&to,
               (socklen_t)(offsetof(struct sockaddr_un, sun_path) + len)) < 0)
        printf("Cannot reach systemd: %s.\n", strerror(errno));
    close(fd);
}

/* --- sensors ------------------------------------------------------------ */

static bool find_sensors(state_t *s)
{
    glob_t g;
    size_t i;

    s->cpu[0] = s->gpu[0] = s->busy[0] = '\0';
    if (glob(HWMON "/hwmon*", 0, NULL, &g))
        return false;
    for (i = 0; i < g.gl_pathc; i++) {
        const char *dir = g.gl_pathv[i];
        char path[300], name[64], label[64];

        snprintf(path, sizeof path, "%s/name", dir);
        if (!read_line_file(path, name, sizeof name))
            continue;
        snprintf(path, sizeof path, "%s/temp1_label", dir);
        if (!read_line_file(path, label, sizeof label))
            continue;
        if (!strcmp(name, "k10temp") && !strcmp(label, "Tctl")) {
            snprintf(s->cpu, sizeof s->cpu, "%s/temp1_input", dir);
        } else if (!strcmp(name, "amdgpu") && !strcmp(label, "edge")) {
            snprintf(s->gpu, sizeof s->gpu, "%s/temp1_input", dir);
            snprintf(s->busy, sizeof s->busy, "%s/device/gpu_busy_percent", dir);
        }
    }
    globfree(&g);
    return s->cpu[0] && s->gpu[0];
}

static bool read_number(const char *path, int low, int high, int *out)
{
    char text[32], *end;
    int i;

    for (i = 0; i < 2; i++) {
        if (i)
            nsleep(0.05);
        if (read_line_file(path, text, sizeof text)) {
            long v = strtol(text, &end, 10);
            if (end != text && !*end && v >= low && v <= high) {
                *out = (int)v;
                return true;
            }
        }
    }
    return false;
}

static bool read_temps(const state_t *s, int *cpu, int *gpu)
{
    if (!read_number(s->cpu, 1000, 125000, cpu) ||
        !read_number(s->gpu, 1000, 125000, gpu))
        return false;
    *cpu = (*cpu + 500) / 1000;
    *gpu = (*gpu + 500) / 1000;
    return true;
}

/* --- fans --------------------------------------------------------------- */

static bool holds(state_t *s)
{
    int idx, duty, mode;

    for (idx = 0; idx < s->count; idx++)
        if (readback(s->h, idx, &duty, &mode) || mode != 1 ||
            !duty_close(duty, percent_to_duty(s->percent)))
            return false;
    return true;
}

static bool drive(state_t *s, int percent)
{
    int i, idx;

    if (percent != s->percent || s->released)
        s->changed = now();
    s->percent = imax(MIN_PERCENT, imin(100, percent));
    s->released = false;
    for (i = 0; i < TRIES; i++) {
        for (idx = 0; idx < s->count; idx++)
            if (apply_duty(s->h, idx, percent_to_duty(s->percent), ORDER_MODE_FIRST))
                break;
        if (idx == s->count && holds(s))
            return true;
    }
    return false;
}

static void notify(state_t *s, const char *text)
{
    printf("%s\n", text);
    if (s->notified)
        return;
    s->notified = true;
    if (fork() == 0) {
        signal(SIGCHLD, SIG_DFL);
        execl(NOTIFY, NOTIFY, text, (char *)NULL);
        _exit(127);
    }
}

static void release(state_t *s)
{
    if (s->released)
        return;
    s->released = release_to_ec(s->h, s->count) != APPLY_FAILED;
    s->previous = 0;
}

/* ASUS keeps control until the user picks a mode again. */
static void fail(state_t *s, const char *what)
{
    char text[256];

    snprintf(s->fault, sizeof s->fault, "%s", what);
    s->profile = ASUS;
    release(s);
    snprintf(text, sizeof text, "%s. %s Use \"fan normal\" to try again.", what,
             s->released ? "ASUS controls the fans now."
                         : "ASUS has NOT confirmed control yet.");
    notify(s, text);
}

/* --- curve -------------------------------------------------------------- */

/* Reads "48:22 50:25 ..." into p. Everything that becomes the user's curve goes
 * through here, from the socket and from the disk. Returns what is wrong, or NULL. */
static const char *parse_curve(const char *text, curve_t *c)
{
    static const char form[] = "a curve is 5 or 6 points like 48:22, and nothing else";
    point_t *p = c->p;
    int i, used;

    for (i = 0, c->n = 0; !c->n; i++) {
        used = 0;
        if (i == LENGTH(c->p) ||
            sscanf(text, "%3d:%3d%n", &p[i].temp, &p[i].percent, &used) != 2 || !used)
            return form;
        text += used;
        if (*text == '\0')
            c->n = i + 1;
        else if (*text++ != ' ')
            return form;
        if (p[i].temp < COOLEST || p[i].temp > HOTTEST)
            return "every temperature must be from 30 to 90 °C";
        if (p[i].percent < MIN_PERCENT || p[i].percent > 100)
            return "every speed must be from 22 to 100%";
        if (i && p[i].temp < p[i - 1].temp + APART)
            return "every point must be at least 2 °C hotter than the one before";
        if (i && p[i].percent < p[i - 1].percent)
            return "the speed must never fall as it gets hotter";
    }
    if (c->n < FEWEST)
        return form;
    return p[c->n - 1].percent == 100 ? NULL : "the last point must be 100%";
}

static void print_curve(const curve_t *c, char *out, size_t size)
{
    size_t n = 0;
    int i;

    for (i = 0; i < c->n; i++)
        n += (size_t)snprintf(out + n, size - n, "%d:%d%s", c->p[i].temp, c->p[i].percent,
                              i < c->n - 1 ? " " : "\n");
}

static bool state_file(char *path, size_t size, const char *name)
{
    const char *dir = getenv("STATE_DIRECTORY");

    return dir && snprintf(path, size, "%s/%s", dir, name) < (int)size;
}

/* The old file stays until the new one is complete on the disk. */
static bool save_curve(const curve_t *c)
{
    char path[200], fresh[200], text[128];
    bool ok;
    FILE *f;

    if (!state_file(path, sizeof path, "curve") || !state_file(fresh, sizeof fresh, "curve.new") ||
        !(f = fopen(fresh, "we")))
        return false;
    print_curve(c, text, sizeof text);
    ok = fputs(text, f) >= 0 && !fflush(f) && !fsync(fileno(f));
    return !fclose(f) && ok && !rename(fresh, path);
}

/* Without a valid saved curve there is only a copy of normal to begin with. */
static void load_curve(state_t *s)
{
    char path[200], text[128];
    const char *wrong;

    if (state_file(path, sizeof path, "curve") && read_line_file(path, text, sizeof text)) {
        wrong = parse_curve(text, &s->custom);
        s->saved = !wrong;
        if (!wrong)
            return;
        printf("The saved curve is not used: %s.\n", wrong);
    }
    s->custom = COPY;
}

static int curve_at(const point_t *p, int n, double temp)
{
    int i;

    if (temp <= p[0].temp)
        return p[0].percent;
    for (i = 1; i < n; i++)
        if (temp < p[i].temp)
            return (int)(p[i - 1].percent + (temp - p[i - 1].temp) *
                         (p[i].percent - p[i - 1].percent) /
                         (p[i].temp - p[i - 1].temp) + 0.5);
    return p[n - 1].percent;
}

static bool gpu_busy(const state_t *s)
{
    return s->busy_samples > GPU_BUSY_FOR;      /* 4 samples span 3 s */
}

static void control(state_t *s)
{
    const bool own = s->profile == CUSTOM;
    const point_t *p = own ? s->custom.p : PROFILES[s->profile].p;
    const int n = own ? s->custom.n : LENGTH(PROFILES[0].p);
    int cpu, gpu, raw, floor, up, down, want, i = 0;
    double temp;

    if (s->profile == ASUS) {
        release(s);
        if (!s->released)
            notify(s, "The fan controller did not confirm that ASUS is in control. Still trying.");
        return;
    }
    if (!read_temps(s, &cpu, &gpu)) {
        fail(s, "A temperature sensor failed");
        return;
    }
    raw = imax(cpu, gpu);
    temp = raw >= HOT || !s->previous ? raw : (raw + s->previous) / 2.0;
    s->previous = raw;
    floor = gpu_busy(s) ? GPU_PERCENT : 0;

    if (s->profile == MAX) {
        want = 100;
    } else if (s->released) {
        if (temp < p[0].temp + APART && !floor)
            return;
        want = imax(curve_at(p, n, temp), floor);
    } else {
        /* Slow down only to what a temperature DROP degrees higher needs. */
        bool cool = temp < p[0].temp && !floor;
        up = imax(curve_at(p, n, temp), floor);
        down = cool ? MIN_PERCENT : imax(curve_at(p, n, temp + DROP), floor);
        while (temp <= SLOWING[i].above)
            i++;
        want = s->percent;
        if (want < up) {
            want = up;
        } else if (now() - s->changed >= SLOWING[i].seconds - 0.1) {
            if (cool && want <= MIN_PERCENT) {
                release(s);
                if (!s->released)
                    fail(s, "The fan controller did not accept the hand-over");
                return;
            }
            if (want > down)
                want = imax(down, want - SLOWING[i].percent);
        }
    }

    if (!s->released && want == s->percent) {
        if (holds(s))
            return;
        printf("The fans were not at our setting any more, taking control again.\n");
    }
    if (!drive(s, want))
        fail(s, "The fan controller did not accept a setting");
}

static void sample_gpu(state_t *s)
{
    int busy;

    if (s->profile == ASUS)
        return;
    if (!read_number(s->busy, 0, 100, &busy))
        fail(s, "The GPU load sensor failed");
    else
        s->busy_samples = busy > GPU_BUSY ? imin(s->busy_samples + 1, 1000) : 0;
}

/* --- commands ----------------------------------------------------------- */

static void status(state_t *s, char *out, size_t size)
{
    int cpu, gpu, i, duty = 0, mode = 0, rpm[MAX_FANS] = {0};
    size_t n;
    bool ok = true;

    n = (size_t)snprintf(out, size, "Mode:  %s%s%s%s\n", PROFILES[s->profile].name,
                         s->fault[0] ? " (" : "", s->fault, s->fault[0] ? ")" : "");
    if (read_temps(s, &cpu, &gpu))
        n += (size_t)snprintf(out + n, size - n, "Temp:  CPU %d °C, GPU %d °C\n", cpu, gpu);
    else
        n += (size_t)snprintf(out + n, size - n, "Temp:  unreadable\n");
    for (i = 0; i < s->count; i++)
        ok = ok && !readback(s->h, i, &duty, &mode) && !hy_rpm(s->h, &rpm[i]);
    if (!ok)
        snprintf(out + n, size - n, "Fans:  unreadable\n");
    else if (s->count > 1)
        snprintf(out + n, size - n, "Fans:  %d and %d rpm, duty %d%%, controlled by %s\n",
                 rpm[0], rpm[1], duty_to_percent(duty), mode ? "this curve" : "ASUS");
    else
        snprintf(out + n, size - n, "Fans:  %d rpm, duty %d%%, controlled by %s\n",
                 rpm[0], duty_to_percent(duty), mode ? "this curve" : "ASUS");
}

static int profile_named(const char *word)
{
    int i;

    for (i = 0; i < NPROFILES; i++)
        if (!strcmp(word, PROFILES[i].name))
            return i;
    return -1;
}

static const char *mode_file(void)
{
    static char path[200];

    snprintf(path, sizeof path, "%s/mode", getenv("RUNTIME_DIRECTORY"));
    return path;
}

/* Kept in /run, so that the mode survives sleep but not a reboot. Only the
 * user's own curve comes back after a reboot too, with a file on the disk. */
static void remember(int profile)
{
    FILE *f = fopen(mode_file(), "w");
    char path[200];

    if (!f || fprintf(f, "%s\n", PROFILES[profile].name) < 0)
        printf("Cannot save the mode: %s.\n", strerror(errno));
    if (f)
        fclose(f);
    if (!state_file(path, sizeof path, "custom-mode"))
        return;
    if (profile != CUSTOM) {
        unlink(path);
    } else {
        f = fopen(path, "we");
        if (!f)
            printf("Cannot save the mode: %s.\n", strerror(errno));
        else
            fclose(f);
    }
}

static int remembered(const state_t *s)
{
    char word[16], path[200];
    int i = read_line_file(mode_file(), word, sizeof word) ? profile_named(word) : -1;

    if (i < 0 && state_file(path, sizeof path, "custom-mode") && !access(path, F_OK))
        i = CUSTOM;
    return i < 0 || (i == CUSTOM && !s->saved) ? NORMAL : i;
}

static void use(state_t *s, int profile)
{
    if (profile == CUSTOM && !s->saved) {
        printf("There is no saved curve, so normal is used.\n");
        profile = NORMAL;
    }
    printf("Mode: %s\n", PROFILES[profile].name);
    s->profile = profile;
    s->fault[0] = '\0';
    s->notified = false;
    s->busy_samples = 0;
    remember(profile);
    if (profile != ASUS)
        find_sensors(s);
    control(s);
}

/* Returns why the curve was refused, or NULL when it is saved and in use. */
static const char *use_curve(state_t *s, const char *text)
{
    curve_t fresh;
    const char *wrong = parse_curve(text, &fresh);

    if (wrong)
        return wrong;
    if (!save_curve(&fresh))
        return "it could not be saved";
    s->custom = fresh;
    s->saved = true;
    use(s, CUSTOM);
    return NULL;
}

static void serve(state_t *s, int listener)
{
    struct timeval patience = { .tv_usec = 200000 };
    char word[128] = "", reply[512] = "Unknown word.\n";
    int fd = accept4(listener, NULL, NULL, SOCK_CLOEXEC), profile;
    const char *wrong;
    ssize_t n;

    if (fd < 0)
        return;
    setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &patience, sizeof patience);
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &patience, sizeof patience);
    n = recv(fd, word, sizeof word, 0);
    word[n > 0 && n < (ssize_t)sizeof word ? n : 0] = '\0';     /* too long: unknown */
    profile = profile_named(word);
    if (!strcmp(word, "curve")) {
        print_curve(&s->custom, reply, sizeof reply);
        if (!s->saved)
            strcat(reply, "Not saved yet, this is a copy of normal.\n");
    } else if (!strncmp(word, "curve ", 6)) {
        wrong = use_curve(s, word + 6);
        if (wrong)
            snprintf(reply, sizeof reply, "Refused: %s.\n", wrong);
        else
            status(s, reply, sizeof reply);
    } else if (profile >= 0 || !strcmp(word, "status")) {
        if (profile >= 0)
            use(s, profile);
        status(s, reply, sizeof reply);
        if (profile == CUSTOM && !s->saved)
            strncat(reply, "Note:  no curve of your own is saved, so normal is used. See \"fan curve\".\n",
                    sizeof reply - strlen(reply) - 1);
    }
    if (send(fd, reply, strlen(reply), MSG_NOSIGNAL) < 0)
        printf("A client left before the answer.\n");
    close(fd);
}

/* Only root and the user who installed this may send commands. */
static int open_socket(void)
{
    const char *dir = getenv("RUNTIME_DIRECTORY"), *id = getenv("FAN_UID");
    struct sockaddr_un addr = { .sun_family = AF_UNIX };
    char *end;
    long uid = id ? strtol(id, &end, 10) : -1;
    mode_t mask;
    int fd;

    if (!dir || uid < 0 || end == id || *end)
        die("RUNTIME_DIRECTORY or FAN_UID is missing, start this with fan-curve.service.");
    if (snprintf(addr.sun_path, sizeof addr.sun_path, "%s/socket", dir) >=
        (int)sizeof addr.sun_path)
        die("RUNTIME_DIRECTORY is too long.");
    unlink(addr.sun_path);
    fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC | SOCK_NONBLOCK, 0);
    mask = umask(0177);
    if (fd < 0 || bind(fd, (struct sockaddr *)&addr, sizeof addr) ||
        chown(addr.sun_path, (uid_t)uid, (gid_t)-1) || listen(fd, 4))
        die("Cannot open %s: %s.", addr.sun_path, strerror(errno));
    umask(mask);
    return fd;
}

int cmd_daemon(args_t *a)
{
    state_t s = { .released = false };
    struct sigaction sa = { .sa_handler = on_stop };
    ec_t ec;
    hy_t h = { .ec = &ec, .gap = a->gap };
    struct pollfd p = { .events = POLLIN };
    double next;
    int i, second = 0;

    setvbuf(stdout, NULL, _IOLBF, 0);
    sigaction(SIGINT, &sa, NULL);
    sigaction(SIGTERM, &sa, NULL);
    sigaction(SIGHUP, &sa, NULL);
    signal(SIGCHLD, SIG_IGN);

    ec_open(&ec, a->cmd_port, a->data_port, a->verbose);
    p.fd = open_socket();
    s.h = &h;
    s.count = fan_count_or_default(&h);
    if (!s.count)
        die("Fan count from 0x30 is implausible, refusing to run.");
    load_curve(&s);
    s.profile = remembered(&s);
    for (i = 0; !find_sensors(&s) && i < SENSOR_WAIT && !stop_flag; i++)
        nsleep(1);
    release(&s);                /* start from a known state */
    tell_systemd("READY=1");
    printf("Started, mode %s.\n", PROFILES[s.profile].name);

    next = now();
    while (!stop_flag) {
        double left = next - now();

        if (left > 0) {
            if (poll(&p, 1, (int)(left * 1000) + 1) > 0)
                serve(&s, p.fd);
        } else {
            bool was_busy = gpu_busy(&s);

            next = left < -1 ? now() + 1 : next + 1;
            sample_gpu(&s);
            if (second++ % CHECK_EVERY == 0 || (gpu_busy(&s) && !was_busy))
                control(&s);
        }
        tell_systemd("WATCHDOG=1");
    }

    s.released = false;         /* confirm it once more, whatever we believe */
    release(&s);
    printf(s.released ? "Stopped, ASUS controls the fans.\n"
                      : "Stopped, but ASUS did not confirm control.\n");
    ec_close(&ec);
    return s.released ? 0 : 1;
}
