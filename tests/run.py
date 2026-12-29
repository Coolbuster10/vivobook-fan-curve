#!/usr/bin/python3 -I
# Copyright (C) 2026 Coolbuster10. Added 2026-12-28. SPDX-License-Identifier: GPL-3.0-or-later
"""Runs the real unit, scripts and "fan" command under the user's own systemd, with a fake controller
and fake sensors. No sudo, no ports. The parts are independent and run at the same time, in about a minute."""
import glob, mmap, os, re, shutil, signal, socket, subprocess, sys, tempfile, time

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
RUN = os.environ["XDG_RUNTIME_DIR"]
PART = sys.argv[1] if len(sys.argv) > 1 else ""
NAME = f"fan-curve-test-{PART}"
UNIT = f"{RUN}/systemd/user/{NAME}.service"
T = tempfile.mkdtemp(prefix="fan-test-") if PART else ""
SC = ["systemctl", "--user"]
OPTION = " --untested-model" if PART == "other_model" else ""
failed = []


def put(path, text, mode=0o644):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".new", "w") as f: f.write(text)
    os.chmod(path + ".new", mode); os.replace(path + ".new", path)


def adapt(name):
    text = open(f"{REPO}/service/{name}").read()
    for a, b in (("/usr/local/bin", T), ("/usr/local/lib/fan-curve", T), ("/run/fan-curve-asleep", f"{T}/asleep"), ("/run/fan-curve/", f"{RUN}/{NAME}/"),
                 ("RuntimeDirectory=fan-curve", f"RuntimeDirectory={NAME}"), ("StateDirectory=fan-curve", f"Environment=STATE_DIRECTORY={T}/state"), ("fan-curve.service", f"{NAME}.service"), ("systemctl ", "systemctl --user "),
                 ("Nice=-10\n", ""), ("OOMScoreAdjust=-900\n", ""), ("@UID@", f"{os.getuid()}\nEnvironment=FAKE_EC={T}/ec"), (" @OPTION@", OPTION)):
        text = text.replace(a, b)
    return text


def temps(cpu, gpu=40, busy=5):
    put(f"{T}/hwmon/hwmon1/temp1_input", f"{cpu * 1000}\n"); put(f"{T}/hwmon/hwmon2/temp1_input", f"{gpu * 1000}\n")
    put(f"{T}/hwmon/hwmon2/device/gpu_busy_percent", f"{busy}\n")


def tool(*words): return subprocess.run([f"{T}/asus-fan-control-ec", *words], env={"FAKE_EC": f"{T}/ec"}, capture_output=True, text=True)
def refused(*words):
    before = trace(); r = tool(*words); return r.returncode == 1 and "Nothing was sent" in r.stderr and trace() == before


def window(offset, *values):
    """Bytes in the memory window that the controller shares with the system."""
    with open(f"{T}/mem", "r+b") as f: f.seek(0xFEDD8000 + offset); f.write(bytes(values))


def pct(): return [round(ec[i] * 100 / 255) for i in (3, 4)]
def near(want): return ec[1] == 1 and all(abs(p - want) <= 2 for p in pct())
def fan(words): return subprocess.run([f"{T}/fan", *words.split()], capture_output=True, text=True)
def notes(): return open(f"{T}/notes").read().splitlines()
def pid(): return int(subprocess.check_output(SC + ["show", "-P", "MainPID", NAME]))
def trace(): return open(f"{T}/ec.log").read().splitlines()


def check(name, condition, seconds=0.0):
    """Passes as soon as the condition holds, at the latest after these seconds."""
    began = time.monotonic()
    while not (ok := condition()) and time.monotonic() - began < seconds: time.sleep(0.05)
    print(f"{'ok  ' if ok else 'FAIL'} {name} ({time.monotonic() - began:.1f} s, mode {ec[1]}, duty {pct()})", flush=True)
    if not ok: failed.append(name)


def start(mode="normal"):
    put(f"{T}/notes", "")
    subprocess.run(SC + ["reset-failed", NAME], capture_output=True)
    subprocess.run(SC + ["start", NAME], check=True)
    fan(mode)


def prepare():
    global ec
    flags = [f'-DHWMON="{T}/hwmon"', f'-DNOTIFY="{T}/notify"', f'-DLOCK_FILE="{T}/lock"', f'-DDMI="{T}/dmi"', f'-DVALIDATED_FILE="{T}/validated"', f'-DMEM_FILE="{T}/mem"', f"-I{REPO}/src", "-O2", "-Wall", "-Wextra", "-Werror", "-std=c11", "-Wl,--wrap=geteuid"]
    sources = [f for f in glob.glob(f"{REPO}/src/*.c") if not f.endswith("/ec.c")] + [f"{REPO}/tests/fake_ec.c"]
    subprocess.run(["cc", *flags, "-o", f"{T}/asus-fan-control-ec", *sources], check=True)
    for name in ("fan", "stopped", "sleep"): put(f"{T}/{name}", adapt(name), 0o755)
    put(f"{T}/notify", f'#!/bin/sh\necho "$1" >> {T}/notes\n', 0o755)
    put(f"{T}/hwmon/hwmon1/name", "k10temp\n"); put(f"{T}/hwmon/hwmon1/temp1_label", "Tctl\n")
    put(f"{T}/hwmon/hwmon2/name", "amdgpu\n"); put(f"{T}/hwmon/hwmon2/temp1_label", "edge\n")
    with open(f"{T}/ec", "wb") as f: f.write(bytes([2, 0, 0, 90, 90] + [0] * 11))
    f = open(f"{T}/ec", "r+b"); ec = mmap.mmap(f.fileno(), 16)
    with open(f"{T}/mem", "wb") as f: f.truncate(0xFEDD9000)
    put(f"{T}/ec.log", ""); put(f"{T}/dmi/board_name", "M5406WA\n"); put(f"{T}/dmi/bios_version", "BIOS.1\n")
    os.mkdir(f"{T}/state"); temps(45); put(UNIT, adapt("fan-curve.service")); subprocess.run(SC + ["daemon-reload"], check=True)



def heat():
    start()
    time.sleep(3); quiet = len(trace()); time.sleep(5)
    check("cool: ASUS has control and the ports stay silent", lambda: ec[1] == 0 and len(trace()) == quiet)
    temps(60); check("60 °C: 32% on both fans", lambda: near(32), 5)
    temps(40, 68); check("the GPU is the hotter one, 68 °C: 45%", lambda: near(45), 5)
    temps(86); check("86 °C: 100% at the next check, no averaging", lambda: near(100), 2.6)


def cooling():
    temps(86); start(); check("86 °C: 100%", lambda: near(100), 5)
    temps(70); begin, lowest = time.monotonic(), 100
    while time.monotonic() - begin < 13: lowest = min(lowest, *pct()); time.sleep(0.1)
    check(f"cooling: at most 5% every 4 s (100% -> {lowest}% in 13 s)", lambda: 79 <= lowest <= 91)
    temps(75); check("cooling stops at what 75 °C needs, 65% to 80%", lambda: near(80), 30)


def slowing(temp, seconds, step):
    """100% at 86 °C, then a drop to temp: returns the duty after these seconds and the largest step."""
    temps(86); start(); check("86 °C: 100%", lambda: near(100), 5)
    temps(temp); time.sleep(4.5); begin, seen = time.monotonic(), [pct()[0]]
    while time.monotonic() - begin < seconds:
        if pct()[0] != seen[-1]: time.sleep(0.3); seen.append(pct()[0])
        time.sleep(0.05)
    steps = [a - b for a, b in zip(seen, seen[1:])]; print(f"    {seen}")
    check(f"{temp} °C: about {step}% every 2 s, never more", lambda: ec[1] == 1 and len(steps) in (seconds // 2, seconds // 2 + 1) and all(abs(s - step) <= 2 for s in steps))


def cooling_warm(): slowing(60, 8, 8)


def cooling_cool():
    slowing(49, 8, 12)
    temps(86); fan("normal"); check("86 °C again: 100%", lambda: near(100), 5)
    temps(45); check("45 °C: from 100% to ASUS within 24 s", lambda: ec[1] == 0, 24)


def gpu_and_takeover():
    start()
    temps(45, busy=95)
    check("GPU busy while cold: 55%", lambda: near(55), 5.5)
    ec[1] = 0; ec[3] = ec[4] = 90; check("ASUS took control back: taken again", lambda: near(55), 2.6)
    ec[3] = 30; check("somebody changed one duty: corrected", lambda: near(55), 2.6)
    temps(45); check("cold again: slows down, then hands over", lambda: ec[1] == 0, 45)


def commands_and_sleep():
    start()
    fan("max"); check("fan max: 100% at once", lambda: near(100))
    fan("asus"); check("fan asus: ASUS has control", lambda: ec[1] == 0)
    temps(70); fan("quiet"); check("fan quiet at 70 °C: 32%", lambda: near(32), 3)
    answer = fan("status"); print("    " + answer.stdout.replace("\n", "\n    ").rstrip())
    check("fan status", lambda: re.search(r"quiet[\s\S]*CPU 70 °C, GPU 40 °C[\s\S]*and \d+ rpm, duty 3\d%, controlled by this curve", answer.stdout) and answer.returncode == 0)
    check("other words are refused", lambda: fan("set 0").returncode != 0 and fan("faster").returncode != 0)
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(f"{RUN}/{NAME}/socket"); s.sendall(b"max; set 0"); check("also without the fan command", lambda: s.recv(99) == b"Unknown word.\n")
    check("the socket belongs to one user only", lambda: os.stat(f"{RUN}/{NAME}/socket").st_mode & 0o777 == 0o600)
    second = subprocess.run([f"{T}/asus-fan-control-ec", "set", "100"], env={"FAKE_EC": f"{T}/ec"}, capture_output=True, text=True)
    check("a second copy is refused", lambda: second.returncode == 1 and "Another copy" in second.stderr and near(32))

    # sleep: the mode must survive
    subprocess.run([f"{T}/sleep", "pre", "suspend"]); check("before sleep: ASUS has control", lambda: ec[1] == 0 and pid() == 0)
    subprocess.run([f"{T}/sleep", "post", "suspend"]); check("after waking: quiet again", lambda: near(32), 5)
    subprocess.run(SC + ["stop", NAME]); check("stop: ASUS has control, no message", lambda: ec[1] == 0 and not notes())
    subprocess.run([f"{T}/sleep", "pre", "suspend"]); subprocess.run([f"{T}/sleep", "post", "suspend"]); time.sleep(1)
    check("a stopped service is not started by waking", lambda: pid() == 0)


def custom_curve():
    copy, mine = "48:22 50:25 60:32 68:45 80:80 85:100", "40:22 50:30 60:50 70:60 80:70 90:100"
    saved = f"{T}/state/curve"
    temps(70); start()
    check("without a saved curve it is a copy of normal", lambda: fan("curve").stdout.splitlines()[0] == copy and "Not saved" in fan("curve").stdout and not os.path.exists(saved))
    answer = fan("custom"); check("fan custom without a saved curve: normal, and it says so", lambda: "Mode:  normal\n" in answer.stdout and "Note:" in answer.stdout and answer.returncode == 0)
    answer = fan(f"curve {mine}"); check("70 °C: my curve runs at once, 60%", lambda: "custom" in answer.stdout and answer.returncode == 0 and near(60), 3)
    check("it is saved", lambda: open(saved).read().strip() == mine and fan("curve").stdout.strip() == mine)
    bad = {"below 22%": mine.replace("40:22", "40:21"), "0%": mine.replace("40:22", "40:0"), "negative": mine.replace("40:22", "40:-5"), "above 100%": mine.replace("90:100", "90:101"),
           "not 100% at 90 °C": mine.replace("90:100", "90:99"), "100% only at 91 °C": mine.replace("90:100", "91:100"), "slower when hotter": mine.replace("60:50", "60:29"),
           "not hotter": mine.replace("60:50", "50:50"), "too close": mine.replace("60:50", "51:50"), "4 points": "40:22 50:30 60:50 90:100", "7 points": "40:22 45:25 50:30 60:50 70:60 80:70 90:100", "words": mine.replace("40", "x"),
           "something after it": mine + "; set 0", "a space after it": mine + " ", "nothing": "", "too long": mine + " " * 200}
    for name, points in bad.items():
        with socket.socket(socket.AF_UNIX) as c:
            c.connect(f"{RUN}/{NAME}/socket"); c.sendall(f"curve {points}".encode()); reply = c.recv(999).decode()
        check(f"refused: {name}", lambda: reply.startswith(("Refused: ", "Unknown")) and open(saved).read().strip() == mine and near(60)); print("    " + reply.strip())
    check("the fan command reports a refusal", lambda: fan("curve 1:1").returncode == 1)
    temps(90); check("90 °C: 100%", lambda: near(100), 3)
    five = "40:22 50:30 60:50 70:60 90:100"; fan(f"curve {five}"); check("5 points are enough", lambda: open(saved).read().strip() == five and near(100), 3); fan(f"curve {mine}")
    temps(41); fan("asus"); fan("custom"); time.sleep(3); check("41 °C: still ASUS", lambda: ec[1] == 0); temps(43); check("2 °C above the first point: my curve", lambda: near(24), 5)


def custom_restart():
    mine, saved = "40:22 50:30 60:50 70:60 80:70 90:100", f"{T}/state/curve"
    def reboot(change=lambda: None):
        subprocess.run(SC + ["stop", NAME]); shutil.rmtree(f"{RUN}/{NAME}", ignore_errors=True); change(); subprocess.run(SC + ["start", NAME])
    temps(70); start(); fan(f"curve {mine}")
    subprocess.run(SC + ["restart", NAME]); check("a restart keeps the curve and the mode", lambda: near(60) and "custom" in fan("status").stdout, 5)
    subprocess.run([f"{T}/sleep", "pre", "suspend"]); subprocess.run([f"{T}/sleep", "post", "suspend"]); check("sleep too", lambda: near(60) and "custom" in fan("status").stdout, 5)
    reboot(); check("a reboot too", lambda: near(60) and "custom" in fan("status").stdout, 5)
    fan("quiet"); reboot(); check("another mode is normal again after a reboot, as before", lambda: "Mode:  normal\n" in fan("status").stdout and near(50), 5)
    fan("custom"); check("fan custom: back to my curve", lambda: "custom" in fan("status").stdout and (near(60) or near(64)), 12)
    os.chmod(f"{T}/state", 0o500); fan("max"); check("a curve that cannot be saved is refused", lambda: "could not be saved" in fan(f"curve {mine}").stdout and near(100)); os.chmod(f"{T}/state", 0o700)
    for name, change in (("damaged", lambda: put(saved, mine.replace("90:100", "90:30") + "\n")), ("missing", lambda: os.remove(saved))):
        fan(f"curve {mine}"); reboot(change); check(f"the saved curve is {name}: normal", lambda: "Mode:  normal\n" in fan("status").stdout and "Not saved" in fan("curve").stdout and near(50), 5)


def sensors():
    for name, path in (("CPU sensor", "hwmon1/temp1_input"), ("GPU load sensor", "hwmon2/device/gpu_busy_percent")):
        temps(80); start(); check("80 °C: 80%", lambda: near(80), 5)
        os.remove(f"{T}/hwmon/{path}"); check(f"{name} gone: ASUS has control", lambda: ec[1] == 0, 3.5)
        time.sleep(5); check("one message", lambda: len(notes()) == 1); print("    " + "\n    ".join(notes()))
        check("fan status shows the failure", lambda: "sensor failed" in fan("status").stdout)
        temps(80); time.sleep(3); check("ASUS keeps control until I say otherwise", lambda: ec[1] == 0)
        fan("normal"); check("fan normal works again", lambda: near(80), 3)
        subprocess.run(SC + ["stop", NAME])


def writes():
    temps(80); start(); check("80 °C: 80%", lambda: near(80), 5)
    ec[5] = 2; temps(86); time.sleep(12); check("controller refuses writes: one message, service alive", lambda: len(notes()) == 1 and pid() > 0); print("    " + "\n    ".join(notes()))
    ec[5] = 0; check("it answers again: handed to ASUS", lambda: ec[1] == 0, 5)
    subprocess.run(SC + ["stop", NAME])


def died(name, sig, limit):
    temps(86); start(); check("86 °C: 100%", lambda: near(100), 5)
    os.kill(pid(), sig); check(f"{name}: ASUS has control", lambda: ec[1] == 0, limit)
    began = time.monotonic(); time.sleep(27); check("27 s later ASUS still has control", lambda: ec[1] == 0 and pid() == 0)
    check("then the curve starts again, without a message", lambda: near(100) and not notes(), 7); print(f"    after {time.monotonic() - began:.0f} s")


def killed(): died("kill -9", signal.SIGKILL, 2)
def crashed(): died("crash", signal.SIGSEGV, 3)
def frozen(): died("freeze", signal.SIGSTOP, 13)


def dead_controller():
    temps(86); start(); check("86 °C: 100%", lambda: near(100), 5)
    ec[5] = 1; os.kill(pid(), signal.SIGKILL); check("controller dead after a crash: the message says so", lambda: "NOT confirm" in "".join(notes()), 15); ec[5] = 0


def crash_limit():
    put(UNIT, adapt("fan-curve.service").replace("RestartSec=30", "RestartSec=2")); subprocess.run(SC + ["daemon-reload"], check=True)
    temps(86); start()
    old = int(time.time()) - 3700; put(f"{RUN}/{NAME}/crashes", f"{old}\n" * 3)  # more than an hour ago, must not count
    for n in (1, 2, 3):
        check("86 °C: 100%", lambda: near(100), 8); os.kill(pid(), signal.SIGKILL); check(f"crash {n}: ASUS has control", lambda: ec[1] == 0, 2)
    check("started again 3 times, no message yet", lambda: near(100) and not notes(), 8)
    os.kill(pid(), signal.SIGKILL); time.sleep(8); check("crash 4: ASUS keeps control, one message", lambda: ec[1] == 0 and pid() == 0 and len(notes()) == 1); print("    " + "\n    ".join(notes()))
    subprocess.run(SC + ["start", NAME]); check("it can still be started by hand", lambda: near(100), 5)
    os.kill(pid(), signal.SIGKILL); time.sleep(1); subprocess.run([f"{T}/sleep", "pre", "suspend"]); subprocess.run([f"{T}/sleep", "post", "suspend"]); time.sleep(3)
    check("after giving up, sleep does not start it either", lambda: pid() == 0 and ec[1] == 0)


def crash_then_sleep():
    temps(86); start(); check("86 °C: 100%", lambda: near(100), 5)
    os.kill(pid(), signal.SIGKILL); check("ASUS has control", lambda: ec[1] == 0, 2); time.sleep(1)
    subprocess.run([f"{T}/sleep", "pre", "suspend"]); time.sleep(32); check("asleep: the planned restart does not happen", lambda: ec[1] == 0 and pid() == 0)
    subprocess.run([f"{T}/sleep", "post", "suspend"]); check("after waking: the curve is back", lambda: near(100), 5)


def low_duty():
    check("a duty below 22% is refused", lambda: all(tool(*w).returncode == 1 for w in (("set", "0"), ("set", "55"), ("setp", "0"), ("setp", "21"))) and ec[1] == 0)
    check("22% is accepted", lambda: tool("setp", "22").returncode == 0 and near(22))
    put(f"{T}/conf", "20,70\n"); check("the old curve mode refuses 20%", lambda: tool("curve", "--once", "--config", f"{T}/conf").returncode == 1)
    put(f"{T}/conf", "25,70\n"); window(0x358, 40); window(0x301, 40)
    check("and hands over below its first point", lambda: tool("curve", "--once", "--config", f"{T}/conf").returncode == 0 and ec[1] == 0)
    window(0x358, 75); check("and drives above it", lambda: tool("curve", "--once", "--config", f"{T}/conf").returncode == 0 and near(25))


def other_model():
    put(f"{T}/dmi/board_name", "X1234\n"); temps(86); put(f"{T}/notes", "")
    everything = (("set", "100"), ("setp", "100"), ("set", "-1"), ("curve", "--once"), ("daemon",), ("fan-speed",))
    check("another board: every command is refused", lambda: all(refused(*w) for w in everything))
    check("the option alone is not enough", lambda: all(refused(*w, "--untested-model") for w in everything))
    rpm = 90 * 30; before = len(trace())
    window(0xB7C, 0xFF, 0xFF, 0xFF, 0xFF); check("fan-info: a different speed is NOT VALIDATED", lambda: "NOT VALIDATED" in tool("fan-info").stdout and refused("set", "100", "--untested-model"))
    window(0xB7C, *(rpm >> 8, rpm & 255) * 2); check("fan-info: the same speed is VALIDATED", lambda: "Result: VALIDATED" in tool("fan-info").stdout)
    check("fan-info wrote only the fan selector", lambda: {l.split()[3] for l in trace()[before:] if l.split()[2] == "82"} == {"32"} and ec[1] == 0)
    check("VALIDATED without the option: still refused", lambda: all(refused(*w) for w in everything))
    check("VALIDATED and the option: allowed", lambda: tool("set", "255", "--untested-model").returncode == 0 and near(100) and tool("set", "-1", "--untested-model").returncode == 0 and ec[1] == 0)
    start(); check("the service runs with the option", lambda: near(100), 5)
    os.kill(pid(), signal.SIGKILL); check("and hands over after a crash", lambda: ec[1] == 0, 2)
    subprocess.run(SC + ["stop", NAME]); put(f"{T}/dmi/bios_version", "BIOS.2\n")
    check("after a BIOS update: refused until fan-info ran again", lambda: refused("set", "100", "--untested-model"))
    ec[3] = ec[4] = 90; tool("fan-info"); check("fan-info again: allowed", lambda: tool("set", "-1", "--untested-model").returncode == 0)
    window(0xB7C, 0, 1); tool("fan-info"); check("a later NOT VALIDATED takes the permission away", lambda: refused("set", "100", "--untested-model"))


def real_test():
    """The 5-minute script for the real laptop, shortened, with temperatures that follow its phases."""
    text = adapt("../real-test.py")
    for a, b in ((', "fan-curve-test.service"', ""), ("IDLE, LOAD, COOL, BEFORE_KILL, AFTER_KILL = 40, 90, 90, 40, 24", "IDLE, LOAD, COOL, BEFORE_KILL, AFTER_KILL = 5, 13, 13, 5, 7"),
                 ('["stress-ng", "--cpu", "0", "--quiet"]', '["sleep", "99"]'), ('["vkcube",', '["false",'), ("/sys/class/hwmon", f"{T}/hwmon"),
                 ('["sudo", *command]', '[*(command if command[0] != "-v" else ["true"])]'), ('["sudo", "-v"]', '["true"]'), ('"systemctl", ', '"systemctl", "--user", ')):
        text = text.replace(a, b)
    put(f"{T}/real-test.py", text, 0o755); put(f"{T}/notes", ""); put(f"{T}/hwmon/hwmon3/name", "asus\n")
    def rpm(): put(f"{T}/hwmon/hwmon3/fan1_input", f"{round(max(ec[3], 1) * 30, -2)}\n")
    rpm(); output = []
    with subprocess.Popen([f"{T}/real-test.py"], env=dict(os.environ, FAKE_EC=f"{T}/ec"), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as job:
        for line in job.stdout:
            output.append(line); rpm(); busy = line.startswith(("load", "kill")); temps(86 if busy else 45, busy=95 if busy else 3)
    print("    " + "    ".join(output))
    check("the real test passes, the service is stopped", lambda: job.returncode == 0 and ec[1] == 0 and pid() == 0)


PARTS = (low_duty, other_model, crash_limit, crash_then_sleep, real_test, heat, cooling, cooling_warm, cooling_cool, gpu_and_takeover, commands_and_sleep, custom_curve, custom_restart, sensors, writes, killed, crashed, frozen, dead_controller)
if not PART:
    jobs = [(p.__name__, subprocess.Popen([os.path.realpath(__file__), p.__name__], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)) for p in PARTS]
    results = [(name, job.communicate()[0], job.returncode) for name, job in jobs]
    for name, text, _ in results: print(f"--- {name}\n{text}", end="")
    bad = [name for name, _, code in results if code]
    sys.exit(f"FAILED: {', '.join(bad)}" if bad else print("All parts passed."))
try:
    prepare()
    next(p for p in PARTS if p.__name__ == PART)()
    sent = trace(); check(f"{len(sent)} commands sent, all within 0x30 to 0x35, no duty below 22%", lambda: sent and not any("FORBIDDEN" in line for line in sent))
finally:
    subprocess.run(SC + ["stop", NAME], capture_output=True)
    if os.path.exists(UNIT): os.remove(UNIT)
    subprocess.run(SC + ["daemon-reload"]); subprocess.run(SC + ["reset-failed", NAME], capture_output=True)
    shutil.rmtree(T); shutil.rmtree(f"{RUN}/{NAME}", ignore_errors=True)
sys.exit(bool(failed))
