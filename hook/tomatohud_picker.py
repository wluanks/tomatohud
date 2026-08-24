#!/usr/bin/env python3
import os
import subprocess
import sys
import tkinter as tk

HOOK_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HOOK_DIR)
from tomatohud_winutil import flatpak_instances, window_classes, list_windows as _list_windows_raw


def list_windows():
    flatpaks = flatpak_instances()
    classes = window_classes()
    entries = []
    for wid, title in _list_windows_raw():
        wm_class = classes.get(wid, "")
        pid = None
        for appid, host_pid in flatpaks.items():
            if wm_class and wm_class in appid:
                pid = host_pid
                break
        if pid is None:
            pid_s = subprocess.run(
                ["xdotool", "getwindowpid", wid], capture_output=True, text=True,
            ).stdout.strip()
            pid = int(pid_s) if pid_s.isdigit() else None
        entries.append((pid, title))
    return entries


def attach(pid):
    subprocess.Popen(
        [f"{HOOK_DIR}/tomatohud-attach", str(pid)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    root.destroy()


root = tk.Tk()
root.title("TomatoHud - escolher jogo")
root.configure(bg="#0c0c0e")
root.geometry("520x360")

tk.Label(
    root, text="Clique numa janela pra fechar e reabrir com o hook do TomatoHud:",
    fg="#e0e0e0", bg="#0c0c0e", font=("DejaVu Sans", 10), wraplength=500, justify="left",
).pack(padx=10, pady=(10, 4), anchor="w")

frame = tk.Frame(root, bg="#0c0c0e")
frame.pack(fill="both", expand=True, padx=10, pady=10)

scrollbar = tk.Scrollbar(frame)
scrollbar.pack(side="right", fill="y")

listbox = tk.Listbox(
    frame, bg="#151517", fg="#e0e0e0", selectbackground="#c084fc",
    font=("DejaVu Sans Mono", 10), yscrollcommand=scrollbar.set, activestyle="none",
)
listbox.pack(side="left", fill="both", expand=True)
scrollbar.config(command=listbox.yview)

windows = list_windows()
for pid, title in windows:
    label = f"[{pid if pid else '?'}]  {title}"
    listbox.insert("end", label)
    if pid is None:
        listbox.itemconfig("end", fg="#5f6368")

status = tk.Label(root, text="", fg="#8a8a8a", bg="#0c0c0e", font=("DejaVu Sans", 9))
status.pack(padx=10, pady=(0, 10), anchor="w")


def on_select(event):
    sel = listbox.curselection()
    if not sel:
        return
    pid, title = windows[sel[0]]
    if pid is None:
        status.config(
            text="Essa janela não expõe PID (comum em apps minimalistas de teste), não dá pra reabrir automaticamente.",
        )
        return
    attach(pid)


listbox.bind("<Double-Button-1>", on_select)

root.mainloop()
