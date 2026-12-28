/* Copyright (C) 2026 Coolbuster10. Added 2026-12-28.
 * SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef AFC_MODEL_H
#define AFC_MODEL_H

#include <stdbool.h>

bool board_is_tested(void);
void remember_validation(bool validated);
void allow_writes_or_die(bool untested_model);

#endif
