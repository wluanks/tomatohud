#!/usr/bin/env python3
"""Resolução de PID de janelas, compartilhada entre o picker e o
--attach: apps Flatpak rodam em namespace de PID próprio, então o PID que
o X11/xdotool reporta pra janela deles não bate com nada no host. Casa
pela WM_CLASS com "flatpak ps" pra achar o PID real; só cai pro xdotool
quando não é um app Flatpak."""
import subprocess


def flatpak_instances():
    """appid -> pid real do host, pra cada instância flatpak rodando."""
    out = subprocess.run(["flatpak", "ps"], capture_output=True, text=True).stdout
    result = {}
    for line in out.splitlines():
        cols = line.split("\t")
        if len(cols) >= 3 and cols[1].isdigit():
            result[cols[2]] = int(cols[1])
    return result


def window_classes():
    """wid -> WM_CLASS (segunda parte, ex. 'org.vinegarhq.Sober')."""
    out = subprocess.run(["wmctrl", "-lx"], capture_output=True, text=True).stdout
    result = {}
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 4:
            continue
        wid, cls = parts[0], parts[2]
        result[wid] = cls.split(".", 1)[-1] if "." in cls else cls
    return result


def list_windows():
    """[(wid, title), ...] excluindo o desktop."""
    out = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True).stdout
    entries = []
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        wid, _, _host, title = parts
        if title.strip() in ("", "Área de trabalho", "Desktop"):
            continue
        entries.append((wid, title))
    return entries


def resolve_pid(wid, flatpaks=None, classes=None):
    if flatpaks is None:
        flatpaks = flatpak_instances()
    if classes is None:
        classes = window_classes()
    wm_class = classes.get(wid, "")
    for appid, host_pid in flatpaks.items():
        if wm_class and wm_class in appid:
            return host_pid
    pid_s = subprocess.run(
        ["xdotool", "getwindowpid", wid], capture_output=True, text=True,
    ).stdout.strip()
    return int(pid_s) if pid_s.isdigit() else None
