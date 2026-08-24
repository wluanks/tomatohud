<p align="right"><a href="README.pt-BR.md">Ler em Português (Brasil)</a></p>

# TomatoHud (beta)

A FPS/hardware HUD for Linux that attaches to **any game that's already
running** — no need to close and reopen anything, no `LD_PRELOAD`, no
dependency on the game cooperating. Shows real FPS, frametime, CPU/GPU
usage/clock/temperature/power, RAM and VRAM.

## How it works

Most Linux FPS overlays rely on `LD_PRELOAD` intercepting
`glXSwapBuffers`/`vkQueuePresentKHR` — which only works if you launch the
game *through* the tool, and breaks completely with sandboxed apps
(Flatpak) or engines that skip the public function and call the driver
directly (common in modern engines, including Mesa itself).

TomatoHud uses **uprobes** (kernel-level, via `bpftrace`) instead: it
plants a trigger directly on whatever frame-presentation point the
process already has loaded — trying several candidates in priority order
(X11 Present, Mesa driver, GLX, EGL, Wayland) and **actually verifying
the candidate gets called** before accepting it, not just that the
symbol exists. If the hook goes quiet mid-game (the app switched
rendering paths), it re-validates on its own. This works on already
running processes, crosses Flatpak sandboxes automatically, and doesn't
need the game's cooperation.

## Tested on

- **Distro:** Linux Mint 22.3 (Zena)
- **Kernel:** 6.8.0-117-lowlatency
- **Graphical session:** X11, Cinnamon (`X-Cinnamon`)
- **CPU:** Intel Xeon E5-2683 v4
- **GPU:** NVIDIA GeForce RTX 3050 6GB (proprietary driver 595.84, `nvidia-smi`)

Global hotkeys and the move mode depend on X11 (they use `python-xlib`
directly) — they're not expected to work under plain Wayland without
XWayland.

## Requirements

- Linux with `bpftrace` (kernel with uprobe support — practically any
  modern kernel has this)
- `sudo` (`bpftrace` needs privilege to plant the uprobe)
- `python3-xlib`, `xdotool`, `wmctrl`
- Tkinter (`python3-tk`)

## Usage

```bash
tomatohud                    # open the HUD
tomatohud --stop              # close it
tomatohud --list              # list open windows to pick and attach
tomatohud --pid <N>           # attach directly to PID N
tomatohud --attach [seconds]  # wait for a new app to open (default 3s) and auto-attach
tomatohud --run <command...>  # launch this command already hooked
tomatohud --help
```

`--attach` detects the new app two ways in parallel (a new X11 window
with an exposed PID, and a new process with a graphics library loaded),
so it also works with minimal apps that don't expose a PID via X11.

## Hotkeys (inside the HUD)

- **F12** — show/hide
- **Shift+F12** — reset the FPS average
- **Ctrl+F12** — close TomatoHud
- **F12 + M** — toggle move mode: while on, hold the left mouse button
  anywhere on screen and drag to move the HUD; scroll to resize. Press
  again to turn off and save.
- **F12 + E** — same move mode, but meant for use *inside* a fullscreen
  game: sends a Super+D to reveal the HUD, enters edit mode; press F12+E
  again to save and restore the windows.
- **F12 + O** — open/close the options panel (background color,
  transparency, which rows to show).

F12 combos don't need to be simultaneous: press F12 first, then the
letter within ~1.5s, no rush. The letter always has to come *after*
F12, never before — M/E/O are normal keys the rest of the time (typing
them anywhere else is completely unaffected), and are only watched for
that ~1.5s right after an actual F12 press.

The HUD hides itself automatically when the hooked game closes or is
minimized, and comes back when it's restored (without fighting a manual
F12 toggle).

## Known limitations (beta)

- Needs `sudo` for every attach (`bpftrace` requires privilege to plant
  the uprobe) — there's no way around this while keeping the technique.
- Hardware detection focuses on AMD/Intel (via `hwmon`/`amdgpu`) and
  NVIDIA (via `nvidia-smi`); other combinations may not show everything.
- On NVIDIA cards, GPU stats need the **proprietary** driver installed
  (`nvidia-smi` has to work). The open `nouveau` driver exposes no
  hwmon/VRAM sensors at all for recent NVIDIA GPUs, so the GPU name
  shows up but every stat row stays blank — and performance itself takes
  a big hit too, since nouveau can't reclock Turing/Ampere GPUs properly.
- Tested on Cinnamon/X11. On plain Wayland (no XWayland) the global
  hotkeys and move mode won't work, since they depend on X11.

## License

MIT

---

## Step-by-step installation and usage

1. **Install the dependencies:**
   ```bash
   sudo apt install bpftrace xdotool wmctrl python3-tk python3-xlib
   ```
2. **Clone the repository** into `~/.local/share`:
   ```bash
   git clone https://github.com/ddkznx/tomatohud.git ~/.local/share/tomatohud
   ```
3. **Make the scripts executable:**
   ```bash
   chmod +x ~/.local/share/tomatohud/tomatohud-cli ~/.local/share/tomatohud/hook/tomatohud-*
   ```
4. **Create a `tomatohud` command** on your `PATH`:
   ```bash
   mkdir -p ~/.local/bin
   ln -s ~/.local/share/tomatohud/tomatohud-cli ~/.local/bin/tomatohud
   ```
   Make sure `~/.local/bin` is in your `PATH` (add
   `export PATH="$HOME/.local/bin:$PATH"` to your `~/.bashrc` or
   `~/.zshrc` if it isn't, then restart your terminal).
5. **Open your game normally** (however you always launch it — Steam,
   Flatpak, a native binary, doesn't matter).
6. **Attach the HUD to it.** Pick whichever is easiest:
   ```bash
   tomatohud --list          # pick the game's window from a list
   # or
   tomatohud --pid $(pgrep -f nome-do-jogo)
   # or, BEFORE opening the game:
   tomatohud --attach        # then open the game within 3 seconds
   ```
   You'll be asked for your `sudo` password — that's `bpftrace` planting
   the uprobe, it's expected.
7. **Check the HUD** — it should already show live FPS. If it says `--`,
   give it a couple seconds; some engines take a moment for the first
   verified frame.
8. **Reposition it** if you want: hold `F12`, tap `M`, drag it where you
   like with the left mouse button held, scroll to resize, then hit
   `F12+M` again to save.
9. **When you're done**, close it with `tomatohud --stop` (or `Ctrl+F12`
   inside the HUD).
