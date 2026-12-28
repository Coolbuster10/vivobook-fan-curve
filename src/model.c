/* Copyright (C) 2026 Coolbuster10. Added 2026-12-28.
 * SPDX-License-Identifier: GPL-3.0-or-later
 *
 * Decides on which laptops this program may write to the controller. */
#define _GNU_SOURCE

#include "model.h"

#include "common.h"
#include "util.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

#ifndef DMI
#define DMI             "/sys/class/dmi/id"
#endif
#ifndef VALIDATED_FILE
#define VALIDATED_FILE  "/var/lib/asus-fan-control-ec.validated"
#endif

static bool read_board(char *board, size_t size)
{
    return read_line_file(DMI "/board_name", board, size);
}

bool board_is_tested(void)
{
    char board[64];

    return read_board(board, sizeof board) && !strcmp(board, TESTED_BOARD);
}

/* A BIOS update can change the controller's firmware, so it counts too. */
static bool machine(char *out, size_t size)
{
    char board[64], bios[64];

    if (!read_board(board, sizeof board) ||
        !read_line_file(DMI "/bios_version", bios, sizeof bios))
        return false;
    snprintf(out, size, "%s / %s", board, bios);
    return true;
}

/* Called by fan-info only, with its result. */
void remember_validation(bool validated)
{
    char now[140];
    FILE *f;

    if (!validated) {
        unlink(VALIDATED_FILE);
        return;
    }
    if (!machine(now, sizeof now))
        return;
    f = fopen(VALIDATED_FILE, "w");
    if (!f || fprintf(f, "%s\n", now) < 0)
        printf("Cannot save the result: %s.\n", strerror(errno));
    if (f)
        fclose(f);
}

void allow_writes_or_die(bool untested_model)
{
    char board[64] = "unknown", now[140], validated[140];

    if (board_is_tested())
        return;
    read_board(board, sizeof board);
    if (!untested_model)
        die("This program was tested only on the ASUS " TESTED_BOARD ", and this board is \"%s\".\n"
            "Nothing was sent. Read \"Other models\" in the README first.", board);
    if (!machine(now, sizeof now) ||
        !read_line_file(VALIDATED_FILE, validated, sizeof validated) ||
        strcmp(now, validated) != 0)
        die("fan-info has not said VALIDATED on this board and BIOS version (\"%s\").\n"
            "Nothing was sent.", board);
}
