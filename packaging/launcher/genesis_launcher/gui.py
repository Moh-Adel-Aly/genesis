"""GENESIS launcher window (tkinter, stdlib only). Logic lives in core / models / service_api."""
from __future__ import annotations

import datetime as _dt
import logging
import os
import queue
import shutil
import subprocess
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from . import core, firewall, models, service_api, song
from .service_ctl import ServiceProcess

log = logging.getLogger("genesis_launcher")
STATUS_COLORS = {"OK": "#1b7f3b", "WARN": "#9a6700", "FAIL": "#b42318", "INFO": "#555555"}
WINDOWS = (("This session", "session"), ("Today", "today"), ("All", "all"))


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.bundle = core.Bundle.load()
        self.paths = core.default_paths(self.bundle.manifest)
        self.service = ServiceProcess()
        self.session_start = _dt.datetime.now().astimezone()
        self.q: queue.Queue = queue.Queue()
        self.checks: list[core.Check] = []
        self.calls: list[dict] = []
        self.first_checks_done = False
        root.title("GENESIS")
        root.geometry("980x680")
        root.minsize(820, 560)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        nb = ttk.Notebook(root)
        nb.pack(fill="both", expand=True, padx=8, pady=8)
        self.status_tab = ttk.Frame(nb)
        self.models_tab = ttk.Frame(nb)
        self.song_tab = ttk.Frame(nb)
        nb.add(self.status_tab, text="Status")
        nb.add(self.song_tab, text="Song")
        nb.add(self.models_tab, text="Models")
        self._build_status()
        self._build_song()
        self._build_models()
        self.refresh_checks()
        root.after(200, self._poll)
        root.after(1000, self._tick_service)
        root.after(500, self.refresh_models)

    # ------------------------------------------------------------------ status tab
    def _build_status(self):
        f = self.status_tab
        top = ttk.Frame(f)
        top.pack(fill="x", pady=(4, 6))
        ttk.Label(top, text="GENESIS", font=("Segoe UI", 16, "bold")).pack(side="left")
        ttk.Label(top, text=f"  launcher {core.APP_VERSION}").pack(side="left")
        ttk.Button(top, text="Refresh", command=self.refresh_checks).pack(side="right")

        cols = ("status", "check", "detail")
        self.tree = ttk.Treeview(f, columns=cols, show="headings", height=13)
        for c, w in zip(cols, (70, 230, 620)):
            self.tree.heading(c, text=c.capitalize())
            self.tree.column(c, width=w, anchor="w", stretch=(c == "detail"))
        for st, color in STATUS_COLORS.items():
            self.tree.tag_configure(st, foreground=color)
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<Double-1>", self._on_row_double)

        mrow = ttk.Frame(f)
        mrow.pack(fill="x", pady=6)
        ttk.Label(mrow, text="Model:").pack(side="left")
        self.model_var = tk.StringVar()
        labels = [models.dropdown_label(m) for m in models.MODELS]
        self.model_box = ttk.Combobox(mrow, values=labels, textvariable=self.model_var, state="readonly", width=70)
        current = models.BY_ID.get(service_api.get_model(models.DEFAULT_MODEL), models.MODELS[0])
        self.model_var.set(models.dropdown_label(current))
        self.model_box.bind("<<ComboboxSelected>>", self.on_model)
        self.model_box.pack(side="left", padx=6)
        ttk.Label(mrow, text="(applies to the next generation)").pack(side="left")

        brow = ttk.Frame(f)
        brow.pack(fill="x")
        for text, cmd in (("Install / Update GENESIS", self.on_install), ("Set API key", self.on_set_key),
                          ("Open Patchbay", self.on_patchbay), ("Open setup guide", self.on_guide),
                          ("Add firewall rule", self.on_add_firewall), ("Uninstall", self.on_uninstall)):
            ttk.Button(brow, text=text, command=cmd).pack(side="left", padx=(0, 6))
        self.svc_btn = ttk.Button(brow, text="Start AI service", command=self.on_service)
        self.svc_btn.pack(side="right")
        self.svc_var = tk.StringVar(value="Service: stopped")
        ttk.Label(f, textvariable=self.svc_var).pack(fill="x", pady=(6, 0))
        self.msg = tk.Text(f, height=6, wrap="word", state="disabled", background="#f6f6f6")
        self.msg.pack(fill="x", pady=(6, 0))

    def say(self, text: str):
        self.msg.configure(state="normal")
        self.msg.insert("end", f"{_dt.datetime.now():%H:%M:%S}  {text}\n")
        self.msg.see("end")
        self.msg.configure(state="disabled")
        log.info("ui: %s", text)

    def refresh_checks(self):
        def work():
            try:
                self.q.put(("checks", core.run_checks(self.bundle, self.paths)))
            except Exception as exc:  # never crash the window on a check
                self.q.put(("error", f"checks failed: {exc}"))
        threading.Thread(target=work, daemon=True).start()

    def _poll(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "checks":
                    self._show_checks(payload)
                elif kind == "error":
                    self.say(payload)
                elif kind == "fw":
                    self._fw_done(payload)
                elif kind == "song":
                    self._song_done(payload)
                elif kind == "song_progress":
                    self._song_progress(payload)
                elif kind == "song_applied":
                    self._song_applied(payload)
        except queue.Empty:
            pass
        self.root.after(200, self._poll)

    def _show_checks(self, checks):
        self.checks = checks
        self.tree.delete(*self.tree.get_children())
        for c in checks:
            self.tree.insert("", "end", values=(c.status, c.label, c.detail), tags=(c.status,))
        if not self.first_checks_done:
            self.first_checks_done = True
            key = next((c for c in checks if c.id == "api_key"), None)
            local = service_api.load_local()
            if key and key.detail == core.KEY_MISSING and not local.get("key_prompt_shown"):
                local["key_prompt_shown"] = True
                service_api.save_local(local)
                self.say("No Anthropic API key yet: opening the key window (you can also run offline).")
                self.root.after(300, self.on_set_key)

    # ------------------------------------------------------------------ actions
    def on_model(self, _event=None):
        m = models.model_from_label(self.model_var.get())
        where = service_api.set_model(m.id)
        if m.id == models.OFFLINE:
            self.say("Offline (no AI): applies when the AI service is (re)started.")
        elif where == "live":
            self.say(f"Model: {m.label}. Used from the next generation (one already running keeps its model).")
        else:
            self.say(f"Model: {m.label} (used when the AI service starts).")

    def on_install(self):
        running = core.bitwig_running(self.bundle.manifest["host"]["bitwig"]["processPattern"])
        if running:
            messagebox.showwarning("GENESIS", "Bitwig is running.\n\nClose Bitwig completely, then click "
                                   "Install / Update again.")
            return
        plan = core.plan_install(self.bundle, self.paths)
        if plan.errors:
            messagebox.showerror("GENESIS", "Cannot install:\n\n" + "\n".join(plan.errors))
            return
        todo = [a for a in plan.actions if a.action != "up-to-date"]
        if not todo:
            self.say("GENESIS files are already up to date.")
            self._firewall_step()
            return
        lines = [f"{'Replace' if a.action == 'replace' else 'Copy'} {a.name}\n   -> {a.destination}" for a in todo]
        if plan.skipped:
            lines.append("\nNot included: " + "; ".join(plan.skipped))
        if not messagebox.askyesno("GENESIS", "Install these files?\n\n" + "\n".join(lines) +
                                   "\n\nExisting files are backed up first."):
            return
        try:
            for line in core.execute_install(plan, self.bundle, self.paths):
                self.say(line)
            self.say("Files installed. Start Bitwig through Patchbay (Load) so it picks up GENESIS.")
        except core.InstallRefused as exc:
            messagebox.showwarning("GENESIS", str(exc))
            self.refresh_checks()
            return
        except OSError as exc:
            messagebox.showerror("GENESIS", f"Install failed: {exc}\nFiles installed before the error are kept and recorded; Uninstall removes them. Fix the problem and run Install again.")
            self.refresh_checks()
            return
        self._firewall_step()

    def on_set_key(self):
        saved = service_api.prompt_key(self.root)
        if saved is None:
            messagebox.showerror("GENESIS", "The key window is not available in this build.")
            return
        self.say("API key saved on this PC (Windows Credential Manager)." if saved
                 else "No key saved. Offline mode stays available.")
        if saved and self.service.running():
            self.say("Stop and start the AI service to use the new key.")
        self.refresh_checks()

    def _key_missing(self) -> bool:
        key = next((c for c in self.checks if c.id == "api_key"), None)
        return key is None or key.detail == core.KEY_MISSING

    def on_service(self):
        if self.service.running():
            self.service.stop()
            self.say("AI service stopped.")
        else:
            m = models.model_from_label(self.model_var.get())
            provider = "local" if m.id == models.OFFLINE or self._key_missing() else "anthropic"
            if provider == "local" and m.id != models.OFFLINE:
                self.say("No API key: starting offline (no AI). Use 'Set API key' to enable AI.")
            self.service.start(provider, m.id, env_file=self.paths.dotenv)
            self.say("AI service starting...")
        self._tick_service(reschedule=False)

    def _tick_service(self, reschedule=True):
        self.svc_var.set("Service: " + self.service.status())
        self.svc_btn.configure(text="Stop AI service" if self.service.running() else "Start AI service")
        if reschedule:
            self.root.after(1000, self._tick_service)

    def on_patchbay(self):
        pb = self.paths.patchbay_dir
        if pb is None:
            messagebox.showinfo("GENESIS", "Patchbay was not found.\n\nGet Patchbay 0.36.0-dev.17 for Windows from its "
                                "GitHub releases page (shaboogen-dev/Patchbay), unzip it to C:\\BML\\ and open it "
                                "once. Details: Open setup guide.")
            return
        ui = pb / "bml-ui.cmd"
        try:
            os.startfile(str(ui if ui.exists() else pb))
            self.say(f"Opened Patchbay ({pb}). Start Bitwig with Patchbay's Load button.")
        except OSError as exc:
            messagebox.showerror("GENESIS", f"Could not open Patchbay: {exc}")

    def on_guide(self):
        src = self.bundle.doc("setup.md")
        if src is None:
            messagebox.showerror("GENESIS", "setup guide not found in this build")
            return
        dst = core.state_dir() / "docs"
        dst.mkdir(parents=True, exist_ok=True)
        for name in ("setup.md", "troubleshooting.md"):
            p = self.bundle.doc(name)
            if p:
                shutil.copy2(p, dst / name)
        subprocess.Popen(["notepad.exe", str(dst / "setup.md")])

    # ------------------------------------------------------------------ firewall (UAC)
    def _fw_name_port(self):
        h = self.bundle.manifest["host"]
        return h["firewallRuleName"], int(h["bridgePort"])

    def _continue_skip(self, title: str, text: str, ok: str = "Continue", skip: str = "Skip") -> bool:
        """Modal explanation in the GENESIS window before Windows shows its UAC prompt."""
        win = tk.Toplevel(self.root)
        win.title(title)
        win.transient(self.root)
        win.resizable(False, False)
        ttk.Label(win, text=text, wraplength=460, justify="left").pack(padx=16, pady=(16, 10))
        choice = {"v": False}

        def pick(v):
            choice["v"] = v
            win.destroy()
        row = ttk.Frame(win)
        row.pack(pady=(0, 14))
        ttk.Button(row, text=ok, command=lambda: pick(True)).pack(side="left", padx=6)
        ttk.Button(row, text=skip, command=lambda: pick(False)).pack(side="left", padx=6)
        win.protocol("WM_DELETE_WINDOW", lambda: pick(False))
        win.grab_set()
        self.root.wait_window(win)
        return choice["v"]

    def _firewall_step(self):
        """Last step of Install / Update, and the 'Add firewall rule' button."""
        name, port = self._fw_name_port()
        state = firewall.rule_present(name)
        if state is None:
            self.say("Firewall rule: cannot check on this system.")
            self.refresh_checks()
            return
        if state:
            self.say("Block outside access to GENESIS (port 58017): already in place.")
            self._remember_fw_skip(False)
            self.refresh_checks()
            return
        if not self._continue_skip("Block outside access to GENESIS (port 58017)", firewall.EXPLAIN_ADD):
            self._fw_done(firewall.Outcome("skipped", firewall.SKIPPED_TEXT, "WARN"))
            return
        self.say("Waiting for Windows permission (UAC)...")

        def work():
            try:
                out = firewall.ensure_rule(present=lambda: firewall.rule_present(name), confirm=lambda: True,
                                           name=name, port=port)
            except Exception as exc:
                out = firewall.Outcome("failed", f"Firewall step failed: {exc}", "FAIL")
            self.q.put(("fw", out))
        threading.Thread(target=work, daemon=True).start()

    def _remember_fw_skip(self, skipped: bool):
        local = service_api.load_local()
        if bool(local.get("firewall_skipped")) != skipped:
            local["firewall_skipped"] = skipped
            service_api.save_local(local)

    def _fw_done(self, out):
        self.say(out.message)
        if out.state in ("skipped", "cancelled"):
            self._remember_fw_skip(True)
        elif out.state in ("added", "present", "removed", "absent"):
            self._remember_fw_skip(False)
        if out.level == "FAIL":
            messagebox.showwarning("GENESIS", out.message)
        self.refresh_checks()

    def on_add_firewall(self):
        self._firewall_step()

    def _on_row_double(self, _event=None):
        sel = self.tree.selection()
        if sel and self.tree.item(sel[0])["values"][1] == "Firewall block rule (58017)":
            self._firewall_step()

    def on_uninstall(self):
        if not messagebox.askyesno("GENESIS", "Remove the GENESIS device and bridge from this PC?\n\n"
                                   "A copy of each file is kept in the GENESIS backup folder."):
            return
        try:
            for line in core.execute_uninstall(self.bundle, self.paths):
                self.say(line)
        except core.InstallRefused as exc:
            messagebox.showwarning("GENESIS", str(exc))
            return
        except OSError as exc:
            messagebox.showerror("GENESIS", f"Uninstall failed: {exc}")
        name, _port = self._fw_name_port()
        if firewall.rule_present(name):
            if self._continue_skip("Remove the GENESIS firewall rule?", firewall.EXPLAIN_REMOVE,
                                   ok="Remove rule", skip="Keep rule"):
                self.say("Waiting for Windows permission (UAC)...")

                def work():
                    try:
                        out = firewall.remove_rule(present=lambda: firewall.rule_present(name),
                                                   confirm=lambda: True, name=name)
                    except Exception as exc:
                        out = firewall.Outcome("failed", f"Firewall step failed: {exc}", "FAIL")
                    self.q.put(("fw", out))
                threading.Thread(target=work, daemon=True).start()
                return
            self.say("Firewall rule kept.")
        self.refresh_checks()

    # ------------------------------------------------------------------ models tab
    # ------------------------------------------------------------------ song tab
    def _build_song(self):
        f = self.song_tab
        ttk.Label(f, wraplength=900, justify="left", text=(
            "Load a reference track to set GENESIS to its key, scale, phrase length, rhythm and lane "
            "activity. The analysis runs on this PC; the audio is never uploaded. To apply, start the "
            "service on the Status tab and have Bitwig open with GENESIS on the 'Slot 1 track'.")
        ).pack(anchor="w", pady=(4, 8))
        row = ttk.Frame(f)
        row.pack(fill="x")
        self.song_pick_btn = ttk.Button(row, text="Choose song...", command=self.on_song_pick)
        self.song_pick_btn.pack(side="left")
        self.song_path = tk.StringVar(value="(no file chosen)")
        ttk.Label(row, textvariable=self.song_path).pack(side="left", padx=8)
        opts = ttk.Frame(f)
        opts.pack(fill="x", pady=(6, 0))
        self.song_whole = tk.BooleanVar(value=False)
        self.song_notes = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text=f"Whole song (default: a {song.QUICK_SECONDS} s section, faster)",
                        variable=self.song_whole).pack(side="left")
        ttk.Checkbutton(opts, text="Detect notes (slower, better key)", variable=self.song_notes).pack(
            side="left", padx=12)
        ttk.Label(opts, text="Tempo:").pack(side="left", padx=(12, 0))
        self.song_tempo = tk.StringVar(value=_TEMPO_AUTO)
        self.song_tempo_box = ttk.Combobox(opts, values=[_TEMPO_AUTO], textvariable=self.song_tempo,
                                           state="readonly", width=34)
        self.song_tempo_box.pack(side="left", padx=4)
        row2 = ttk.Frame(f)
        row2.pack(fill="x", pady=6)
        self.song_analyze_btn = ttk.Button(row2, text="Analyze", command=self.on_song_analyze, state="disabled")
        self.song_analyze_btn.pack(side="left")
        self.song_cancel_btn = ttk.Button(row2, text="Cancel", command=self.on_song_cancel, state="disabled")
        self.song_cancel_btn.pack(side="left", padx=4)
        self.song_progress = ttk.Progressbar(row2, length=220, maximum=1.0)
        self.song_progress.pack(side="left", padx=8)
        ttk.Label(row2, text="Device slot:").pack(side="left", padx=(12, 0))
        self.song_slot = tk.StringVar(value="1")
        ttk.Combobox(row2, values=["1", "2", "3", "4"], textvariable=self.song_slot, state="readonly",
                     width=3).pack(side="left", padx=4)
        self.song_apply_btn = ttk.Button(row2, text="Apply ticked to GENESIS", command=self.on_song_apply,
                                         state="disabled")
        self.song_apply_btn.pack(side="left", padx=8)
        self.song_status = tk.StringVar()
        ttk.Label(f, textvariable=self.song_status, foreground="#555555", wraplength=900,
                  justify="left").pack(anchor="w")
        ttk.Label(f, text="Settings (double-click a row to tick or untick it):").pack(anchor="w", pady=(6, 0))
        cols = ("apply", "what", "value", "confidence", "why")
        self.song_tree = ttk.Treeview(f, columns=cols, show="headings", height=9)
        for c, title, w in (("apply", "Apply", 60), ("what", "Setting", 140), ("value", "Found", 160),
                            ("confidence", "Confidence", 110), ("why", "Note", 380)):
            self.song_tree.heading(c, text=title)
            self.song_tree.column(c, width=w, anchor="w")
        self.song_tree.pack(fill="x")
        self.song_tree.bind("<Double-1>", self.on_song_toggle)
        ttk.Label(f, text="Also found (set these yourself):").pack(anchor="w", pady=(6, 0))
        self.song_info = ttk.Treeview(f, columns=("what", "value", "confidence", "note"), show="headings",
                                      height=3)
        for c, title, w in (("what", "What", 140), ("value", "Found", 160), ("confidence", "Confidence", 110),
                            ("note", "Note", 440)):
            self.song_info.heading(c, text=title)
            self.song_info.column(c, width=w, anchor="w")
        self.song_info.pack(fill="x")
        self.song_plan: list = []
        self.song_run = None

    def on_song_pick(self):
        if self.song_run is not None:
            return                                  # finish or cancel the running analysis first
        path = filedialog.askopenfilename(title="Choose a song", filetypes=list(song.AUDIO_TYPES))
        if path:
            self.song_path.set(path)
            self.song_analyze_btn.configure(state="normal")
            self.song_apply_btn.configure(state="disabled")
            self.song_plan = []
            self.song_tree.delete(*self.song_tree.get_children())
            self.song_info.delete(*self.song_info.get_children())
            self.song_status.set("")
            self.song_tempo.set(_TEMPO_AUTO)
            self.song_tempo_box.configure(values=[_TEMPO_AUTO])

    def on_song_analyze(self):
        if self.song_run is not None:
            return
        self.song_analyze_btn.configure(state="disabled")
        self.song_apply_btn.configure(state="disabled")
        self.song_cancel_btn.configure(state="normal")
        self.song_progress["value"] = 0
        self.song_status.set("Analyzing...")
        self.song_pick_btn.configure(state="disabled")
        opts = song.Options(whole_song=self.song_whole.get(), notes=self.song_notes.get(),
                            tempo=_tempo_value(self.song_tempo.get()))
        try:
            run = song.Run(
                Path(self.song_path.get()), opts,
                on_progress=lambda frac, msg: self.q.put(("song_progress", (frac, msg))),
                on_log=lambda msg: None,
                on_done=lambda result, err: self.q.put(("song", (run, result, err))))
            self.song_run = run
            run.start()
        except OSError as exc:
            self.song_run = None
            self._song_done((None, None, f"Could not start the analysis ({type(exc).__name__})."))

    def on_song_cancel(self):
        if self.song_run is not None:
            self.song_run.cancel()

    def _song_progress(self, payload):
        frac, msg = payload
        self.song_progress["value"] = max(0.0, min(1.0, frac))
        self.song_status.set(msg)

    def _song_done(self, payload):
        run, result, err = payload
        if run is not None and run is not self.song_run:
            return                                  # result of an older run: ignore
        self.song_run = None
        self.song_analyze_btn.configure(state="normal")
        self.song_cancel_btn.configure(state="disabled")
        self.song_pick_btn.configure(state="normal")
        if err or not isinstance(result, dict):
            self.song_progress["value"] = 0
            self.song_status.set("Analysis failed: " + (err or "no result"))
            self.say("song analysis: " + (err or "no result").splitlines()[0])
            return
        self.song_progress["value"] = 1.0
        self.song_plan = [dict(r) for r in result.get("plan", [])]
        self._song_fill_plan()
        self.song_info.delete(*self.song_info.get_children())
        try:
            for r in song.info_rows(result):
                self.song_info.insert("", "end", values=(r["label"], r["display"], _conf_text(r["confidence"]),
                                                         r["note"]))
        except (KeyError, TypeError, ValueError):
            pass
        try:
            labels = [_TEMPO_AUTO] + [_tempo_label(c) for c in song.tempo_choices(result)]
            self.song_tempo_box.configure(values=labels)
        except (KeyError, TypeError, ValueError):
            pass
        warnings = (result.get("analysis") or {}).get("warnings") or []
        self.song_status.set("Done. Check the ticked rows, then apply them to the device."
                             + ("  Note: " + " ".join(warnings) if warnings else ""))
        self.say("song analysis finished")

    def _song_fill_plan(self):
        self.song_tree.delete(*self.song_tree.get_children())
        for i, r in enumerate(self.song_plan):
            self.song_tree.insert("", "end", iid=str(i), values=(
                "[x]" if r.get("apply") else "[ ]", r.get("label", ""), r.get("display", ""),
                _conf_text(r.get("confidence", 0.0)), "" if r.get("reason") == "ok" else r.get("reason", "")))
        self.song_apply_btn.configure(state="normal" if any(r.get("apply") for r in self.song_plan)
                                      else "disabled")

    def on_song_toggle(self, event=None):
        if event is not None and self.song_tree.identify_region(event.x, event.y) != "cell":
            return                                  # header, separator or empty area
        item = self.song_tree.identify_row(event.y) if event is not None else self.song_tree.focus()
        if not item:
            return
        r = self.song_plan[int(item)]
        r["apply"] = not r.get("apply")
        r["reason"] = "chosen by user" if r["apply"] else "unticked"
        self._song_fill_plan()

    def on_song_apply(self):
        rows = [dict(r) for r in self.song_plan if r.get("apply")]
        slot = int(self.song_slot.get())
        self.song_apply_btn.configure(state="disabled")
        self.song_status.set("Sending to GENESIS...")

        def work():                                 # network + bridge: never on the Tk thread
            try:
                self.q.put(("song_applied", (True, song.apply_to_device(slot, rows))))
            except Exception as exc:
                self.q.put(("song_applied", (False, str(exc))))
        threading.Thread(target=work, daemon=True).start()

    def _song_applied(self, payload):
        ok, msg = payload
        self.song_apply_btn.configure(state="normal" if any(r.get("apply") for r in self.song_plan)
                                      else "disabled")
        if not ok:
            self.song_status.set("Could not set the device: " + msg)
            return
        self.song_status.set(msg + " Press NEW COMP on GENESIS to generate in this style.")
        self.say(msg)

    def _build_models(self):
        f = self.models_tab
        top = ttk.Frame(f)
        top.pack(fill="x", pady=4)
        ttk.Label(top, text="Show:").pack(side="left")
        self.window_var = tk.StringVar(value=WINDOWS[0][0])
        box = ttk.Combobox(top, values=[w[0] for w in WINDOWS], textvariable=self.window_var, state="readonly",
                           width=14)
        box.bind("<<ComboboxSelected>>", lambda e: self.refresh_models(reschedule=False))
        box.pack(side="left", padx=6)
        ttk.Button(top, text="Export CSV", command=self.on_export).pack(side="right")
        self.metrics_var = tk.StringVar()
        ttk.Label(top, textvariable=self.metrics_var).pack(side="left", padx=12)

        cols = [c for c, _ in models.MODEL_COLUMNS]
        self.mtree = ttk.Treeview(f, columns=cols, show="headings", height=5)
        for c, title in models.MODEL_COLUMNS:
            self.mtree.heading(c, text=title)
            self.mtree.column(c, width=120 if c == "failures" else 78, anchor="w")
        self.mtree.pack(fill="x")

        self.canvas = tk.Canvas(f, height=150, background="white", highlightthickness=0)
        self.canvas.pack(fill="x", pady=6)

        ttk.Label(f, text="Recent results").pack(anchor="w")
        self.rtree = ttk.Treeview(f, columns=models.RECENT_COLUMNS, show="headings", height=8)
        for c in models.RECENT_COLUMNS:
            self.rtree.heading(c, text=c)
            self.rtree.column(c, width=110, anchor="w")
        self.rtree.pack(fill="both", expand=True)

        rate = ttk.Frame(f)
        rate.pack(fill="x", pady=6)
        ttk.Label(rate, text="Rate what is playing now:").pack(side="left")
        ttk.Button(rate, text="\U0001F44D", width=4, command=lambda: self.on_rate(1)).pack(side="left", padx=4)
        ttk.Button(rate, text="\U0001F44E", width=4, command=lambda: self.on_rate(-1)).pack(side="left")
        ttk.Label(rate, text="  note (optional):").pack(side="left")
        self.note_var = tk.StringVar()
        ttk.Entry(rate, textvariable=self.note_var, width=50).pack(side="left", padx=4)
        self.rate_var = tk.StringVar()
        ttk.Label(rate, textvariable=self.rate_var).pack(side="left", padx=6)

    def _window(self) -> str:
        return dict(WINDOWS)[self.window_var.get()]

    def refresh_models(self, reschedule=True):
        try:
            now = _dt.datetime.now().astimezone()
            since = models.window_start(self._window(), now, self.session_start)
            summ, raw, status = service_api.metrics_view(service_api.since_iso(self._window(), now,
                                                                               self.session_start))
            calls = models.filter_rows([models.normalize_call(r) for r in raw], since)
            self.calls = calls
            agg = models.summary_to_agg(summ) if summ is not None else models.aggregate(calls)
            self.metrics_var.set("" if status == "ok" else status)
            self.mtree.delete(*self.mtree.get_children())
            for row in models.model_table_rows(agg):
                self.mtree.insert("", "end", values=row)
            self.rtree.delete(*self.rtree.get_children())
            for row in models.recent_table_rows(calls):
                self.rtree.insert("", "end", values=row)
            self._draw_bars(agg)
        except Exception as exc:
            self.metrics_var.set(f"metrics display error: {type(exc).__name__}")
            log.exception("metrics refresh")
        if reschedule:
            self.root.after(5000, self.refresh_models)

    def _draw_bars(self, agg):
        c = self.canvas
        c.delete("all")
        width = max(c.winfo_width(), 600)
        charts = (("Approval rate", models.bar_values(agg, "approval_rate"), 1.0, models.fmt_pct),
                  ("Avg rating (-1..+1)", models.bar_values(agg, "avg_rating"), 1.0, lambda v: f"{v:+.2f}"),
                  ("Cost / approved", models.bar_values(agg, "cost_per_approved"), None, models.fmt_usd))
        cw = width / len(charts)
        for i, (title, vals, vmax, fmt) in enumerate(charts):
            x0 = i * cw + 10
            c.create_text(x0, 10, text=title, anchor="w", font=("Segoe UI", 9, "bold"))
            if not vals:
                c.create_text(x0, 40, text="no data", anchor="w", fill="#888")
                continue
            top = vmax or max(abs(v) for _, v in vals) or 1.0
            for j, (label, v) in enumerate(vals):
                y = 30 + j * 28
                bar = (cw - 150) * min(abs(v) / top, 1.0)
                color = "#2f6fdf" if v >= 0 else "#d9534f"
                c.create_text(x0, y + 8, text=label, anchor="w")
                c.create_rectangle(x0 + 75, y, x0 + 75 + bar, y + 16, fill=color, outline="")
                c.create_text(x0 + 80 + bar, y + 8, text=fmt(v), anchor="w")

    def on_rate(self, value: int):
        res = service_api.rate(value, self.note_var.get().strip()[:200])
        self.rate_var.set(("thumbs up" if value > 0 else "thumbs down") + f": {res}")
        if res == "saved":
            self.note_var.set("")
        self.refresh_models(reschedule=False)

    def on_export(self):
        path = filedialog.asksaveasfilename(defaultextension=".csv", filetypes=[("CSV", "*.csv")],
                                            initialfile="genesis-model-calls.csv")
        if not path:
            return
        with open(path, "w", newline="", encoding="utf-8") as fh:
            n = models.write_csv(self.calls, fh)
        self.say(f"Exported {n} calls to {path}")

    def on_close(self):
        try:
            if self.song_run is not None:
                self.song_run.cancel()
            if self.service.running():
                self.svc_var.set("Service: stopping...")
                self.root.update_idletasks()
                self.service.stop()
        finally:
            self.root.destroy()


def run_gui() -> int:
    root = tk.Tk()
    try:
        ttk.Style(root).theme_use("vista")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()
    return 0


_TEMPO_AUTO = "Auto (detect)"


def _tempo_label(choice) -> str:
    return f"{float(choice['bpm']):.1f} bpm ({choice.get('why', '')})"


def _tempo_value(label: str):
    """Combobox text -> bpm for song.Options, or None for Auto."""
    if not label or label == _TEMPO_AUTO:
        return None
    try:
        bpm = float(label.split(" bpm", 1)[0])
    except ValueError:
        return None
    return bpm if 40.0 <= bpm <= 250.0 else None


def _conf_text(c) -> str:
    """0.72 -> '72 % (high)'."""
    try:
        c = float(c)
    except (TypeError, ValueError):
        return ""
    return f"{round(100 * c)} % ({song.confidence_level(c)})"
