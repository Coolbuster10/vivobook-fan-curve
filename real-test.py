#!/usr/bin/python3 -I
# Copyright (C) 2026 Coolbuster10. Added 2026-12-28. SPDX-License-Identifier: GPL-3.0-or-later
"""./real-test.py   (no sudo in front, it asks for the password itself). 5 minutes: idle, full load, cool down,
then kill -9 under load. Never changes the power profile. Ctrl+C stops the load and hands the fans to ASUS."""
import glob, re, shutil, subprocess, sys, time

IDLE, LOAD, COOL, BEFORE_KILL, AFTER_KILL = 40, 90, 90, 40, 24  # the service would start again 30 s after the kill
TOO_HOT = 98
UNIT, TOOL = "fan-curve.service", "/usr/local/bin/asus-fan-control-ec"
CPU, GPU = ["stress-ng", "--cpu", "0", "--quiet"], ["vkcube", "--present_mode", "0", "--width", "1600", "--height", "1000"]
loads, results, peak_gpu = [], [], 0


def sudo(*command): return subprocess.run(["sudo", *command], capture_output=True, text=True)
def active(): return subprocess.run(["systemctl", "is-active", "--quiet", UNIT]).returncode == 0


def sensors():
    global peak_gpu
    values = {}
    for path in glob.glob("/sys/class/hwmon/hwmon*"):
        name = open(path + "/name").read().strip()
        if name in ("k10temp", "amdgpu"): values[name] = int(open(path + "/temp1_input").read()) // 1000
        if name == "amdgpu": peak_gpu = max(peak_gpu, int(open(path + "/device/gpu_busy_percent").read()))
        if name == "asus": values["rpm"] = int(open(path + "/fan1_input").read())
    return max(values["k10temp"], values["amdgpu"]), values["rpm"]


def look(seconds, phase, service=True):
    """One line every 2 s: (time, hottest °C, rpm, duty %, who controls)."""
    sudo("-v")  # keeps the password valid for the kill at the end
    rows, began = [], time.monotonic()
    while (at := time.monotonic() - began) < seconds:
        temp, rpm = sensors()
        text = subprocess.run(["/usr/local/bin/fan", "status"], capture_output=True, text=True).stdout if service else sudo(TOOL, "fan-speed").stdout
        duty = re.search(r"duty (\d+)%", text)
        who = "curve" if "this curve" in text or "Manual" in text else "ASUS" if "ASUS" in text or "automatic" in text else "?"
        rows.append((at, temp, rpm, int(duty[1]) if duty else None, who))
        print(f"{phase:9} {at:4.0f} s  {temp:3} °C  {rpm:5} rpm  duty {duty[1] if duty else '--':>3}%  {who}", flush=True)
        if temp >= TOO_HOT: sys.exit(f"{temp} °C is too hot, the test was stopped.")
        time.sleep(max(0, 2 - (time.monotonic() - began - at)))
    return rows


def load(on):
    for p in loads: p.terminate(); p.wait()
    loads.clear()
    if on: loads.extend(subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for c in (CPU, GPU) if shutil.which(c[0]))


def result(text, ok): results.append(ok); print(f"  {'PASS' if ok else 'FAIL'}  {text}")


def main():
    if subprocess.run(["sudo", "-v"]).returncode or not shutil.which(CPU[0]): sys.exit("This needs sudo and stress-ng.")
    if sudo("systemctl", "start", UNIT).returncode: sys.exit(f"The service did not start, see: journalctl -u {UNIT}")
    subprocess.run(["/usr/local/bin/fan", "normal"], stdout=subprocess.DEVNULL)
    idle = look(IDLE, "idle"); load(True); hot = look(LOAD, "load"); load(False); cool = look(COOL, "cool down")
    load(True); again = look(BEFORE_KILL, "load")
    sudo("systemctl", "kill", "-s", "KILL", UNIT); print("kill -9"); time.sleep(2); after = look(AFTER_KILL, "killed", service=False)
    load(False)
    drops = [a[3] - b[3] for a, b in zip(cool, cool[1:]) if a[4] == b[4] == "curve"]
    rose = next((r for r in hot if r[2] >= idle[-1][2] + 500), None)
    print("\nResults")
    result(f"idle: {idle[-1][4]} controls at {idle[-1][1]} °C", idle[-1][4] != "?")
    result(f"load: fan 500 rpm faster after {rose[0]:.0f} s at {rose[1]} °C, hottest {max(r[1] for r in hot)} °C, top {max(r[2] for r in hot)} rpm" if rose else "load: the fan did not get faster", bool(rose) and all(r[4] == "curve" for r in hot[-5:]))
    result(f"cool down: duty {cool[0][3]}% -> {cool[-1][3]}%, largest step {max(drops, default=0)}% in 2 s", max(drops, default=0) <= 14 and cool[-1][2] < cool[0][2])
    result("killed under load: ASUS had control after 2 s and kept it", all(r[4] == "ASUS" for r in after) and not active())
    result(f"ASUS runs the fan: {after[-1][2]} rpm at {after[-1][1]} °C, {AFTER_KILL} s after the kill (lowest {min(r[2] for r in after)}, before the kill {again[-1][2]})", again[-1][2] > 0 and after[-1][2] > 0)
    print(f"  {'info  the 80% GPU rule was reached' if peak_gpu > 80 else 'info  the GPU never passed 80% load, so its rule was NOT tested'} ({peak_gpu}%)")
    print("\nPASSED" if all(results) else "\nFAILED, do not enable it at boot. Please open an issue with the whole output.")


try:
    main()
except KeyboardInterrupt:
    print("\nStopped.")
finally:
    load(False)
    sudo("systemctl", "stop", UNIT)
    print("The service is stopped, ASUS controls the fans.")
sys.exit(not results or not all(results))
