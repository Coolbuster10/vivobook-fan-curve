# vivobook-fan-curve (beta)

An earlier and smoother fan curve for the **ASUS Vivobook S14 M5406WA** on Linux.

This is a fork of [Keyitdev/asus-fan-control-ec](https://github.com/Keyitdev/asus-fan-control-ec). Keyitdev found out how to talk to the fan controller and wrote the tool that does it. This fork adds the curve service, the `fan` command and more safety checks. Changed by Coolbuster10 on 2026-12-28 and 2026-12-29.

> [!WARNING]
> **Beta: tested on one laptop only.**
>
> **This program writes to the fan controller of your laptop.** It is unofficial and has nothing to do with ASUS. A mistake can stop the fans or overheat the laptop. There is **no warranty**. You use it at your own risk.

## Features

- A fan curve that starts earlier and changes smoothly, as modes `normal`, `quiet` and `max`. `asus` gives control back.
- New: `custom`, your own curve with 5 or 6 points. The service checks it every time, and `custom` stays on after a restart.
- A command, `fan`, without a password. [Ayuz for the Vivobook](https://github.com/Coolbuster10/Ayuz) has a page for it, where you can drag the points.

## What it fixes

With the ASUS curve the fans react late: they stayed near 3000 rpm until the CPU was at 92 °C, 24 s after the load began. When the laptop cools down they stop completely at about 60 °C. Linux has no setting to change this on this laptop.

The same 5-minute AI job on the GPU, in the "performance" profile:

| | ASUS curve | This curve |
|-|-|-|
| CPU after 30 s | 91 °C | 76 °C |
| CPU, average | 83.5 °C | 78 °C |
| Fan, average | 6560 rpm | 7230 rpm |
| Speed of the job | 41 tokens/s | 41 tokens/s |

So it is cooler and just as fast, but the fans are louder. This was one run each, and the averages are from the last 2 minutes. The run with this curve started cooler (60 instead of 70 °C) with the fans already fast, so the first line looks better than it should.

## Tested on

| Model | BIOS | Result |
|-|-|-|
| ASUS Vivobook S14 M5406WA (Ryzen AI 9 365) | M5406WA.316 | works |

**Waking from sleep was only lightly tested.** After waking, check `fan status` once.

The table above and the test on the real laptop were done with a build from just before the last changes. The faster cool-down, the restart after a crash, the check for other models and the `custom` mode have so far run only against a simulated controller.

## Install

You need `make`, a C compiler, Python 3, systemd and `notify-send`.

```sh
git clone https://github.com/Coolbuster10/vivobook-fan-curve
cd vivobook-fan-curve
make
sudo ./asus-fan-control-ec fan-info    # with the fans spinning; it must say VALIDATED
sudo ./install.sh                      # copies the files, starts nothing
./real-test.py                         # 5 minutes with full load, asks for your password
sudo systemctl enable --now fan-curve  # only if the test ended with PASSED
```

Use `./install.sh`, not `make install`. The second one installs the original service, without this curve.

## Commands

These need no password. Only root and the user who installed the service can use them.

| Command | What it does |
|-|-|
| `fan status` | shows the temperatures, both fan speeds, the duty and who has control |
| `fan normal` | 25% at 50 °C, 32% at 60, 45% at 68, 65% at 75, 80% at 80, 100% from 85 °C |
| `fan quiet` | about 10 °C later, 100% from 90 °C |
| `fan max` | always 100% |
| `fan asus` | the automatic ASUS curve |
| `fan custom` | your own curve |
| `fan curve` | shows your own curve |
| `fan curve 48:22 50:25 60:32 68:45 80:80 85:100` | checks, saves and uses your own curve |

After a restart of the laptop the mode is `normal` again, except that `custom` stays `custom`. Your own curve is saved in `/var/lib/fan-curve/curve`. If it is missing or damaged, `normal` is used.

Your own curve has 5 or 6 points, `°C:%`. The service refuses it unless every point is from 30 to 90 °C and from 22 to 100%, at least 2 °C hotter than the one before and never slower, and the last one is 100%. It checks the saved file again at every start. Below the first point ASUS has control, as with the other curves.

## Give control back to ASUS

- For now: `fan asus`
- Until you start it again: `sudo systemctl stop fan-curve`
- For good: `sudo ./uninstall.sh`. It first checks that ASUS has control, then removes every installed file.

If nothing else helps: shut down, unplug everything, connect the charger and hold the power button for 40 seconds. This resets the controller.

## How it works

The service reads the CPU and GPU temperature from the kernel every 2 seconds and uses the hotter one. It sends the same speed to both fans through the I/O ports 0x25C and 0x25D, with the controller registers 0x30 to 0x35 only. [HOW-IT-WORKS.md](HOW-IT-WORKS.md) by Keyitdev explains these. The power profile is never changed.

- **Speeding up** is quick: a 4-second average, and no waiting from 85 °C. With more than 80% GPU load for 3 seconds the fans run at 55% or more.
- **Slowing down** is gentle: at most 5% every 4 s above 65 °C, 8% every 2 s from 50 to 65 °C, 12% every 2 s below 50 °C. It keeps the speed that 5 °C more would need.

What keeps it safe:

- A duty below 22% is never sent, so it cannot stop a fan. Below 48 °C ASUS has control and may stop the fans.
- Every change is read back. If something else took control, for example a new power profile, it is taken again.
- If a sensor or a write fails, ASUS gets control and you get one message. `fan normal` tries again.
- ASUS gets control when the service stops, crashes or freezes (10 s watchdog), at shutdown and before sleep.
- After a crash the curve starts again after 30 s, at most 3 times an hour.
- Only one copy can use the ports at a time.

## Other models

On any other board the program refuses to write. **Wrong registers can damage a laptop, so do this only if you accept that risk.**

1. `sudo ./asus-fan-control-ec fan-info`, with the fans spinning. This is the only command that may write on an untested board. It reads the fan speeds in two ways and compares them. To do so it writes one register, the fan selector 0x32.
2. If it does not say `VALIDATED`, stop. Every command that writes stays blocked.
3. If it does, `sudo ./install.sh --untested-model` installs the service, and the tool itself needs `--untested-model` for every command that writes. After a BIOS update, run `fan-info` again.

The curve needs the kernel sensors `k10temp` and `amdgpu`, so it works only with AMD processors and AMD graphics.

## Tests

`tests/run.py` runs the real service against a simulated controller and simulated sensors, in about a minute. It needs no root and does not touch the fans.

## License

[GPL-3.0-or-later](LICENSE). Copyright (C) 2026 Keyitdev. Changes copyright (C) 2026 Coolbuster10.

ASUS and Vivobook are trademarks of ASUSTeK Computer Inc. This project is not affiliated with ASUS and contains nothing made by ASUS.
