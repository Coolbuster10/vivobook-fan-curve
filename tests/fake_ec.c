/* Copyright (C) 2026 Coolbuster10. Added 2026-12-28.
 * SPDX-License-Identifier: GPL-3.0-or-later */
/* Replaces src/ec.c in the tests: the controller is a small file, shared by
 * the service, the release command and the test. It touches no port.
 * Bytes: 0 fan count, 1 mode, 2 selected fan, 3-4 duty, 5 failure (1 = dead,
 * 2 = refuses writes). Everything sent is logged to FAKE_EC.log. */
#define _GNU_SOURCE
#include "common.h"
#include "ec.h"
#include "util.h"

#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>

char ec_error[64] = "fake failure";
static volatile unsigned char *st;
static FILE *trace;

unsigned __wrap_geteuid(void);
unsigned __wrap_geteuid(void) { return 0; }

int ec_open(ec_t *e, unsigned cmd_port, unsigned data_port, bool verbose)
{
    char path[300];
    int fd = open(getenv("FAKE_EC"), O_RDWR | O_CLOEXEC);

    (void)e; (void)cmd_port; (void)data_port; (void)verbose;
    only_copy_or_die();
    st = mmap(NULL, 16, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    snprintf(path, sizeof path, "%s.log", getenv("FAKE_EC"));
    trace = fopen(path, "ae");
    if (st == MAP_FAILED || !trace)
        die("no fake controller");
    return 0;
}

void ec_close(ec_t *e) { (void)e; }

int ec_xact(ec_t *e, uint8_t cmd, const uint8_t *p, size_t n, bool want_result,
            uint8_t *out)
{
    struct timespec ts;
    bool write = n == 3 && p[0] == 0x82, read = n == 3 && p[0] == 0x02;
    bool allowed = cmd == 0xDD &&
        ((read && p[1] >= 0x30 && p[1] <= 0x35 && p[2] == 0) ||
         (write && ((p[1] == 0x31 && p[2] <= 1) || (p[1] == 0x32 && p[2] < st[0]) ||
                    (p[1] == 0x35 && p[2] >= 56))));

    (void)e;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    fprintf(trace, "%ld.%03ld %02X %02X %02X %02X%s\n", (long)ts.tv_sec, ts.tv_nsec / 1000000,
            cmd, p[0], n > 1 ? p[1] : 0, n > 2 ? p[2] : 0, allowed ? "" : " FORBIDDEN");
    fflush(trace);
    if (st[5] == 1 || (st[5] == 2 && write)) {
        nsleep(0.3);            /* about what two real timeouts take */
        return -1;
    }
    if (write) {
        if (p[1] == 0x31)
            st[1] = p[2];
        else if (p[1] == 0x32)
            st[2] = p[2];
        else if (st[1])
            st[3 + st[2]] = (unsigned char)(p[2] / 3 * 3);  /* rounds like the real one */
        return 0;
    }
    if (want_result && out) {
        int rpm = st[3 + st[2]] * 30;
        *out = p[1] == 0x33 ? rpm & 255 : p[1] == 0x34 ? rpm >> 8
             : p[1] == 0x35 ? st[3 + st[2]] : p[1] == 0x30 ? st[0] : p[1] == 0x31 ? st[1] : st[2];
    }
    return 0;
}
