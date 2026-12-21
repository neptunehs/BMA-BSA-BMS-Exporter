#!/usr/bin/env python3
"""Wide UI migration GUI for King's Bounty: Crossworlds.

The single input is a **mod folder**: pick it with the folder dialog (it must be
``<game>/sessions/<name>``).  Only the folder *name* identifies the mod; the game
directory is derived from the selected location (``sessions``'s parent) and then
validated by the same resource lookup (asset_lookup rules) the migration uses:
the mod's ``config.txt`` / its ``forms`` table / the game's forms table / the wide
``.ui`` files in ``data/data.kfs`` all have to resolve.  When any of those lookups
misses, the window shows one fixed sentence asking the user to put the mod folder
into the game directory and pick the corresponding folder under that game.

Output goes into the mod folder:

    * a generated file whose basename already exists as a loose file there is
      overwritten in place (keeping ``.bak_wide_ui``) -- only when its bytes
      actually change; an identical target is left untouched (``unchanged``);
    * otherwise it is written to ``<mod>/wideui/<name>``;
    * the report is ``<mod>/wideui/wide_ui_report.json`` (only when something was
      written).  When the mod has no own forms table and overrides no UI at all
      (everything inherited from addon) the whole run is a no-op.

Run:  python gui_wide_ui.py
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "lib")
if LIB not in sys.path:
    sys.path.insert(0, LIB)
if not os.path.isdir(LIB):
    raise SystemExit("lib/ is missing next to gui_wide_ui.py (self-contained layout)")

import i18n                                    # noqa: E402
import wide_ui_core as core                    # noqa: E402
from i18n import L, lang                       # noqa: E402


class WideUIApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        root.geometry("980x680")
        root.minsize(820, 540)

        self.mod_dir_var = tk.StringVar(value="")   # full selected path (hidden state)
        self.mod_var = tk.StringVar(value="")       # shown: folder name only
        self.status_var = tk.StringVar(value="")
        self._lang_var = tk.StringVar(value=i18n.LANGUAGE_NAMES[lang.code])
        self._label_refs = []                       # [(widget, i18n key)]
        self._jobs: "queue.Queue[tuple]" = queue.Queue()
        self._busy = False
        self._has_result = False
        self._last_out_dir = ""
        self._last_browse = ""

        self._build_top()
        self._build_input()
        self._build_actions()
        self._build_log()
        self._build_status()

        lang.on_change(self._apply_language)
        self._apply_language()
        self.root.after(80, self._pump)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ build
    def _reg(self, widget, key):
        self._label_refs.append((widget, key))
        widget.configure(text=L(key))
        return widget

    def _build_top(self):
        bar = tk.Frame(self.root, bg="#e8edf2")
        bar.pack(fill="x")
        self._reg(tk.Label(bar, bg="#e8edf2"), "lang_label").pack(side="left", padx=(10, 4), pady=6)
        names = [i18n.LANGUAGE_NAMES[c] for c in i18n.LANGUAGES]
        box = ttk.Combobox(bar, textvariable=self._lang_var, state="readonly", width=10,
                           values=names)
        box.current(i18n.LANGUAGES.index(lang.code))
        box.pack(side="left")
        box.bind("<<ComboboxSelected>>", self._on_lang)
        self._lang_box = box

    def _build_input(self):
        card = tk.LabelFrame(self.root, bd=1, relief="solid", padx=10, pady=8)
        card.pack(fill="x", padx=10, pady=(8, 4))

        row1 = tk.Frame(card)
        row1.pack(fill="x", pady=2)
        self._reg(tk.Label(row1, width=14, anchor="w"), "lbl_mod_dir").pack(side="left")
        tk.Entry(row1, textvariable=self.mod_var, width=28).pack(side="left")
        self._reg(tk.Button(row1, command=self._pick_mod, width=10), "btn_browse").pack(
            side="left", padx=6)
        self._hint_mod = tk.Label(row1, fg="#5a6b7c", anchor="w")
        self._hint_mod.pack(side="left", padx=6)
        # typing a different folder name clears the selected path
        self.mod_var.trace_add("write", self._on_mod_text)
        self.mod_dir_var.trace_add("write", lambda *_a: self._sync_hint())

        self._hint_out = tk.Label(card, fg="#5a6b7c", anchor="w", justify="left", wraplength=900)
        self._hint_out.pack(fill="x", pady=(6, 0))
        self._label_refs.append((self._hint_out, "hint_output"))

    def _build_actions(self):
        row = tk.Frame(self.root)
        row.pack(fill="x", padx=10, pady=4)
        self._run_btn = tk.Button(row, command=self._run, width=16)
        self._reg(self._run_btn, "btn_run").pack(side="left")
        self._open_btn = tk.Button(row, command=self._open_output, width=18, state="disabled")
        self._reg(self._open_btn, "btn_open_output").pack(side="left", padx=8)

    def _build_log(self):
        frame = tk.Frame(self.root)
        frame.pack(fill="both", expand=True, padx=10, pady=(4, 4))
        self._log_label = self._reg(tk.Label(frame, anchor="w"), "lbl_log")
        self._log_label.pack(fill="x")
        wrap = tk.Frame(frame)
        wrap.pack(fill="both", expand=True)
        self.log = tk.Text(wrap, height=18, wrap="word", state="disabled",
                           font=("Consolas", 9))
        sb = tk.Scrollbar(wrap, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

    def _build_status(self):
        bar = tk.Frame(self.root, bg="#e8edf2")
        bar.pack(fill="x")
        self._status = tk.Label(bar, textvariable=self.status_var, bg="#e8edf2", anchor="w")
        self._status.pack(fill="x", padx=10, pady=4)

    # ------------------------------------------------------------------ i18n
    def _on_lang(self, _evt=None):
        try:
            idx = [i18n.LANGUAGE_NAMES[c] for c in i18n.LANGUAGES].index(self._lang_var.get())
        except ValueError:
            return
        lang.set(i18n.LANGUAGES[idx])

    def _apply_language(self):
        i18n.apply_font(self.root)
        for widget, key in self._label_refs:
            try:
                widget.configure(text=L(key))
            except Exception:
                continue
        self.root.title(L("title"))
        self._sync_hint()
        if not self._busy and not self._has_result:
            self.status_var.set(L("status_ready"))

    # ------------------------------------------------------------------ input
    def _pick_mod(self):
        d = filedialog.askdirectory(
            title=L("dlg_mod_title"), initialdir=self._last_browse or None)
        if d:
            self._last_browse = d
            self.set_mod_dir(d)

    def set_mod_dir(self, path: str) -> None:
        """Set the selected mod folder (dialog result / tests)."""
        self.mod_dir_var.set(path or "")
        if path:
            if os.path.normpath(self.mod_var.get() or "") != os.path.normpath(
                    os.path.basename(os.path.normpath(path))):
                self.mod_var.set(os.path.basename(os.path.normpath(path)))
        else:
            self.mod_var.set("")
        self._sync_hint()

    def _on_mod_text(self, *_a):
        text = self.mod_var.get().strip()
        cur = self.mod_dir_var.get().strip()
        if cur and text != os.path.basename(os.path.normpath(cur)):
            self.mod_dir_var.set("")

    def _sync_hint(self, *_a):
        path = self.mod_dir_var.get().strip()
        if not path:
            self._hint_mod.configure(text=L("hint_mod_none"))
            return
        try:
            game, name = core.locate_mod_dir(path)
        except core.LookupMissingError:
            self._hint_mod.configure(text=L("hint_mod_outside"))
            return
        self._hint_mod.configure(text=L("hint_mod_ok", game=str(game), name=name))

    # ------------------------------------------------------------------ log
    def _log(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------------ run
    def _run(self):
        if self._busy:
            return
        path = self.mod_dir_var.get().strip()
        if not path:
            self.status_var.set(L("status_need_dir"))
            messagebox.showerror(L("input_error"), L("status_need_dir"), parent=self.root)
            return
        try:
            game_root, name = core.locate_mod_dir(path)
        except core.LookupMissingError as exc:
            self._warn_lookup(exc.detail)
            return

        self._busy = True
        self._run_btn.configure(state="disabled")
        self.status_var.set(L("status_running"))
        self._log("")
        self._log(L("log_start"))
        self._log(L("log_game", path=str(game_root)))
        self._log(L("log_mod", path=path))

        def worker():
            try:
                report = core.generate(
                    game_root, name, log=lambda m: self._jobs.put(("log", m)))
            except core.LookupMissingError as exc:
                self._jobs.put(("lookup_error", exc.detail or ""))
            except Exception as exc:                       # noqa: BLE001
                self._jobs.put(("error", "%s: %s" % (type(exc).__name__, exc)))
            else:
                self._jobs.put(("done", report))

        threading.Thread(target=worker, daemon=True).start()

    def _pump(self):
        try:
            while True:
                kind, payload = self._jobs.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "done":
                    self._on_done(payload)
                elif kind == "lookup_error":
                    self._finish_failed()
                    self._warn_lookup(payload)
                elif kind == "error":
                    self._finish_failed()
                    self._log(L("status_error", err=payload))
                    self.status_var.set(L("status_error", err=payload))
                    messagebox.showerror(L("run_error"), payload, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def _finish_failed(self):
        self._busy = False
        self._has_result = True
        self._run_btn.configure(state="normal")

    def _warn_lookup(self, detail: str):
        """One fixed sentence for every lookup failure (see module docstring)."""
        if detail:
            self._log(L("log_detail", text=detail))
        self._log(L("lookup_missing"))
        self.status_var.set(L("status_error", err=L("lookup_missing")))
        messagebox.showerror(L("lookup_error"), L("lookup_missing"), parent=self.root)

    def _on_done(self, report: dict):
        self._busy = False
        self._has_result = True
        self._run_btn.configure(state="normal")
        if report.get("noop"):
            self._last_out_dir = ""
            self._open_btn.configure(state="disabled")
            self._log(L("log_noop"))
            self.status_var.set(L("status_noop"))
            return
        generated = report.get("generated") or []
        skipped = report.get("skipped") or []
        self._last_out_dir = os.path.join(report.get("mod_dir", ""), core.WIDEUI_DIR)
        self._open_btn.configure(state="normal" if os.path.isdir(self._last_out_dir) else "disabled")

        self._log(L("log_mod", path=report.get("mod_dir", "")))
        self._log(L("log_forms_added", n=len(report.get("forms_added") or [])))
        for s in skipped:
            self._log(L("log_skipped", file=s.get("file", ""), reason=s.get("reason", "")))
        for w in report.get("warnings") or []:
            self._log(L("log_warn", text=w))
        if not generated:
            self._log(L("log_none"))
        report_path = report.get("report_path", "")
        if report.get("report_written") and report_path:
            self._log(L("log_report", path=report_path))

        created = sum(1 for g in generated if g.get("action") == "new")
        overwritten = sum(1 for g in generated if g.get("action") == "overwrite")
        written = created + overwritten
        unchanged = len(generated) - written
        self.status_var.set(L("status_done", w=written, u=unchanged, m=len(skipped)))
        if generated:
            messagebox.showinfo(
                L("summary_title"),
                L("summary_body", w=written, c=created, o=overwritten,
                  u=unchanged, report=report_path),
                parent=self.root)

    def _open_output(self):
        if not self._last_out_dir or not os.path.isdir(self._last_out_dir):
            return
        try:
            os.startfile(self._last_out_dir)               # noqa: S606 (Windows shell)
        except Exception as exc:                           # noqa: BLE001
            messagebox.showerror(L("run_error"), L("open_failed", err=exc), parent=self.root)

    def _on_close(self):
        if self._busy and not messagebox.askokcancel(
            L("confirm_quit_title"), L("confirm_quit_body"), parent=self.root
        ):
            return
        self.root.destroy()


def main() -> int:
    root = tk.Tk()
    WideUIApp(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
