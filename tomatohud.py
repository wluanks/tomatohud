#!/usr/bin/env python3
import glob
import json
import mmap
import os
import re
import select
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import colorchooser

from Xlib import X, XK, display as xdisplay

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "hook"))
from tomatohud_winutil import flatpak_instances, list_windows, resolve_pid, window_classes

TOGGLE_KEYSYM = XK.XK_F12
MOVE_KEYSYM = XK.XK_m
EDIT_KEYSYM = XK.XK_e
OPTIONS_KEYSYM = XK.XK_o
SCALE_MIN, SCALE_MAX, SCALE_STEP = 0.5, 2.5, 0.05

DEFAULT_BG = "#0c0c0e"
DEFAULT_ALPHA = 0.88

CONFIG_PATH = os.path.expanduser("~/.local/share/tomatohud/hud_position.json")


def load_hud_config():
    try:
        with open(CONFIG_PATH) as f:
            data = json.load(f)
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        data = {}
    return {
        "x": int(data.get("x", 20)),
        "y": int(data.get("y", 20)),
        "scale": float(data.get("scale", 1.0)),
        "bg_color": data.get("bg_color", DEFAULT_BG),
        "bg_alpha": float(data.get("bg_alpha", DEFAULT_ALPHA)),
        "disabled_rows": list(data.get("disabled_rows", [])),
    }


def save_hud_config(x, y, scale, bg_color, bg_alpha, disabled_rows):
    try:
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w") as f:
            json.dump({
                "x": x, "y": y, "scale": scale,
                "bg_color": bg_color, "bg_alpha": bg_alpha,
                "disabled_rows": sorted(disabled_rows),
            }, f)
    except OSError:
        pass

HOOK_STRUCT_FMT = "=IIQdi"
HOOK_STRUCT_SIZE = struct.calcsize(HOOK_STRUCT_FMT)
HOOK_MAGIC = 0x46505348
HOOK_FRESHNESS_SEC = 2.0


def _read_hook_raw(path):
    try:
        with open(path, "r+b") as f:
            mm = mmap.mmap(f.fileno(), HOOK_STRUCT_SIZE)
    except OSError:
        return None
    try:
        magic, api, frame_count, last_ts, shm_pid = struct.unpack_from(HOOK_STRUCT_FMT, mm, 0)
    finally:
        mm.close()
    if magic != HOOK_MAGIC:
        return None
    return frame_count, api, last_ts, shm_pid


def read_hook_shm(pid):
    """Lê a memória compartilhada do fpshook pra esse PID, se existir e
    estiver fresca (jogo realmente renderizando frames agora)."""
    data = _read_hook_raw(f"/dev/shm/mc_overlay_fps_{pid}")
    if data is None:
        return None
    frame_count, api, last_ts, shm_pid = data
    if time.monotonic() - last_ts > HOOK_FRESHNESS_SEC:
        return None
    return frame_count, api


def find_active_hook_pid():
    """Acha o jogo com hook que renderizou frame mais recentemente entre
    todos os processos ativos. Não depende de foco de janela (muitas apps
    minimalistas tipo glxgears/vkcube não expõem PID pra janela via X11)."""
    best_pid, best_ts = None, -1.0
    for path in glob.glob("/dev/shm/mc_overlay_fps_*"):
        data = _read_hook_raw(path)
        if data is None:
            continue
        _, _, last_ts, shm_pid = data
        if last_ts > best_ts:
            best_ts, best_pid = last_ts, shm_pid
    if best_pid is None or time.monotonic() - best_ts > HOOK_FRESHNESS_SEC:
        return None
    return best_pid


# ---------------------------------------------------------------------------
# Detecção automática de hardware/sensores. Cada capacidade só entra no HUD
# se o sensor correspondente realmente existir nessa máquina.
# ---------------------------------------------------------------------------

def _read_int(path):
    try:
        with open(path) as f:
            return int(f.read().strip())
    except (OSError, ValueError):
        return None


def find_cpu_hwmon():
    for name_path in glob.glob("/sys/class/hwmon/hwmon*/name"):
        try:
            with open(name_path) as f:
                name = f.read().strip()
        except OSError:
            continue
        if name in ("coretemp", "k10temp", "zenpower"):
            return os.path.dirname(name_path)
    return None


def find_rapl_zone():
    for name_path in glob.glob("/sys/class/powercap/*/name"):
        try:
            with open(name_path) as f:
                name = f.read().strip()
        except OSError:
            continue
        if "package" in name:
            return os.path.dirname(name_path)
    return None


def find_gpu():
    """Retorna dict com paths do primeiro GPU utilizável (amdgpu/i915/nouveau)."""
    candidates = []
    for device_path in sorted(glob.glob("/sys/class/drm/card[0-9]*/device")):
        try:
            with open(f"{device_path}/uevent") as f:
                content = f.read()
        except OSError:
            continue
        m = re.search(r"DRIVER=(\w+)", content)
        driver = m.group(1) if m else None
        if driver not in ("amdgpu", "radeon", "nouveau", "i915", "xe"):
            continue
        hwmon_dirs = glob.glob(f"{device_path}/hwmon/hwmon*")
        candidates.append({
            "device": device_path,
            "hwmon": hwmon_dirs[0] if hwmon_dirs else None,
            "driver": driver,
        })
    for c in candidates:
        if c["hwmon"]:
            return c
    return candidates[0] if candidates else None


def nvidia_available():
    try:
        subprocess.run(
            ["nvidia-smi", "-L"], capture_output=True, timeout=2, check=True,
        )
        return True
    except Exception:
        return False


def find_gpu_power_file(hwmon_dir):
    if not hwmon_dir:
        return None
    for candidate in ("power1_average", "power1_input", "power1_cap"):
        p = f"{hwmon_dir}/{candidate}"
        if os.path.exists(p):
            return p
    return None


def find_gpu_freq_files(hwmon_dir):
    """Procura freqN_label 'sclk' e 'mclk' (nomes usados pelo amdgpu)."""
    if not hwmon_dir:
        return None, None
    sclk_file, mclk_file = None, None
    for label_path in glob.glob(f"{hwmon_dir}/freq*_label"):
        try:
            with open(label_path) as f:
                label = f.read().strip()
        except OSError:
            continue
        input_path = label_path.replace("_label", "_input")
        if not os.path.exists(input_path):
            continue
        if label == "sclk":
            sclk_file = input_path
        elif label == "mclk":
            mclk_file = input_path
    return sclk_file, mclk_file


def radeontop_works():
    try:
        out = subprocess.run(
            ["radeontop", "-d", "-", "-l", "1"],
            capture_output=True, text=True, timeout=4,
        )
        return "gpu" in out.stdout
    except Exception:
        return False


def detect_cpu_name():
    with open("/proc/cpuinfo") as f:
        for line in f:
            if line.startswith("model name"):
                name = line.split(":", 1)[1].strip()
                return re.sub(r"\(R\)|\(TM\)|CPU |\s+@.*", "", name).strip()
    return "CPU desconhecida"


def detect_cpu_topology():
    physical_ids = set()
    core_ids = set()
    threads = 0
    with open("/proc/cpuinfo") as f:
        phys, core = None, None
        for line in f:
            line = line.strip()
            if line.startswith("physical id"):
                phys = line.split(":", 1)[1].strip()
            elif line.startswith("core id"):
                core = line.split(":", 1)[1].strip()
            elif line.startswith("processor"):
                threads += 1
            elif line == "" and phys is not None and core is not None:
                physical_ids.add(phys)
                core_ids.add((phys, core))
    return len(core_ids) or os.cpu_count(), threads or os.cpu_count()


def detect_amd_gpu_name():
    try:
        out = subprocess.run(["lspci", "-nn"], capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            if "VGA" in line or "3D controller" in line:
                brackets = re.findall(r"\[([^\]]+)\]", line)
                if len(brackets) >= 2:
                    return brackets[-2]
                if brackets:
                    return brackets[-1]
    except Exception:
        pass
    return "GPU desconhecida"


def has_cpu_freq():
    return bool(glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq"))


CPU_NAME = detect_cpu_name()
CPU_CORES, CPU_THREADS = detect_cpu_topology()
CPU_HWMON = find_cpu_hwmon()
RAPL_ZONE = find_rapl_zone()
RAPL_ENERGY = f"{RAPL_ZONE}/energy_uj" if RAPL_ZONE else None
RAPL_MAX = f"{RAPL_ZONE}/max_energy_range_uj" if RAPL_ZONE else None
HAS_CPU_TEMP = CPU_HWMON is not None and os.path.exists(f"{CPU_HWMON}/temp1_input")
HAS_CPU_POWER = RAPL_ENERGY is not None and _read_int(RAPL_ENERGY) is not None
HAS_CPU_FREQ = has_cpu_freq()

USE_NVIDIA = nvidia_available()
GPU_INFO = None if USE_NVIDIA else find_gpu()

if USE_NVIDIA:
    GPU_NAME = subprocess.run(
        ["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"],
        capture_output=True, text=True, timeout=2,
    ).stdout.strip() or "NVIDIA GPU"
    HAS_GPU = True
    HAS_GPU_LOAD = True
    HAS_GPU_CLOCKS = True
    HAS_GPU_TEMP = True
    HAS_GPU_POWER = True
    HAS_GPU_VRAM = True
    GPU_SCLK_FILE = GPU_MCLK_FILE = GPU_POWER_FILE = None
elif GPU_INFO:
    GPU_NAME = detect_amd_gpu_name()
    GPU_DEVICE = GPU_INFO["device"]
    GPU_HWMON = GPU_INFO["hwmon"]
    HAS_GPU = True
    HAS_GPU_LOAD = radeontop_works()
    GPU_SCLK_FILE, GPU_MCLK_FILE = find_gpu_freq_files(GPU_HWMON)
    HAS_GPU_CLOCKS = bool(GPU_SCLK_FILE and GPU_MCLK_FILE)
    HAS_GPU_TEMP = GPU_HWMON is not None and os.path.exists(f"{GPU_HWMON}/temp1_input")
    GPU_POWER_FILE = find_gpu_power_file(GPU_HWMON)
    HAS_GPU_POWER = GPU_POWER_FILE is not None
    HAS_GPU_VRAM = os.path.exists(f"{GPU_DEVICE}/mem_info_vram_used") and \
        os.path.exists(f"{GPU_DEVICE}/mem_info_vram_total")
else:
    GPU_NAME = None
    HAS_GPU = False
    HAS_GPU_LOAD = HAS_GPU_CLOCKS = HAS_GPU_TEMP = HAS_GPU_POWER = HAS_GPU_VRAM = False
    GPU_SCLK_FILE = GPU_MCLK_FILE = GPU_POWER_FILE = None


def find_focused_pid():
    try:
        wid_s = subprocess.run(
            ["xdotool", "getactivewindow"], capture_output=True, text=True, timeout=2,
        ).stdout.strip()
        if not wid_s.isdigit():
            return None
        pid_s = subprocess.run(
            ["xdotool", "getwindowpid", wid_s], capture_output=True, text=True, timeout=2,
        ).stdout.strip()
        return int(pid_s) if pid_s.isdigit() else None
    except Exception:
        return None


def detect_gl_api(pid):
    if pid is None:
        return "?"
    try:
        with open(f"/proc/{pid}/maps") as f:
            maps = f.read()
    except OSError:
        return "?"
    if "libvulkan" in maps:
        return "Vulkan"
    if "libGL.so" in maps or "libGLX" in maps:
        return "OpenGL"
    return "?"


class FpsTracker:
    """FPS real via hook próprio (TomatoHud, veja hook/): só funciona pra
    jogos abertos com tomatohud-run/tomatohud-attach. Sem hook ativo pra
    janela em foco, mostra '--' — sem estimativa por captura de tela."""

    WARMUP_SECONDS = 3.0  # espera a leitura estabilizar antes de mediar

    def __init__(self):
        self.lock = threading.Lock()
        self.fps = 0.0
        self.frametime_ms = 0.0
        self.avg_fps = 0.0
        self._avg_sum = 0.0
        self._avg_count = 0
        self.hook_api = None  # "OpenGL"/"Vulkan" quando o hook tá ativo, senão None
        self.hook_pid = None  # pid do jogo hookado atualmente, senão None
        threading.Thread(target=self._run, daemon=True).start()

    def reset_average(self):
        with self.lock:
            self._avg_sum = 0.0
            self._avg_count = 0
            self.avg_fps = 0.0

    def _run(self):
        hook_pid = None
        hook_prev_count = None
        track_start = time.time()
        window_start = track_start
        last_pid_check = 0.0

        while True:
            now = time.time()

            if now - last_pid_check > 1.5:
                last_pid_check = now
                candidate_pid = find_active_hook_pid()
                hook_data = read_hook_shm(candidate_pid) if candidate_pid else None
                if hook_data is not None:
                    if hook_pid != candidate_pid:
                        hook_pid = candidate_pid
                        hook_prev_count = hook_data[0]
                        track_start = now
                        self.reset_average()
                    with self.lock:
                        self.hook_api = {1: "OpenGL", 2: "Vulkan"}.get(hook_data[1])
                        self.hook_pid = hook_pid
                elif hook_pid is not None:
                    hook_pid = None
                    with self.lock:
                        self.hook_api = None
                        self.hook_pid = None

            if now - window_start >= 1.0:
                fps = 0.0
                if hook_pid is not None:
                    hd = read_hook_shm(hook_pid)
                    if hd is not None and hook_prev_count is not None:
                        fps = (hd[0] - hook_prev_count) / (now - window_start)
                        hook_prev_count = hd[0]
                    else:
                        hook_pid = None
                        with self.lock:
                            self.hook_api = None
                            self.hook_pid = None
                avg_ready = fps > 0 and (now - track_start) >= self.WARMUP_SECONDS
                with self.lock:
                    self.fps = fps
                    self.frametime_ms = (1000.0 / fps) if fps > 0 else 0.0
                    if avg_ready:
                        self._avg_sum += fps
                        self._avg_count += 1
                        self.avg_fps = self._avg_sum / self._avg_count
                window_start = now

            time.sleep(0.1)


class Stats:
    def __init__(self):
        self.gpu_busy = 0.0
        self.gpu_vram_used = self.gpu_vram_total = 0.0
        self.gpu_sclk = self.gpu_mclk = 0.0
        self.gpu_temp = 0.0
        self.gpu_power = 0.0
        self.lock = threading.Lock()
        self.prev_cpu = self._read_cpu_times()
        self.prev_energy = _read_int(RAPL_ENERGY) if HAS_CPU_POWER else None
        self.prev_energy_t = time.time()
        self.api = "?"
        self._api_check_t = 0.0

    def _read_cpu_times(self):
        with open("/proc/stat") as f:
            parts = f.readline().split()[1:]
        return [int(x) for x in parts]

    def cpu_percent(self):
        cur = self._read_cpu_times()
        prev = self.prev_cpu
        self.prev_cpu = cur
        prev_idle = prev[3] + prev[4]
        cur_idle = cur[3] + cur[4]
        totald = sum(cur) - sum(prev)
        idled = cur_idle - prev_idle
        if totald <= 0:
            return 0.0
        return (totald - idled) / totald * 100

    def cpu_freq_ghz(self):
        freqs = []
        for p in glob.glob("/sys/devices/system/cpu/cpu*/cpufreq/scaling_cur_freq"):
            v = _read_int(p)
            if v is not None:
                freqs.append(v)
        return (sum(freqs) / len(freqs) / 1e6) if freqs else 0.0

    def cpu_temp(self):
        v = _read_int(f"{CPU_HWMON}/temp1_input") if HAS_CPU_TEMP else None
        return (v / 1000) if v is not None else 0.0

    def cpu_power_watts(self):
        if not HAS_CPU_POWER:
            return 0.0
        cur = _read_int(RAPL_ENERGY)
        now = time.time()
        if cur is None or self.prev_energy is None:
            self.prev_energy, self.prev_energy_t = cur, now
            return 0.0
        dt = now - self.prev_energy_t
        denergy = cur - self.prev_energy
        if denergy < 0:
            maxv = _read_int(RAPL_MAX) or 0
            denergy += maxv
        self.prev_energy, self.prev_energy_t = cur, now
        if dt <= 0:
            return 0.0
        return (denergy / 1e6) / dt

    def gl_api(self):
        now = time.time()
        if now - self._api_check_t > 4:
            self._api_check_t = now
            self.api = detect_gl_api(find_focused_pid())
        return self.api

    def ram(self):
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                k, v = line.split(":")
                info[k.strip()] = int(v.strip().split()[0])
        total = info["MemTotal"] / 1024 / 1024
        avail = info["MemAvailable"] / 1024 / 1024
        return total - avail, total

    def refresh_gpu_amd(self):
        if HAS_GPU_VRAM:
            u = _read_int(f"{GPU_DEVICE}/mem_info_vram_used")
            t = _read_int(f"{GPU_DEVICE}/mem_info_vram_total")
            if u is not None and t is not None:
                self.gpu_vram_used, self.gpu_vram_total = u / 1024 / 1024, t / 1024 / 1024
        if HAS_GPU_CLOCKS:
            s = _read_int(GPU_SCLK_FILE)
            m = _read_int(GPU_MCLK_FILE)
            if s is not None:
                self.gpu_sclk = s / 1e9
            if m is not None:
                self.gpu_mclk = m / 1e9
        if HAS_GPU_TEMP:
            t = _read_int(f"{GPU_HWMON}/temp1_input")
            if t is not None:
                self.gpu_temp = t / 1000
        if HAS_GPU_POWER:
            p = _read_int(GPU_POWER_FILE)
            if p is not None:
                self.gpu_power = p / 1e6

    def refresh_gpu_nvidia(self):
        try:
            out = subprocess.run(
                ["nvidia-smi",
                 "--query-gpu=utilization.gpu,memory.used,memory.total,clocks.sm,clocks.mem,temperature.gpu,power.draw",
                 "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=2,
            ).stdout.strip()
            parts = [p.strip() for p in out.split(",")]
            with self.lock:
                self.gpu_busy = float(parts[0])
                self.gpu_vram_used = float(parts[1])
                self.gpu_vram_total = float(parts[2])
                self.gpu_sclk = float(parts[3]) / 1000
                self.gpu_mclk = float(parts[4]) / 1000
                self.gpu_temp = float(parts[5])
                self.gpu_power = float(parts[6])
        except Exception:
            pass


stats = Stats()
fps_tracker = FpsTracker()


def radeontop_reader():
    proc = subprocess.Popen(
        ["radeontop", "-d", "-"],
        stdout=subprocess.PIPE, text=True, bufsize=1,
    )
    pattern = re.compile(r"gpu\s+([\d.]+)%")
    for line in proc.stdout:
        m = pattern.search(line)
        if m:
            with stats.lock:
                stats.gpu_busy = float(m.group(1))


def nvidia_poll_loop():
    while True:
        stats.refresh_gpu_nvidia()
        time.sleep(1)


if USE_NVIDIA:
    threading.Thread(target=nvidia_poll_loop, daemon=True).start()
elif HAS_GPU_LOAD:
    threading.Thread(target=radeontop_reader, daemon=True).start()

toggle_flag = threading.Event()
toggle_flag.set()  # começa visível

_cfg = load_hud_config()
hud_x, hud_y, hud_scale = _cfg["x"], _cfg["y"], _cfg["scale"]
hud_bg_color, hud_bg_alpha = _cfg["bg_color"], _cfg["bg_alpha"]
disabled_rows = set(_cfg["disabled_rows"])
ui_state_lock = threading.Lock()

move_pending_lock = threading.Lock()
move_pending = {"moving": False, "x": None, "y": None, "scale": None}

options_lock = threading.Lock()
options_toggle_count = [0]


def toggle_desktop():
    # wmctrl -k on/off (a via "formal" _NET_SHOWING_DESKTOP) fica
    # dessincronizado nesse Cinnamon -- o Super+D de verdade funciona liso.
    subprocess.run(["xdotool", "key", "super+d"], capture_output=True)


COMBO_WINDOW_SEC = 1.5  # tempo pra apertar a letra depois do F12, sem pressa


def hotkey_listener():
    """F12 sozinho = mostrar/esconder; Shift+F12 = resetar fps média;
    Ctrl+F12 = fechar o TomatoHud de vez.

    F12 + M = LIGA o modo mover (toggle: apertar de novo DESLIGA e
    salva). Com o modo ligado, segurar o botão esquerdo em qualquer
    lugar da tela e arrastar move o HUD; scroll redimensiona.

    F12 + E = mesmo modo mover, mas pensado pra usar DENTRO de um jogo em
    tela cheia: manda um Super+D pra revelar o HUD, entra no modo edição;
    apertar F12+E de novo salva e restaura as janelas.

    F12 + O = abre/fecha o painel de opções (cor de fundo, transparência,
    o que mostrar).

    A letra pode vir logo depois do F12 sem pressa (até COMBO_WINDOW_SEC
    depois) -- mas SÓ depois, nunca antes. M/E/O só ficam grudadas
    globalmente durante essa janela curta logo após um F12 de verdade, e
    são soltas de novo assim que ela expira ou o combo dispara. Isso é
    proposital: grudar essas letras o tempo todo (mesmo com
    owner_events=True deixando a letra passar pro app focado) fazia
    qualquer F12 apertado por outro motivo (DevTools do navegador, algum
    atalho de outro app) armar um gatilho de ~1.5s onde digitar um 'o',
    'm' ou 'e' normal -- letras comuns -- abria o painel/modo mover sem
    querer e roubava o foco no meio da digitação."""
    global hud_x, hud_y, hud_scale

    d = xdisplay.Display()
    root = d.screen().root
    keycode = d.keysym_to_keycode(TOGGLE_KEYSYM)
    move_keycode = d.keysym_to_keycode(MOVE_KEYSYM)
    edit_keycode = d.keysym_to_keycode(EDIT_KEYSYM)
    options_keycode = d.keysym_to_keycode(OPTIONS_KEYSYM)
    combo_keycodes = (move_keycode, edit_keycode, options_keycode)

    for mod in (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask):
        root.grab_key(keycode, mod, True, X.GrabModeAsync, X.GrabModeAsync)
    for mod in (X.ShiftMask, X.ShiftMask | X.LockMask, X.ShiftMask | X.Mod2Mask,
                X.ShiftMask | X.LockMask | X.Mod2Mask):
        root.grab_key(keycode, mod, True, X.GrabModeAsync, X.GrabModeAsync)
    for mod in (X.ControlMask, X.ControlMask | X.LockMask, X.ControlMask | X.Mod2Mask,
                X.ControlMask | X.LockMask | X.Mod2Mask):
        root.grab_key(keycode, mod, True, X.GrabModeAsync, X.GrabModeAsync)
    root.change_attributes(event_mask=X.KeyPressMask | X.KeyReleaseMask)

    letters_grabbed = False
    f12_mod_state = 0
    pending_tap_deadline = None

    def grab_letters():
        nonlocal letters_grabbed
        if not letters_grabbed:
            for kc in combo_keycodes:
                root.grab_key(kc, X.AnyModifier, True, X.GrabModeAsync, X.GrabModeAsync)
            letters_grabbed = True

    def ungrab_letters():
        nonlocal letters_grabbed
        if letters_grabbed:
            for kc in combo_keycodes:
                root.ungrab_key(kc, X.AnyModifier)
            letters_grabbed = False

    move_active = False
    dragging = False
    desktop_shown_by_us = False
    last_px = last_py = 0

    def enter_move_mode():
        nonlocal dragging
        dragging = False
        # sem owner_events: enquanto o modo mover tá ligado, cliques em
        # outros apps não vazam -- é um modo modal de ajuste.
        root.grab_pointer(
            False, X.PointerMotionMask | X.ButtonPressMask | X.ButtonReleaseMask,
            X.GrabModeAsync, X.GrabModeAsync, X.NONE, X.NONE, X.CurrentTime,
        )
        with move_pending_lock:
            move_pending["moving"] = True

    def exit_move_mode():
        nonlocal dragging, desktop_shown_by_us
        dragging = False
        d.ungrab_pointer(X.CurrentTime)
        d.flush()
        with ui_state_lock:
            x, y, scale = hud_x, hud_y, hud_scale
            bg, alpha, rows = hud_bg_color, hud_bg_alpha, set(disabled_rows)
        save_hud_config(x, y, scale, bg, alpha, rows)
        with move_pending_lock:
            move_pending["moving"] = False
        if desktop_shown_by_us:
            toggle_desktop()
            desktop_shown_by_us = False

    def fire_move():
        nonlocal move_active
        move_active = not move_active
        enter_move_mode() if move_active else exit_move_mode()

    def fire_edit():
        nonlocal move_active, desktop_shown_by_us
        move_active = not move_active
        if move_active:
            toggle_desktop()
            desktop_shown_by_us = True
            toggle_flag.set()
            enter_move_mode()
        else:
            exit_move_mode()

    def fire_options():
        with options_lock:
            options_toggle_count[0] += 1

    def fire_f12_tap():
        if f12_mod_state & X.ControlMask:
            os._exit(0)
        elif f12_mod_state & X.ShiftMask:
            fps_tracker.reset_average()
        else:
            if toggle_flag.is_set():
                toggle_flag.clear()
            else:
                toggle_flag.set()

    while True:
        if pending_tap_deadline is not None:
            timeout = max(0.0, pending_tap_deadline - time.monotonic())
            readable, _, _ = select.select([d.fileno()], [], [], timeout)
            if not readable:
                # ninguém apertou M/E/O a tempo -- era só um toque simples de F12
                pending_tap_deadline = None
                ungrab_letters()
                fire_f12_tap()
                continue

        event = d.next_event()

        if event.type == X.KeyPress and event.detail == keycode:
            f12_mod_state = event.state
            pending_tap_deadline = time.monotonic() + COMBO_WINDOW_SEC
            grab_letters()

        elif pending_tap_deadline is not None and event.type == X.KeyPress and event.detail == move_keycode:
            pending_tap_deadline = None
            ungrab_letters()
            fire_move()

        elif pending_tap_deadline is not None and event.type == X.KeyPress and event.detail == edit_keycode:
            pending_tap_deadline = None
            ungrab_letters()
            fire_edit()

        elif pending_tap_deadline is not None and event.type == X.KeyPress and event.detail == options_keycode:
            pending_tap_deadline = None
            ungrab_letters()
            fire_options()

        elif move_active and event.type == X.ButtonPress:
            if event.detail == 1:
                dragging = True
                last_px, last_py = event.root_x, event.root_y
            elif event.detail == 4:
                with ui_state_lock:
                    hud_scale = min(SCALE_MAX, round(hud_scale + SCALE_STEP, 2))
                    s = hud_scale
                with move_pending_lock:
                    move_pending["scale"] = s
            elif event.detail == 5:
                with ui_state_lock:
                    hud_scale = max(SCALE_MIN, round(hud_scale - SCALE_STEP, 2))
                    s = hud_scale
                with move_pending_lock:
                    move_pending["scale"] = s

        elif move_active and event.type == X.ButtonRelease and event.detail == 1:
            dragging = False

        elif move_active and dragging and event.type == X.MotionNotify:
            dx, dy = event.root_x - last_px, event.root_y - last_py
            last_px, last_py = event.root_x, event.root_y
            with ui_state_lock:
                hud_x += dx
                hud_y += dy
                x, y = hud_x, hud_y
            with move_pending_lock:
                move_pending["x"] = x
                move_pending["y"] = y


threading.Thread(target=hotkey_listener, daemon=True).start()

FG_LABEL = "#8a8a8a"
FG_STATIC = "#5f6368"
SEP = "#2a2a2e"
FONT_LABEL = ("DejaVu Sans Mono", 10, "bold")
FONT_VALUE = ("DejaVu Sans Mono", 10, "bold")
FONT_STATIC = ("DejaVu Sans Mono", 9)
ACCENT_CPU = "#4fc3f7"
ACCENT_GPU = "#ff8a3d"
ACCENT_SCREEN = "#c084fc"

ROW_LABELS = {
    "fps": "fps", "fps_avg": "fps media", "frametime": "frametime", "api": "api",
    "cpu_load": "uso", "cpu_clock": "clock", "cpu_temp": "temp", "cpu_power": "consumo", "ram": "ram",
    "gpu_load": "uso", "gpu_clock": "clock", "gpu_temp": "temp", "gpu_power": "consumo", "vram": "vram",
}
ROW_SECTIONS = {
    "TELA": ["fps", "fps_avg", "frametime", "api"],
    "CPU": ["cpu_load", "cpu_clock", "cpu_temp", "cpu_power", "ram"],
    "GPU": ["gpu_load", "gpu_clock", "gpu_temp", "gpu_power", "vram"],
}


def color_for(value, warn, crit):
    if value >= crit:
        return "#ff5555"
    if value >= warn:
        return "#f5d547"
    return "#3ddc84"


root = tk.Tk()
root.overrideredirect(True)
root.attributes("-topmost", True)
root.attributes("-alpha", hud_bg_alpha)
root.configure(bg=hud_bg_color)
root.geometry(f"+{hud_x}+{hud_y}")

frame = None


def rebuild_ui(scale):
    """(Re)constrói o quadro inteiro nessa escala. Chamado uma vez no
    início e de novo toda vez que o scroll do modo mover muda o tamanho,
    ou que as opções (cor/transparência/linhas visíveis) mudam."""
    global frame
    global v_fps, v_fps_avg, v_frametime, v_api
    global v_cpu_load, v_cpu_clk, v_cpu_temp, v_cpu_power, v_ram
    global v_gpu_load, v_gpu_clk, v_gpu_temp, v_gpu_power, v_vram

    if frame is not None:
        frame.destroy()

    root.configure(bg=hud_bg_color)
    root.attributes("-alpha", hud_bg_alpha)

    def sz(base):
        return max(6, round(base * scale))

    def pad(base):
        return max(1, round(base * scale))

    font_label = ("DejaVu Sans Mono", sz(10), "bold")
    font_value = ("DejaVu Sans Mono", sz(10), "bold")
    font_static = ("DejaVu Sans Mono", sz(9))
    font_title = ("DejaVu Sans Mono", sz(10), "bold")

    frame = tk.Frame(root, bg=hud_bg_color, highlightbackground=SEP, highlightthickness=1)
    frame.pack(padx=0, pady=0)

    _row = [0]

    def static_line(text):
        r = _row[0]; _row[0] += 1
        tk.Label(
            frame, text=text, font=font_static, fg=FG_STATIC, bg=hud_bg_color, anchor="w",
        ).grid(row=r, column=0, columnspan=2, sticky="w", padx=pad(10), pady=(0, pad(2)))

    def section_title(text, color):
        r = _row[0]; _row[0] += 1
        tk.Label(
            frame, text=text, font=font_title, fg=color, bg=hud_bg_color, anchor="w",
        ).grid(row=r, column=0, columnspan=2, sticky="w", padx=pad(10), pady=(pad(8) if r == 0 else pad(4), 0))

    def value_row(key):
        if key in disabled_rows:
            return None
        r = _row[0]; _row[0] += 1
        l = tk.Label(frame, text=ROW_LABELS[key], font=font_label, fg=FG_LABEL, bg=hud_bg_color, anchor="w")
        l.grid(row=r, column=0, sticky="w", padx=(pad(10), pad(4)))
        v = tk.Label(frame, text="", font=font_value, fg="#3ddc84", bg=hud_bg_color, anchor="w")
        v.grid(row=r, column=1, sticky="w", padx=(0, pad(10)))
        return v

    def separator():
        r = _row[0]; _row[0] += 1
        f = tk.Frame(frame, bg=SEP, height=1)
        f.grid(row=r, column=0, columnspan=2, sticky="ew", pady=pad(6), padx=pad(8))

    section_title("TELA", ACCENT_SCREEN)
    v_fps = value_row("fps")
    v_fps_avg = value_row("fps_avg")
    v_frametime = value_row("frametime")
    v_api = value_row("api")

    separator()

    section_title("CPU", ACCENT_CPU)
    static_line(f"{CPU_NAME}  ({CPU_CORES}C/{CPU_THREADS}T)")
    v_cpu_load = value_row("cpu_load")
    v_cpu_clk = value_row("cpu_clock") if HAS_CPU_FREQ else None
    v_cpu_temp = value_row("cpu_temp") if HAS_CPU_TEMP else None
    v_cpu_power = value_row("cpu_power") if HAS_CPU_POWER else None
    v_ram = value_row("ram")

    if HAS_GPU:
        separator()
        section_title("GPU", ACCENT_GPU)
        static_line(GPU_NAME)
        v_gpu_load = value_row("gpu_load") if HAS_GPU_LOAD else None
        v_gpu_clk = value_row("gpu_clock") if HAS_GPU_CLOCKS else None
        v_gpu_temp = value_row("gpu_temp") if HAS_GPU_TEMP else None
        v_gpu_power = value_row("gpu_power") if HAS_GPU_POWER else None
        v_vram = value_row("vram") if HAS_GPU_VRAM else None
    else:
        v_gpu_load = v_gpu_clk = v_gpu_temp = v_gpu_power = v_vram = None

    tk.Frame(frame, bg=hud_bg_color, height=pad(6)).grid(row=_row[0], column=0)


rebuild_ui(hud_scale)

_move_visual = [False]
_last_applied_scale = [hud_scale]


def poll_move():
    with move_pending_lock:
        moving = move_pending["moving"]
        px, py = move_pending["x"], move_pending["y"]
        pscale = move_pending["scale"]

    if moving != _move_visual[0]:
        frame.config(
            highlightbackground=ACCENT_SCREEN if moving else SEP,
            highlightthickness=2 if moving else 1,
        )
        _move_visual[0] = moving

    if pscale is not None and pscale != _last_applied_scale[0]:
        _last_applied_scale[0] = pscale
        rebuild_ui(pscale)
        frame.config(highlightbackground=ACCENT_SCREEN, highlightthickness=2)
        _move_visual[0] = True

    if px is not None and py is not None:
        root.geometry(f"+{px}+{py}")

    root.after(16, poll_move)


def update():
    cpu_pct = stats.cpu_percent()
    ram_used, ram_total = stats.ram()

    with fps_tracker.lock:
        fps = fps_tracker.fps
        avg_fps = fps_tracker.avg_fps
        frametime_ms = fps_tracker.frametime_ms
        hook_api = fps_tracker.hook_api
    if v_fps is not None:
        if fps > 0:
            v_fps.config(text=f"{fps:5.1f}", fg=color_for(120 - fps, 60, 90))
        else:
            v_fps.config(text="--", fg=FG_LABEL)
    if v_frametime is not None:
        if fps > 0:
            v_frametime.config(text=f"{frametime_ms:5.2f} ms", fg="#e0e0e0")
        else:
            v_frametime.config(text="--", fg=FG_LABEL)
    if v_fps_avg is not None:
        if avg_fps > 0:
            v_fps_avg.config(text=f"{avg_fps:5.1f}", fg="#e0e0e0")
        else:
            v_fps_avg.config(text="--", fg=FG_LABEL)
    if v_api is not None:
        v_api.config(text=hook_api or stats.gl_api(), fg="#e0e0e0")

    if v_cpu_load is not None:
        v_cpu_load.config(text=f"{cpu_pct:5.1f}%", fg=color_for(cpu_pct, 60, 90))
    if v_cpu_clk is not None:
        v_cpu_clk.config(text=f"{stats.cpu_freq_ghz():4.2f} GHz", fg="#e0e0e0")
    if v_cpu_temp is not None:
        t = stats.cpu_temp()
        v_cpu_temp.config(text=f"{t:4.1f} C", fg=color_for(t, 65, 85))
    if v_cpu_power is not None:
        v_cpu_power.config(text=f"{stats.cpu_power_watts():5.1f} W", fg="#e0e0e0")
    if v_ram is not None:
        v_ram.config(
            text=f"{ram_used:5.1f} / {ram_total:.1f} GB",
            fg=color_for(ram_used / ram_total * 100, 70, 90),
        )

    if HAS_GPU:
        if not USE_NVIDIA:
            stats.refresh_gpu_amd()
        if v_gpu_load is not None:
            with stats.lock:
                gpu_busy = stats.gpu_busy
            v_gpu_load.config(text=f"{gpu_busy:5.1f}%", fg=color_for(gpu_busy, 60, 90))
        if v_gpu_clk is not None:
            v_gpu_clk.config(text=f"{stats.gpu_sclk:.2f} / {stats.gpu_mclk:.2f} GHz", fg="#e0e0e0")
        if v_gpu_temp is not None:
            v_gpu_temp.config(text=f"{stats.gpu_temp:4.1f} C", fg=color_for(stats.gpu_temp, 70, 85))
        if v_gpu_power is not None:
            v_gpu_power.config(text=f"{stats.gpu_power:5.1f} W", fg="#e0e0e0")
        if v_vram is not None:
            pct = (stats.gpu_vram_used / stats.gpu_vram_total * 100) if stats.gpu_vram_total else 0
            v_vram.config(
                text=f"{stats.gpu_vram_used:5.0f} / {stats.gpu_vram_total:.0f} MB",
                fg=color_for(pct, 70, 90),
            )

    root.after(1000, update)


def poll_visibility():
    global window_shown
    should_show = toggle_flag.is_set()
    if should_show != window_shown:
        if should_show:
            root.deiconify()
        else:
            root.withdraw()
        window_shown = should_show
    root.after(100, poll_visibility)


def is_window_minimized(wid):
    try:
        out = subprocess.run(
            ["xprop", "-id", wid, "WM_STATE"], capture_output=True, text=True, timeout=2,
        ).stdout
        return "Iconic" in out
    except Exception:
        return False


def find_window_for_pid(pid):
    flatpaks = flatpak_instances()
    classes = window_classes()
    for wid, _title in list_windows():
        if resolve_pid(wid, flatpaks, classes) == pid:
            return wid
    return None


_last_hook_pid = [None]
_auto_hidden = [False]


def poll_game_state():
    """Some com o HUD sozinho quando o jogo hookado fecha ou é minimizado,
    e volta quando ele é restaurado -- sem brigar com o F12 manual (só
    reage a transições, e só reaparece se quem escondeu foi essa lógica).
    Fica em silêncio enquanto o modo mover/edição (F12+M/F12+E) tá ativo,
    já que aí é normal o jogo estar minimizado de propósito."""
    with move_pending_lock:
        if move_pending["moving"]:
            root.after(1000, poll_game_state)
            return

    with fps_tracker.lock:
        hook_pid = fps_tracker.hook_pid

    if hook_pid != _last_hook_pid[0]:
        _last_hook_pid[0] = hook_pid
        if hook_pid is not None and _auto_hidden[0]:
            toggle_flag.set()
            _auto_hidden[0] = False

    if hook_pid is None:
        if toggle_flag.is_set():
            toggle_flag.clear()
            _auto_hidden[0] = True
    else:
        wid = find_window_for_pid(hook_pid)
        minimized = is_window_minimized(wid) if wid else False
        if minimized and toggle_flag.is_set():
            toggle_flag.clear()
            _auto_hidden[0] = True
        elif not minimized and _auto_hidden[0] and not toggle_flag.is_set():
            toggle_flag.set()
            _auto_hidden[0] = False

    root.after(1000, poll_game_state)


settings_win = [None]


def open_settings_window():
    if settings_win[0] is not None:
        return
    snapshot = {
        "bg_color": hud_bg_color, "bg_alpha": hud_bg_alpha,
        "disabled_rows": set(disabled_rows),
    }

    win = tk.Toplevel(root)
    settings_win[0] = win
    win.title("TomatoHud - Opções")
    win.configure(bg="#151517")
    win.attributes("-topmost", True)
    win.resizable(False, False)

    def apply_bg(color):
        global hud_bg_color
        hud_bg_color = color
        rebuild_ui(hud_scale)

    def apply_alpha(v):
        global hud_bg_alpha
        hud_bg_alpha = float(v) / 100
        root.attributes("-alpha", hud_bg_alpha)

    def pick_color():
        _, hexval = colorchooser.askcolor(color=hud_bg_color, title="Cor de fundo do HUD")
        if hexval:
            apply_bg(hexval)
            try:
                color_btn.config(bg=hexval)
            except tk.TclError:
                pass  # painel foi fechado (F12+O de novo) enquanto o seletor de cor estava aberto

    tk.Label(win, text="Cor de fundo", fg="#e0e0e0", bg="#151517").grid(
        row=0, column=0, sticky="w", padx=10, pady=(10, 4))
    color_btn = tk.Button(win, text="   ", bg=hud_bg_color, width=6, command=pick_color)
    color_btn.grid(row=0, column=1, sticky="w", padx=10, pady=(10, 4))

    tk.Label(win, text="Transparência", fg="#e0e0e0", bg="#151517").grid(
        row=1, column=0, sticky="w", padx=10, pady=4)
    alpha_scale = tk.Scale(
        win, from_=20, to=100, orient="horizontal", bg="#151517", fg="#e0e0e0",
        highlightthickness=0, troughcolor="#2a2a2e", command=apply_alpha,
    )
    alpha_scale.set(int(hud_bg_alpha * 100))
    alpha_scale.grid(row=1, column=1, sticky="w", padx=10, pady=4)

    tk.Label(
        win, text="Mostrar", fg="#e0e0e0", bg="#151517", font=("DejaVu Sans", 10, "bold"),
    ).grid(row=2, column=0, columnspan=2, sticky="w", padx=10, pady=(12, 2))

    row_i = [3]

    def toggle_row(key, var):
        if var.get():
            disabled_rows.discard(key)
        else:
            disabled_rows.add(key)
        rebuild_ui(hud_scale)

    for section, keys in ROW_SECTIONS.items():
        tk.Label(win, text=section, fg=FG_STATIC, bg="#151517").grid(
            row=row_i[0], column=0, columnspan=2, sticky="w", padx=10, pady=(6, 0))
        row_i[0] += 1
        for key in keys:
            var = tk.BooleanVar(value=key not in disabled_rows)
            tk.Checkbutton(
                win, text=ROW_LABELS[key], variable=var, fg="#e0e0e0", bg="#151517",
                selectcolor="#2a2a2e", activebackground="#151517", activeforeground="#e0e0e0",
                anchor="w", command=lambda k=key, v=var: toggle_row(k, v),
            ).grid(row=row_i[0], column=0, columnspan=2, sticky="w", padx=20)
            row_i[0] += 1

    def do_save():
        with ui_state_lock:
            x, y, scale = hud_x, hud_y, hud_scale
        save_hud_config(x, y, scale, hud_bg_color, hud_bg_alpha, disabled_rows)
        settings_win[0] = None
        win.destroy()

    def do_cancel():
        global hud_bg_color, hud_bg_alpha
        hud_bg_color = snapshot["bg_color"]
        hud_bg_alpha = snapshot["bg_alpha"]
        disabled_rows.clear()
        disabled_rows.update(snapshot["disabled_rows"])
        rebuild_ui(hud_scale)
        root.attributes("-alpha", hud_bg_alpha)
        settings_win[0] = None
        win.destroy()

    win._cancel = do_cancel

    btn_frame = tk.Frame(win, bg="#151517")
    btn_frame.grid(row=row_i[0] + 1, column=0, columnspan=2, pady=12)
    tk.Button(btn_frame, text="Salvar", command=do_save).pack(side="left", padx=6)
    tk.Button(btn_frame, text="Cancelar", command=do_cancel).pack(side="left", padx=6)

    win.protocol("WM_DELETE_WINDOW", do_cancel)


_last_options_count = [0]


def poll_options():
    with options_lock:
        count = options_toggle_count[0]
    if count != _last_options_count[0]:
        _last_options_count[0] = count
        if settings_win[0] is not None:
            settings_win[0]._cancel()
        else:
            open_settings_window()
    root.after(150, poll_options)


window_shown = True
update()
poll_visibility()
poll_game_state()
poll_move()
poll_options()
root.mainloop()
