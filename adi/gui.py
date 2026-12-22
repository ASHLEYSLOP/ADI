"""The window: one big Make Image button and a line of plain-English text under it."""

import errno
import json
import logging
import os
import queue
import secrets
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import tkinter as tk
from dataclasses import replace
from functools import partial
from tkinter import font as tkfont
from tkinter import messagebox, ttk

from adi import devices, elevate, logs
from adi.common import (
    APP_NAME,
    IS_LINUX,
    IS_MAC,
    IS_WIN,
    VERSION,
    Status,
    downloads_dir,
    flush_to_disk,
    human_size,
    os_description,
    resource_root,
    run_quiet,
    tool_env,
    work_parent,
)

# For testing without real drives: ADI_DEV_ALLOW_VIRTUAL=1 offers attached disk images,
# and ADI_DEV_FAIL=rescue,hdiutil makes those methods fail so the fallbacks run.
ALLOW_VIRTUAL = os.environ.get("ADI_DEV_ALLOW_VIRTUAL") == "1"
DEV_FAIL = os.environ.get("ADI_DEV_FAIL", "")
DEV_RETRY_LIMIT = os.environ.get("ADI_DEV_RETRY_LIMIT", "")

log = logging.getLogger(__name__)

# After Stop, the worker stops its tool (up to about 10 s), then saves what was read,
# reporting as it goes. If it says nothing for this long, it's stuck: closing the
# window gives up on it.
QUIET_WHILE_STOPPING = 60
# How often, in ms, the window looks for a Greaseweazle while it's idle, so the
# 40-track box is there before Make Image is clicked. Listing USB serial ports is
# quick and needs no permission.
LOOK_FOR_GREASEWEAZLES_EVERY = 2000

TEXT = {
    "ready": "Put your disk in the drive, then click Make Image.",
    "looking": "Looking for your disk…",
    "nothing": "I can't find a disk. Have you plugged in your drive and put a disk in it?",
    "empty_cd": "Your CD drive is plugged in, but there's no disc in it. Put one in, "
    "wait a few seconds, then click Make Image.",
    "empty_floppy": "Your floppy drive is plugged in, but there's no disk in it. "
    "Put one in, then click Make Image.",
    "choose": "I found more than one disk. Pick the one to image, then click Make Image.",
    "password_mac": "Your Mac will ask for your password so I can read the disk.",
    "password_win": "Windows will ask if this app can make changes. Click Yes so I can read "
    "the disk. (It only reads it. Nothing on the disk is changed.)",
    "password_linux": "Your computer will ask for your password so I can read the disk.",
    "auth": "I need your computer's permission to read the disk. Click Make Image to try again.",
    "gone": "The disk was taken out before I finished. Put it back in and click "
    "Make Image to start again.",
    "space": "There isn't enough free space on this computer for this disk. It needs "
    "about {need}. Free up some space and try again.",
    "changed": "The disk in the drive isn't the one you picked, so I left it alone. "
    "Click Make Image to look again.",
    "crash": "Something went wrong on my end. Please click Make Image to try again.",
    "kept": "Something went wrong before I finished. Everything I'd read is in {path}. "
    "Copy it somewhere else soon: that folder gets cleared out.",
    "no_method": "I don't have a way to read this kind of disk on this computer.",
    "own_disk": "I'm running from the disk you picked, so I can't image it. Copy me onto "
    "this computer, open me from there, and try again.",
    "stopped": "Stopped. Click Make Image to start again.",
    "stopping": "Stopping… I'll save what I've read so far.",
    "forty": "40-track 5¼-inch disk",
    "getting_ready": "Getting the disk ready…",
    # When an app is using the disk and won't let go (adi/access.py).
    "busy_app": "{app} is using this disk.",
    "busy_app_why": "{app} is using this disk ({why}).",
    "busy": "I only read the disk, so taking over won't change it. Anything {app} was "
    "saving to the disk could be lost.",
    # Windows never forces: the app keeps the disk, and can go on changing it.
    "busy_windows": "I can read the disk while {app} has it open, but if it changes "
    "something meanwhile, the copy could be damaged. The disk itself is safe.",
    "anyway": "Image anyway",
    "retry": "Try again",
    "cancel": "Cancel",
    "cancelling": "Stopping…",
    "tip": "Tip: write-protect floppies first. On a 3½-inch disk, slide the little tab "
    "so you can see through the hole.",
}

PALETTES = {
    "light": {
        "bg": "#F5F3EF",
        "text": "#1F2328",
        "muted": "#6B6F76",
        "accent": "#2F6FDB",
        "hover": "#2559B5",
        "off": "#B8BCC4",
        "on_accent": "#FFFFFF",
        "link": "#2559B5",
    },
    "dark": {
        "bg": "#1E1F22",
        "text": "#ECECEC",
        "muted": "#9A9DA3",
        "accent": "#4C8DF6",
        "hover": "#3B78DD",
        "off": "#4A4D52",
        "on_accent": "#FFFFFF",
        "link": "#7FB0FF",
    },
}


def dark_mode():
    try:
        if IS_MAC:
            return (
                run_quiet(["defaults", "read", "-g", "AppleInterfaceStyle"], 5)[1].strip() == "Dark"
            )
        if IS_WIN:
            import winreg

            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
            )
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
        if IS_LINUX:
            return (
                "dark"
                in run_quiet(
                    ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"], 5
                )[1]
            )
    except Exception:  # ruff: ignore[BLE001, S110] baseline: review in the cleanup
        pass
    return False


class BigButton(tk.Canvas):
    """A large rounded button that looks the same on every system."""

    def __init__(self, master, text, command, colors, font, scale):
        w, h, r = int(300 * scale), int(92 * scale), int(22 * scale)
        super().__init__(
            master, width=w, height=h, highlightthickness=0, bd=0, bg=colors["bg"], cursor="hand2"
        )
        self.colors, self.command = colors, command
        self.enabled, self.hover = True, False
        pts = [
            r,
            2,
            w - r,
            2,
            w - 2,
            2,
            w - 2,
            r,
            w - 2,
            h - r,
            w - 2,
            h - 2,
            w - r,
            h - 2,
            r,
            h - 2,
            2,
            h - 2,
            2,
            h - r,
            2,
            r,
            2,
            2,
        ]
        self.shape = self.create_polygon(pts, smooth=True, fill=colors["accent"], outline="")
        self.label = self.create_text(
            w // 2, h // 2, text=text, fill=colors["on_accent"], font=font
        )
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<ButtonRelease-1>", lambda e: self.enabled and self.command())

    def _hover(self, on):
        self.hover = on
        self._paint()

    def set(self, text=None, enabled=None):
        if text is not None:
            self.itemconfigure(self.label, text=text)
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        self._paint()

    def _paint(self):
        c = self.colors
        fill = c["off"] if not self.enabled else (c["hover"] if self.hover else c["accent"])
        self.itemconfigure(self.shape, fill=fill)


class Channel:
    """The window's end of the socket the worker reports on.

    One listener runs for the window's whole life. Each job gets a new token, and
    a worker is let in only if it says the current job's token. A token lets in
    one connection, once: it is on the worker's command line, where other
    accounts on the computer can see it.
    """

    def __init__(self, q):
        self.q = q
        self.srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(4)
        self.srv.settimeout(0.5)
        self.port = self.srv.getsockname()[1]
        self.conn = None
        self.gen = 0
        self.expected = None  # (token, gen) of the job whose worker hasn't connected yet
        self.lock = threading.Lock()
        self.closed = False
        threading.Thread(target=self._serve, daemon=True).start()

    def expect(self, token):
        with self.lock:
            self.gen += 1
            self.conn = None
            self.expected = (token, self.gen)
            return self.gen

    def _serve(self):
        while not self.closed:
            try:
                conn, _ = self.srv.accept()
            except TimeoutError:  # wakes us now and then to notice close()
                continue
            except OSError:
                time.sleep(0.2)
                continue
            threading.Thread(target=self._talk, args=(conn,), daemon=True).start()

    def _talk(self, conn):
        try:
            conn.settimeout(15)
            reader = conn.makefile("r", encoding="utf-8")
            hello = json.loads(reader.readline() or "{}")
            token = str(hello.get("token", ""))
            with self.lock:
                expected = self.expected
                if not expected or not secrets.compare_digest(token, expected[0]):
                    conn.close()
                    return
                self.expected = None
            conn.settimeout(None)
        except (OSError, ValueError, AttributeError):
            conn.close()
            return
        gen = expected[1]
        self.conn = conn
        self.q.put({"type": "connected", "gen": gen})
        try:
            for line in reader:
                msg = json.loads(line)
                msg["gen"] = gen
                self.q.put(msg)
        except (OSError, ValueError, TypeError):
            pass
        self.q.put({"type": "eof", "gen": gen})

    def send(self, msg):
        if self.conn:
            try:
                self.conn.sendall((json.dumps(msg) + "\n").encode())
            except OSError:
                pass

    def close(self):
        self.closed = True
        with self.lock:
            self.gen += 1
            self.expected = None
        for s in (self.conn, self.srv):
            try:
                if s:
                    s.close()
            except OSError:
                pass


class App:
    def __init__(self):
        if IS_WIN:
            try:
                import ctypes

                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:  # ruff: ignore[BLE001, S110] baseline: review in the cleanup
                pass
        self.root = root = tk.Tk(className="ADI")
        root.title(APP_NAME)
        root.resizable(False, False)
        self.c = c = PALETTES["dark" if dark_mode() else "light"]
        root.configure(bg=c["bg"])
        # Tk's scaling is screen pixels per point; 96/72 is an ordinary 96 DPI screen.
        scale = 1.0 if IS_MAC else max(1.0, float(root.tk.call("tk", "scaling")) / (96 / 72))
        self._set_icon()

        family = tkfont.nametofont("TkDefaultFont").actual("family")
        big = tkfont.Font(family=family, size=24 if IS_MAC else 18, weight="bold")
        self.f_text = tkfont.Font(family=family, size=14 if IS_MAC else 11)
        small = tkfont.Font(family=family, size=11 if IS_MAC else 9)
        self.f_link = tkfont.Font(family=family, size=14 if IS_MAC else 11, underline=True)
        self.f_bold = tkfont.Font(family=family, size=14 if IS_MAC else 11, weight="bold")
        self.wrap = wrap = int(370 * scale)
        self.scale = scale

        frame = tk.Frame(root, bg=c["bg"], padx=int(26 * scale), pady=int(24 * scale))
        frame.pack(fill="both", expand=True)
        self.button = BigButton(frame, "Make Image", self.on_click, c, big, scale)
        self.button.pack()
        # For a Greaseweazle only, so shown only when one is plugged in (show_forty).
        # Off to start with; it stays as set until ADI closes.
        self.forty = tk.BooleanVar(value=False)
        self.forty_box = tk.Checkbutton(
            frame,
            text=TEXT["forty"],
            variable=self.forty,
            bg=c["bg"],
            fg=c["text"],
            activebackground=c["bg"],
            activeforeground=c["text"],
            selectcolor=c["bg"],
            highlightthickness=0,
            font=self.f_text,
        )
        self.message = tk.Label(
            frame,
            text=TEXT["ready"],
            wraplength=wrap,
            justify="center",
            bg=c["bg"],
            fg=c["text"],
            font=self.f_text,
            height=4,
        )
        self.message.pack(pady=(int(14 * scale), 4), fill="x")
        holder = tk.Frame(frame, bg=c["bg"], height=int(14 * scale), width=int(300 * scale))
        holder.pack_propagate(False)
        holder.pack()
        self.bar = ttk.Progressbar(holder, mode="determinate", maximum=100)
        self.after_bar = tk.Frame(frame, bg=c["bg"])
        self.after_bar.pack(fill="x")
        self.link = tk.Label(
            self.after_bar,
            text="Show me",
            bg=c["bg"],
            fg=c["link"],
            font=self.f_link,
            cursor="hand2",
        )
        self.link.bind("<ButtonRelease-1>", lambda e: self.reveal())
        # Stop: small, under the bar, while a job runs. What's been read is kept.
        self.stop = tk.Label(
            self.after_bar,
            text="Stop",
            bg=c["bg"],
            fg=c["link"],
            font=self.f_link,
            cursor="hand2",
        )
        self.stop.bind("<ButtonRelease-1>", lambda e: self.on_stop())
        self.choices = tk.Frame(self.after_bar, bg=c["bg"])
        self.choice = tk.IntVar(value=-1)
        tk.Label(
            frame,
            text=TEXT["tip"],
            wraplength=wrap,
            justify="center",
            bg=c["bg"],
            fg=c["muted"],
            font=small,
        ).pack(side="bottom", pady=(int(12 * scale), 0))

        root.bind("<Return>", lambda e: self.on_click())
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.report_callback_exception = lambda *exc: log.error("error in the window", exc_info=exc)
        if IS_MAC:
            root.createcommand("tk::mac::Quit", self.on_close)
            root.createcommand("tkAboutDialog", self.about)

        self.q: queue.Queue[dict] = queue.Queue()
        self.channel = Channel(self.q)
        self.busy = False
        self.job_gen = None
        self.job_done = True
        self.launch = None
        self.pending = []
        self.result_path = None
        self.placing = False  # moving a result into Downloads
        self.stopping = False  # Stop was clicked (or the window closed) during this job
        self.closing = False  # close once the job and that are done
        self.question = None  # the worker's question about an app using the disk, if open
        self.question_box: tk.Toplevel | None = None
        self.heard = time.monotonic()  # when the worker last said anything
        root.after(100, self.poll)
        self.looking = False  # for a Greaseweazle, just now
        self.look_again_for_greaseweazles()
        if os.environ.get("ADI_DEV_AUTOCLICK") == "1":  # testing: press the button once
            root.after(1500, lambda: self.button.event_generate("<ButtonRelease-1>", x=20, y=20))
        root.update_idletasks()
        w, h = root.winfo_reqwidth(), root.winfo_reqheight()
        x = (root.winfo_screenwidth() - w) // 2
        y = (root.winfo_screenheight() - h) // 3
        root.geometry(f"+{x}+{y}")

    def _set_icon(self):
        try:
            img = tk.PhotoImage(file=os.path.join(resource_root(), "assets", "icon-256.png"))
            self.root.iconphoto(True, img)
            self._icon = img
        except tk.TclError:
            pass

    # ------------------------------------------------------------ small helpers

    def say(self, text):
        self.message.configure(text=text)

    def set_busy(self, busy, text=None):
        self.busy = busy
        self.button.set("Working…" if busy else "Make Image", enabled=not busy)
        self.forty_box.configure(state="disabled" if busy else "normal")
        if text:
            self.say(text)
        if not busy:
            self.progress(False)

    def progress(self, fraction):
        """None: moving stripes; a number: that far along; False: hidden."""
        if fraction is False:
            self.bar.stop()
            self.bar.pack_forget()
            return
        if not self.bar.winfo_ismapped():
            self.bar.pack(fill="x", expand=True)
        if fraction is None:
            if str(self.bar.cget("mode")) != "indeterminate":
                self.bar.configure(mode="indeterminate")
                self.bar.start(12)
        else:
            if str(self.bar.cget("mode")) != "determinate":
                self.bar.stop()
                self.bar.configure(mode="determinate")
            self.bar["value"] = max(0.0, min(100.0, fraction * 100))

    def idle(self, text):
        self.end_question()
        self.hide_stop()
        self.set_busy(False, text)
        if self.closing and not self.placing:  # the person closed the window meanwhile
            self._quit()

    def show_link(self, path):
        self.result_path = path
        self.link.pack(pady=(6, 0))

    def hide_link(self):
        self.result_path = None
        self.link.pack_forget()

    def show_forty(self, shown):
        """The 40-track box: shown while a Greaseweazle is plugged in."""
        if shown:
            self.forty_box.pack(after=self.button, pady=(8, 0))
        else:
            self.forty_box.pack_forget()

    def show_stop(self):
        self.stop.pack(pady=(6, 0))

    def hide_stop(self):
        self.stop.pack_forget()

    def reveal(self):
        p = self.result_path
        if not p:
            return
        if IS_MAC:
            subprocess.Popen(["open", "-R", p])  # ruff: ignore[S607] baseline: review in the cleanup
        elif IS_WIN:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])  # ruff: ignore[S607] baseline: review in the cleanup
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(p)], env=tool_env("xdg-open"))  # ruff: ignore[S607] baseline: review in the cleanup

    def show_choices(self, targets):
        self.pending = targets
        self.choice.set(-1)
        for child in self.choices.winfo_children():
            child.destroy()
        for i, t in enumerate(targets):
            tk.Radiobutton(
                self.choices,
                text=t.describe(),
                variable=self.choice,
                value=i,
                bg=self.c["bg"],
                fg=self.c["text"],
                activebackground=self.c["bg"],
                activeforeground=self.c["text"],
                selectcolor=self.c["bg"],
                highlightthickness=0,
                font=self.f_text,
                anchor="w",
            ).pack(fill="x", anchor="w")
        self.choices.pack(pady=(6, 0))
        self.say(TEXT["choose"])

    def clear_choices(self):
        self.pending = []
        self.choices.pack_forget()

    def about(self):
        messagebox.showinfo(
            APP_NAME,
            f"{APP_NAME} {VERSION}\n\nMakes full images of floppies, "
            "CDs and other disks, deleted parts and all.\n\n"
            "Free and open source: github.com/ASHLEYSLOP/ADI",
        )

    # ------------------------------------------------------------ the flow

    def on_click(self):
        if self.busy:
            return
        if self.pending:
            i = self.choice.get()
            if i < 0:
                self.say(TEXT["choose"])
                return
            target = self.pending[i]
            self.clear_choices()
            self.start(target)
            return
        self.hide_link()
        self.set_busy(True, TEXT["looking"])
        self.progress(None)

        def look():
            try:
                self.q.put({"type": "scan", "scan": devices.scan(ALLOW_VIRTUAL)})
            except Exception:
                log.exception("looking for disks failed")
                self.q.put({"type": "scan", "scan": devices.Scan(), "failed": True})

        threading.Thread(target=look, daemon=True).start()

    def look_again_for_greaseweazles(self):
        """Looks for a Greaseweazle now, unless a job is running, and again in a
        couple of seconds. (Make Image looks too, with the disks.)"""
        if not self.busy and not self.looking:
            self.looking = True
            threading.Thread(target=self.look_for_greaseweazles, daemon=True).start()
        self.root.after(LOOK_FOR_GREASEWEAZLES_EVERY, self.look_again_for_greaseweazles)

    def look_for_greaseweazles(self):
        """Is a Greaseweazle plugged in? (On its own thread.)"""
        try:
            found = bool(devices.find_greaseweazles())
        except Exception:
            log.exception("looking for a Greaseweazle failed")
            found = False
        self.q.put({"type": "greaseweazles", "found": found})

    def on_scan(self, found):
        self.show_forty(any(t.kind == "flux" for t in found.targets))
        if not found.targets:
            if devices.EMPTY_CD in found.empty_drives:
                self.idle(TEXT["empty_cd"])
            elif devices.EMPTY_FLOPPY in found.empty_drives:
                self.idle(TEXT["empty_floppy"])
            else:
                self.idle(TEXT["nothing"])
        elif len(found.targets) == 1:
            self.start(found.targets[0])
        else:
            self.idle(TEXT["choose"])
            self.show_choices(found.targets)

    def start(self, target):
        self.stopping = False
        if target.kind == "flux" and self.forty.get():
            target = replace(target, extra={**target.extra, "forty_track": True})
        self.set_busy(True, "Getting ready…")
        self.progress(None)
        log.info("imaging %s: %s %s %s", target.describe(), target.kind, target.id, target.extra)
        token = secrets.token_hex(16)
        gen = self.channel.expect(token)
        args = [
            "--port",
            str(self.channel.port),
            "--token",
            token,
            "--target",
            target.encode(),
            "--work-parent",
            tempfile.gettempdir(),
        ]
        if not IS_WIN:
            args += ["--uid", str(os.getuid()), "--gid", str(os.getgid())]
        if ALLOW_VIRTUAL:
            args.append("--allow-virtual")
        if DEV_FAIL:
            args += ["--dev-fail", DEV_FAIL]
        if DEV_RETRY_LIMIT:
            args += ["--dev-retry-limit", DEV_RETRY_LIMIT]
        # A Greaseweazle is a USB serial device: no admin needed, except on Linux.
        need_admin = (target.kind != "flux" or IS_LINUX) and not target.extra.get("virtual")
        if elevate.will_ask(need_admin):
            # Say what's coming before it comes: on Windows the "Yes/No" prompt holds
            # everything up until it's answered, so this has to be on screen first.
            self.say(
                TEXT["password_mac" if IS_MAC else "password_win" if IS_WIN else "password_linux"]
            )
            self.root.update_idletasks()
        try:
            launch = elevate.launch_worker(args, need_admin)
        except elevate.AuthCancelled:
            self.idle(TEXT["auth"])
            return
        except Exception:
            log.exception("couldn't start the worker")
            self.idle(TEXT["crash"])
            return
        self.launch, self.job_gen, self.job_done = launch, gen, False

        def watch():
            code = launch.wait()
            log.info("the worker exited with code %s %s", code, launch.stderr.strip())
            self.q.put(
                {"type": "exited", "gen": gen, "code": code, "auth": launch.auth_cancelled(code)}
            )

        threading.Thread(target=watch, daemon=True).start()

    def poll(self):
        try:
            while True:
                self.handle(self.q.get_nowait())
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def handle(self, msg):
        kind = msg["type"]
        if kind == "scan":
            if msg.get("failed"):  # not the same as finding no disk
                self.idle(TEXT["crash"])
            else:
                self.on_scan(msg["scan"])
            return
        if kind == "placed":
            self.placed(msg)
            return
        if kind == "greaseweazles":
            self.looking = False
            if not self.busy:  # a job's own scan has the last word until it ends
                self.show_forty(msg["found"])
            return
        if msg.get("gen") != self.job_gen or self.job_done:
            return
        self.heard = time.monotonic()
        if kind == "connected":
            self.say(TEXT["getting_ready"])
            if not self.stopping:
                self.show_stop()
        elif kind == "busy":
            if not self.stopping:
                self.ask_busy(msg)
        elif kind == "busy_over":
            if msg.get("id") == self.question:  # the app let go while the question was open
                self.end_question()
                self.say(TEXT["getting_ready"])
                self.show_stop()
        elif kind == "status":
            if not self.stopping:  # "Stopping…" stays until the result
                self.say(msg["text"])
            self.progress(msg.get("fraction"))
        elif kind == "finishing":  # checksums and the receipt, which Stop can't stop
            self.hide_stop()
        elif kind == "done":
            self.job_done = True
            self.finish(msg)
        elif kind == "error":
            self.job_done = True
            code = msg.get("code")
            log.error("the worker stopped with %r: %s", code, msg.get("detail", ""))
            if code == "space":
                self.idle(TEXT["space"].format(need=human_size(int(msg.get("detail") or 0))))
            elif code == "kept":
                self.idle(TEXT["kept"].format(path=msg.get("detail")))
            else:
                self.idle(TEXT.get(code, TEXT["crash"]))
        elif kind == "cancelled":
            self.job_done = True
            self.idle(TEXT["stopped"])
        elif kind == "exited" and msg.get("auth"):
            self.job_done = True
            self.idle(TEXT["auth"])
        elif kind in ("eof", "exited"):
            # Anything still in flight arrives first; then, if there was no result, say so.
            self.root.after(1500, self._lost, msg["gen"])

    def _lost(self, gen):
        if gen == self.job_gen and not self.job_done:
            log.error("the worker went away without a result")
            self.job_done = True
            self.idle(TEXT["crash"])

    def finish(self, msg):
        self.end_question()
        status, hint, stopped = msg.get("status"), msg.get("hint"), msg.get("stopped")
        try:
            src, name = check_result(msg.get("path"), msg.get("name"))
        except ValueError:
            log.exception("refused the worker's result")
            self.idle(TEXT["crash"])
            return
        # Moving it can mean copying gigabytes to another drive, so it's done off the
        # window's own thread, which would otherwise freeze.
        self.hide_stop()
        self.placing = True
        self.say("Finishing up…")
        self.progress(None)

        def move():
            try:
                dest, in_home = place(src, name)
            except OSError as e:
                log.exception("couldn't move %s into place", src)
                self.q.put({"type": "placed", "src": src, "error": why_not_placed(e)})
                return
            log.info("%s result put in %s", status, dest)
            shutil.rmtree(os.path.dirname(src), ignore_errors=True)  # the emptied ADI-xxxx folder
            self.q.put(
                {
                    "type": "placed",
                    "status": status,
                    "hint": hint,
                    "stopped": stopped,
                    "dest": dest,
                    "in_home": in_home,
                }
            )

        threading.Thread(target=move, daemon=True).start()

    def placed(self, msg):
        self.placing = False
        if msg.get("error"):
            self.idle(
                f"I made the image but couldn't put it in your Downloads folder "
                f"({msg['error']}). It's in {msg['src']}. Copy it somewhere else soon: "
                "that folder gets cleared out."
            )
        else:
            self.show_link(msg["dest"])
            self.idle(
                result_text(
                    msg["status"], msg["hint"], msg["dest"], msg["in_home"], msg.get("stopped")
                )
            )

    def on_close(self):
        if self.placing:  # stopping a copy halfway would only leave a mess
            self.closing = True
            self.say("Finishing up… I'll close as soon as your image is in place.")
            return
        if self.busy and not self.job_done and self.launch:
            # Like Stop: what's been read is kept, so wait for it to be saved first.
            if self.closing:  # closed twice: already on its way
                return
            if not self.stopping:
                if not messagebox.askyesno(
                    APP_NAME,
                    "The disk isn't finished yet. Stop, keep what I've read so far, and close?",
                    icon="warning",
                ):
                    return
                self.send_stop()
            self.closing = True
            self.say("Stopping… I'll close once what I've read is saved.")
            self.heard = time.monotonic()
            self.root.after(5000, self.close_if_stuck)
            return
        self._quit()

    def on_stop(self):
        """The Stop button. The worker keeps what it has read, and says when it's saved."""
        if not self.busy or self.job_done or self.stopping:
            return
        self.send_stop()
        self.say(TEXT["stopping"])

    def send_stop(self):
        self.stopping = True
        self.end_question()
        self.hide_stop()
        self.channel.send({"type": "cancel"})
        self.heard = time.monotonic()

    def ask_busy(self, msg):
        """An app is using the disk and the worker can't have it: asks what to do.
        The worker keeps trying meanwhile, and says busy_over if the app lets go."""
        app = msg.get("app") or "Another app"
        why = msg.get("why")
        head = TEXT["busy_app_why" if why else "busy_app"].format(app=app, why=why)
        self.end_question()
        self.question = msg.get("id")
        self.hide_stop()  # Cancel is in the question
        self.say(head)
        self.show_question(head, TEXT["busy_windows" if IS_WIN else "busy"].format(app=app))

    def answer_busy(self, choice):
        """One of the question's buttons: "anyway", "retry" or "cancel"."""
        if self.question is None or self.job_done:
            return
        self.channel.send({"type": "answer", "id": self.question, "choice": choice})
        self.end_question()
        if choice == "cancel":  # a real stop too, in case the disk is let go meanwhile
            self.send_stop()
            self.say(TEXT["cancelling"])
        else:
            self.say(TEXT["getting_ready"])
            self.show_stop()
        self.heard = time.monotonic()

    def end_question(self):
        if self.question is not None:
            self.question = None
            self.hide_question()

    def show_question(self, head, body):
        c = self.c
        pad = int(20 * self.scale)
        box = self.question_box = tk.Toplevel(self.root, bg=c["bg"], padx=pad, pady=pad)
        box.title(APP_NAME)
        box.resizable(False, False)
        box.transient(self.root)
        for text, font, gap in ((head, self.f_bold, 0), (body, self.f_text, int(8 * self.scale))):
            tk.Label(
                box,
                text=text,
                font=font,
                wraplength=self.wrap,
                justify="left",
                bg=c["bg"],
                fg=c["text"],
            ).pack(anchor="w", pady=(gap, 0))
        row = tk.Frame(box, bg=c["bg"])
        row.pack(anchor="e", pady=(int(16 * self.scale), 0))
        for choice in ("anyway", "retry", "cancel"):
            tk.Button(
                row,
                text=TEXT[choice],
                command=partial(self.answer_busy, choice),
                highlightbackground=c["bg"],
            ).pack(side="left", padx=(int(8 * self.scale), 0))
        box.protocol("WM_DELETE_WINDOW", lambda: self.answer_busy("cancel"))
        box.bind("<Escape>", lambda e: self.answer_busy("cancel"))
        self.root.bell()
        box.lift()
        box.focus_force()

    def hide_question(self):
        if self.question_box is not None:
            self.question_box.destroy()
            self.question_box = None

    def close_if_stuck(self):
        """While stopping to close: closes anyway if the worker has gone quiet."""
        if self.placing or time.monotonic() - self.heard < QUIET_WHILE_STOPPING:
            self.root.after(5000, self.close_if_stuck)
            return
        log.error("the worker said nothing for %s s after Stop, so closing", QUIET_WHILE_STOPPING)
        self._quit()

    def _quit(self):
        if self.launch and not self.job_done:
            self.launch.kill()
        self.channel.close()
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def result_text(status, hint, dest, in_home, stopped=None):
    where = (
        "your Downloads folder" if not in_home else "the “Disk Images” folder in your home folder"
    )
    folder = os.path.basename(dest)
    if stopped == "cancelled":
        return (
            f"Stopped. I saved what I'd read so far in {where}, in “{folder}”. "
            "Its receipt says what's missing."
        )
    if stopped == "error":
        return (
            f"Something went wrong before I finished, but I saved what I'd read in {where}, "
            f"in “{folder}”."
        )
    if stopped:  # the disk went away
        return (
            f"The disk was taken out before I finished. I saved what I'd read in {where}, "
            f"in “{folder}”, and its receipt says what's missing. Put the disk back in and "
            "click Make Image to try again."
        )
    if status == Status.COMPLETE:
        return (
            f"Done! Your image is in {where}, in “{folder}”.\n"
            "You can take the disk out and put in the next one."
        )
    if status == Status.PARTIAL:
        return (
            f"Done, but part of this disk couldn't be read, so it may be damaged. "
            f"I saved everything I could in {where}, in “{folder}”."
        )
    if hint == "greaseweazle":
        return (
            "Your Greaseweazle is connected, but I couldn't read a disk through it. "
            "Check there's a disk in the floppy drive, and that the drive has power "
            "and is plugged into the Greaseweazle."
        )
    report = f"I put a problem report in {where} with the details."
    if hint == "firmware":
        return (
            "Your Greaseweazle needs its firmware updated (or is still in update mode), "
            f"so I couldn't use it. {report}"
        )
    if hint == "space":
        return (
            "This computer ran out of free space while I was reading the disk. "
            f"Free up some space and try again. {report}"
        )
    if hint == "permission":
        fix = (
            "Install pkexec, or start me with sudo, then try again."
            if IS_LINUX
            else "Click Make Image to try again, and allow it when asked."
        )
        return f"Your computer wouldn't let me read the disk, so it isn't the disk's fault. {fix} {report}"
    return (
        "Sorry, I couldn't read this disk. You could try cleaning it gently, or "
        f"trying another drive. I put a problem report in {where} in case "
        "someone wants to look at it."
    )


def is_plain_name(name):
    """True for a file or folder name that can't lead out of the folder it's put in."""
    return isinstance(name, str) and name not in ("", ".", "..") and os.path.basename(name) == name


def same_folder(a, b):
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def check_result(path, name):
    """The folder a worker's "done" names, as (path, name), if our worker could have made it.

    The worker builds <work parent>/ADI-xxxx/<name> and, on Mac and Linux, gives it to
    the signed-in person. Anything else raises ValueError, so a connection that
    somehow got the job's token still can't make the window move other files.
    """
    if not isinstance(path, str) or not is_plain_name(name) or os.path.basename(path) != name:
        raise ValueError(f"not a result folder: {path!r}, {name!r}")
    work = os.path.dirname(path)
    if not os.path.basename(work).startswith("ADI-") or not same_folder(
        os.path.dirname(work), work_parent(tempfile.gettempdir())
    ):
        raise ValueError(f"not in a work folder: {path!r}")
    if os.path.islink(work) or os.path.islink(path) or not os.path.isdir(path):
        raise ValueError(f"not a real folder: {path!r}")
    if not IS_WIN and os.lstat(work).st_uid != os.getuid():
        raise ValueError(f"made by someone else: {path!r}")
    return path, name


def place(src, name):
    """Moves the finished folder into Downloads, or ~/Disk Images if that isn't allowed."""
    if not is_plain_name(name):
        raise ValueError(f"not a plain folder name: {name!r}")
    homes = [downloads_dir(), os.path.join(os.path.expanduser("~"), "Disk Images")]
    last_error: PermissionError | None = None
    for i, parent in enumerate(homes):
        try:
            os.makedirs(parent, exist_ok=True)
            dest = os.path.join(parent, name)
            n = 2
            while os.path.exists(dest):
                dest = os.path.join(parent, f"{name} ({n})")
                n += 1
            move_folder(src, dest)
            return dest, i > 0
        except PermissionError as e:
            last_error = e
    assert last_error is not None  # both places refused
    raise last_error


def move_folder(src, dest):
    """Moves a folder so that `dest` either appears whole or not at all.

    On the same drive that's a rename. Across drives it's a copy: first a check that
    there's room, then a copy under a hidden name, renamed only once it's complete,
    and the original deleted only after that. A copy that fails is removed.
    """
    try:
        os.rename(src, dest)
        return
    except PermissionError:
        raise
    except OSError as e:  # another drive (EXDEV), or a filesystem that can't rename
        log.info("copying %s, as it can't be renamed: %s", src, e)
    parent = os.path.dirname(dest)
    needed = folder_size(src)
    if shutil.disk_usage(parent).free < needed:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC), parent)
    partial = os.path.join(parent, f".{os.path.basename(dest)}.partial")
    try:
        shutil.copytree(src, partial)
        for dirpath, _, names in os.walk(partial):  # safely on the drive before src goes
            for n in names:
                flush_to_disk(os.path.join(dirpath, n))
        os.rename(partial, dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    shutil.rmtree(src, ignore_errors=True)


def folder_size(path):
    return sum(
        os.path.getsize(os.path.join(dirpath, f))
        for dirpath, _, files in os.walk(path)
        for f in files
    )


def why_not_placed(error):
    """A few plain words for why moving the result failed."""
    if isinstance(error, shutil.Error):  # copytree lists every file that failed
        return "some files couldn't be copied"
    if error.errno == errno.ENOSPC:
        return "there isn't enough free space there"
    return error.strerror or type(error).__name__


def run():
    logs.start(os.path.join(logs.log_dir(), "ADI.log"))
    logs.log_uncaught()
    log.info("%s %s on %s", APP_NAME, VERSION, os_description())
    App().run()
