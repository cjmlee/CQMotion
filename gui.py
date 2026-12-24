#!/usr/bin/env python3
"""
CQMotion - end-to-end workflow for contraction analysis from CQ1 image files.

  Setup       pick folders (TIF input, ImageJ, Fiji, output) + parameters -> config.json
  Treatments  one box per well  (Sample_Replicate, e.g. "Control_1")      -> metadata.csv
  Run         Convert / Analyze / Aggregate / Plot  (or All)  with a live log
  About       how to use the app

Run:  python gui.py     (or run_gui.bat / CQMotion.exe)
"""
from __future__ import annotations

import contextlib
import io
import os
import queue
import re
import threading
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import colorchooser, filedialog, messagebox, ttk
from types import SimpleNamespace

import appinfo
import pipeline as P
import plot_style as PS
import stats_utils as SU

ACCENT = "#b23b3b"      # muted Foo-Lab red
INK = "#222"
MUTE = "#666"
OKGREEN = "#1a7f37"
ERRRED = "#c0392b"
LOGBG = "#12161a"
LOGFG = "#d6dde3"


class TextQueueWriter(io.TextIOBase):
    """stdout shim: forwards writes to a queue the GUI drains on its own loop."""
    def __init__(self, q: queue.Queue):
        self.q = q

    def write(self, s: str) -> int:
        if s:
            self.q.put(s)
        return len(s)

    def flush(self) -> None:
        pass


class App(tk.Tk):
    STAGES = ("convert", "analyze", "aggregate", "plot", "all")

    def __init__(self):
        super().__init__()
        self.title(f"{appinfo.APP_NAME}  {appinfo.APP_VERSION}")
        self.geometry("1080x820")
        self.minsize(920, 680)
        self._init_style()
        self._set_window_icon()

        self.q: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.well_entries: dict[str, tk.StringVar] = {}
        self._marks: dict[str, ttk.Label] = {}
        self._plot_cfg: dict = PS.merge_plot_cfg(P.CFG.get("plot_cfg"))
        self._grp_rows: list[dict] = []
        self._pair_vars: dict[tuple[str, str], tk.IntVar] = {}

        self.vars = {k: tk.StringVar(value=str(v)) for k, v in {
            "input_dir": P.CFG["input_dir"],
            "imagej_dir": P.CFG["imagej_dir"],
            "fiji_exe": P.CFG["fiji_exe"],
            "output_dir": P.CFG["output_dir"] or str(P.OUTPUT_DIR),
            "framerate": P.CFG["framerate"],
            "field": P.CFG["field"],
            "compression": P.CFG["compression"],
            "mm_speed_window": P.CFG["mm_speed_window"],
            "wells": "all",
            "plate_rows": P.CFG["plate_rows"],
            "plate_cols": P.CFG["plate_cols"],
            "qc_min_beats": P.CFG["qc_min_beats"],
            "qc_rr_cv_max": P.CFG["qc_rr_cv_max"],
            "qc_outlier": P.CFG["qc_outlier"],
            "qc_outlier_k": P.CFG["qc_outlier_k"],
            "qc_exclude": P.CFG["qc_exclude"],
            "qc_min_amplitude": P.CFG["qc_min_amplitude"],
            "qc_metric_cv_max": P.CFG["qc_metric_cv_max"],
        }.items()}
        self.vars["fiji_mem"] = tk.StringVar(value=_mem_display(P.CFG["fiji_mem"]))
        self.chk = {k: tk.IntVar(value=P.CFG[k]) for k in
                    ("mm_snr", "mm_auto_ref", "mm_transient")}
        self.overwrite = tk.IntVar(value=0)

        self._build_menu()
        self._build_header()

        self._nb = ttk.Notebook(self)
        self._nb.pack(fill="both", expand=True, padx=12, pady=(4, 6))
        self._build_setup(self._nb)
        self._build_treatments(self._nb)
        self._build_run(self._nb)
        self._build_qc(self._nb)
        self._build_plot_stats(self._nb)
        self._build_compare(self._nb)
        self._build_about(self._nb)

        self.status = tk.StringVar(value="ready")
        ttk.Label(self, textvariable=self.status, style="Status.TLabel",
                  anchor="w").pack(fill="x", side="bottom")

        self.after(80, self._drain)
        self._refresh_path_marks()

    # ---- chrome ----------------------------------------------------------
    def _init_style(self):
        st = ttk.Style(self)
        with contextlib.suppress(tk.TclError):
            st.theme_use("clam")
        base = ("Segoe UI", 10)
        self.option_add("*Font", base)
        st.configure(".", font=base)
        st.configure("TButton", padding=(10, 5))
        st.configure("Accent.TButton", foreground="white", background=ACCENT,
                     padding=(14, 6))
        st.map("Accent.TButton",
               background=[("active", "#9c3030"), ("disabled", "#c9a2a2")])
        st.configure("TNotebook.Tab", padding=(16, 7))
        st.configure("Header.TFrame", background="white")
        st.configure("Title.TLabel", font=("Segoe UI Semibold", 19),
                     foreground=INK, background="white")
        st.configure("Sub.TLabel", font=("Segoe UI", 9), foreground=MUTE,
                     background="white")
        st.configure("Status.TLabel", relief="sunken", padding=4, foreground=MUTE)
        st.configure("Group.TLabelframe", padding=10)
        st.configure("Group.TLabelframe.Label", font=("Segoe UI Semibold", 10),
                     foreground=ACCENT)

    def _set_window_icon(self):
        png = appinfo.asset("logo.png") or appinfo.asset("foo_lab.png")
        if png:
            with contextlib.suppress(Exception):
                self._icon_img = tk.PhotoImage(file=str(png))
                self.iconphoto(True, self._icon_img)
        ico = appinfo.asset("cqmotion.ico") or appinfo.asset("foo_lab.ico")
        if ico and os.name == "nt":
            with contextlib.suppress(Exception):
                self.iconbitmap(str(ico))

    def _build_menu(self):
        m = tk.Menu(self)
        h = tk.Menu(m, tearoff=0)
        h.add_command(label="How to use CQMotion", command=self._show_about_tab)
        h.add_command(label="Open output folder", command=self._open_output)
        m.add_cascade(label="Help", menu=h)
        self.config(menu=m)

    def _build_header(self):
        bar = ttk.Frame(self, style="Header.TFrame", padding=(14, 10))
        bar.pack(fill="x")
        png = appinfo.asset("logo.png") or appinfo.asset("foo_lab.png")
        if png:
            with contextlib.suppress(Exception):
                img = tk.PhotoImage(file=str(png))
                f = max(1, img.width() // 60)
                self._logo = img.subsample(f, f)
                ttk.Label(bar, image=self._logo, background="white").pack(side="left",
                                                                         padx=(0, 12))
        box = ttk.Frame(bar, style="Header.TFrame")
        box.pack(side="left")
        ttk.Label(box, text=appinfo.APP_NAME, style="Title.TLabel").pack(anchor="w")
        ttk.Label(box, text=f"v{appinfo.APP_VERSION}   ·   {appinfo.APP_AUTHOR}"
                            f"   ·   {appinfo.APP_ORG}",
                  style="Sub.TLabel").pack(anchor="w")
        ttk.Label(bar, text=appinfo.APP_TAGLINE, style="Sub.TLabel").pack(side="right")
        ttk.Separator(self, orient="horizontal").pack(fill="x")

    def _show_about_tab(self):
        self._nb.select(self._about_tab)

    # ---- tab 4: about / how to use ------------------------------------
    def _build_about(self, nb):
        f = ttk.Frame(nb, padding=14)
        nb.add(f, text="About")
        self._about_tab = f

        head = ttk.Frame(f)
        head.pack(fill="x")
        ttk.Label(head, text=f"{appinfo.APP_NAME}  v{appinfo.APP_VERSION}",
                  font=("Segoe UI Semibold", 15), foreground=INK).pack(anchor="w")
        ttk.Label(head, text=f"{appinfo.APP_TAGLINE}",
                  foreground=ACCENT).pack(anchor="w")
        ttk.Label(head, text=f"Developer  {appinfo.APP_AUTHOR}      Lab  {appinfo.APP_ORG}",
                  foreground=MUTE).pack(anchor="w", pady=(2, 8))
        ttk.Separator(f, orient="horizontal").pack(fill="x")

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True, pady=(8, 0))
        txt = tk.Text(wrap, wrap="word", font=("Consolas", 9), relief="flat",
                      bg="white", fg=INK, padx=10, pady=8, height=24)
        ys = ttk.Scrollbar(wrap, command=txt.yview)
        txt.configure(yscrollcommand=ys.set)
        txt.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")

        txt.tag_configure("rule", foreground="#bbb")
        for line in appinfo.APP_USAGE.splitlines():
            tag = "rule" if set(line.strip()) <= set("─-") and line.strip() else ""
            txt.insert("end", line + "\n", tag)
        txt.insert("end", "\n" + appinfo.APP_CREDIT + "\n")
        txt.configure(state="disabled")

    # ---- tab 1: setup --------------------------------------------------
    def _build_setup(self, nb):
        f = ttk.Frame(nb, padding=14)
        nb.add(f, text="Setup")
        f.columnconfigure(0, weight=1)

        folders = ttk.Labelframe(f, text="Folders", style="Group.TLabelframe")
        folders.grid(row=0, column=0, sticky="ew")
        folders.columnconfigure(1, weight=1)
        self._path_row(folders, 0, "TIF input folder", "input_dir", "dir")
        self._path_row(folders, 1, "ImageJ folder", "imagej_dir", "dir")
        self._path_row(folders, 2, "Fiji  (ImageJ-win64.exe)", "fiji_exe", "file")
        self._path_row(folders, 3, "Output folder", "output_dir", "dir")

        acq = ttk.Labelframe(f, text="Acquisition & plate", style="Group.TLabelframe")
        acq.grid(row=1, column=0, sticky="ew", pady=(12, 0))
        self._small(acq, 0, 0, "Frame rate (fps)", "framerate")
        self._small(acq, 0, 2, "Field token", "field")
        ttk.Label(acq, text="AVI compression").grid(row=0, column=4, sticky="e", padx=(12, 4))
        ttk.Combobox(acq, textvariable=self.vars["compression"], width=7,
                     values=["PNG", "JPEG", "None"], state="readonly").grid(
            row=0, column=5, sticky="w")
        self._small(acq, 1, 0, "Plate rows", "plate_rows", 5)
        self._small(acq, 1, 2, "Plate cols", "plate_cols", 5)

        mm = ttk.Labelframe(f, text="MuscleMotion", style="Group.TLabelframe")
        mm.grid(row=2, column=0, sticky="ew", pady=(12, 0))
        self._small(mm, 0, 0, "speedWindow", "mm_speed_window", 5)
        ttk.Checkbutton(mm, text="SNR mask", variable=self.chk["mm_snr"]).grid(
            row=0, column=2, padx=10, sticky="w")
        ttk.Checkbutton(mm, text="auto reference frame",
                        variable=self.chk["mm_auto_ref"]).grid(row=0, column=3, padx=10, sticky="w")
        ttk.Checkbutton(mm, text="transient / peak detection",
                        variable=self.chk["mm_transient"]).grid(row=0, column=4, padx=10, sticky="w")
        self._small(mm, 1, 0, "Fiji memory", "fiji_mem", 6)
        ttk.Label(mm, text="GB, or 'Auto' (~55% of RAM). Raise if Analyze runs out of memory.",
                  style="Sub.TLabel").grid(row=1, column=2, columnspan=3, sticky="w", padx=10)

        ttk.Button(f, text="Save settings  (config.json)", style="Accent.TButton",
                   command=self._save_config).grid(row=3, column=0, sticky="w", pady=14)

    def _path_row(self, parent, r, label, key, kind):
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", pady=3)
        ttk.Entry(parent, textvariable=self.vars[key]).grid(row=r, column=1, sticky="ew", padx=6)
        mark = ttk.Label(parent, text="", width=2)
        mark.grid(row=r, column=2)
        self._marks[key] = mark

        def browse():
            cur = self.vars[key].get()
            if kind == "dir":
                p = filedialog.askdirectory(initialdir=cur or ".")
            else:
                p = filedialog.askopenfilename(
                    initialdir=str(Path(cur or ".").parent),
                    filetypes=[("Fiji / executable", "*.exe"), ("all files", "*.*")])
            if p:
                self.vars[key].set(p)
        ttk.Button(parent, text="Browse", command=browse).grid(row=r, column=3, padx=2)
        self.vars[key].trace_add("write", lambda *_: self._refresh_path_marks())

    def _small(self, parent, r, c, label, key, w=8):
        ttk.Label(parent, text=label).grid(row=r, column=c, sticky="e", padx=(12, 4), pady=3)
        ttk.Entry(parent, textvariable=self.vars[key], width=w).grid(
            row=r, column=c + 1, sticky="w")

    # ---- tab 2: treatments ------------------------------------------
    def _build_treatments(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Treatments")

        bar = ttk.Frame(f)
        bar.pack(fill="x")
        ttk.Button(bar, text="Scan wells", command=self._scan_wells).pack(side="left")
        ttk.Button(bar, text="Load CSV", command=self._load_meta_csv).pack(side="left", padx=4)
        ttk.Button(bar, text="Paste  (A01: Control_1 ...)",
                   command=self._paste_meta).pack(side="left", padx=4)
        ttk.Button(bar, text="Fill rows…", command=self._fill_by_layout).pack(side="left", padx=4)
        ttk.Button(bar, text="Fill down", command=self._fill_down).pack(side="left", padx=4)
        ttk.Button(bar, text="Clear", command=self._clear_meta).pack(side="left", padx=4)
        ttk.Button(bar, text="Save  (metadata.csv)", style="Accent.TButton",
                   command=self._save_meta).pack(side="right")

        ttk.Label(f, foreground=MUTE, text=(
            "One box per well.  Format  Sample_Replicate  (e.g. Control_1, WL124_2).  "
            "Blank = skip that well.")).pack(anchor="w", pady=(8, 4))

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True)
        self.meta_canvas = tk.Canvas(wrap, highlightthickness=0, bg=self["bg"])
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.meta_canvas.yview)
        self.meta_inner = ttk.Frame(self.meta_canvas)
        self.meta_inner.bind("<Configure>", lambda e: self.meta_canvas.configure(
            scrollregion=self.meta_canvas.bbox("all")))
        self.meta_canvas.create_window((0, 0), window=self.meta_inner, anchor="nw")
        self.meta_canvas.configure(yscrollcommand=sb.set)
        self.meta_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.meta_canvas.bind_all(
            "<MouseWheel>",
            lambda e: self.meta_canvas.yview_scroll(int(-e.delta / 120), "units"))

    def _discover_wells(self) -> tuple[set[int], str]:
        """Well numbers to label, from TIF input -> else AVIs -> else analysed results."""
        tif = set(P.scan_input(P.INPUT_DIR))
        if tif:
            return tif, f"{len(tif)} wells from TIF input"

        def _nums(paths):
            out = set()
            for p in paths:
                m = re.search(r"W(\d+)", p.name)
                if m:
                    out.add(int(m.group(1)))
            return out

        avi = _nums(P.AVI_DIR.glob("W*.avi")) if P.AVI_DIR.exists() else set()
        if avi:
            return avi, f"{len(avi)} wells from {P.AVI_DIR.name}\\ (no TIF input found)"
        done = _nums(P.MM_DIR.glob("W*-Contr-Results")) if P.MM_DIR.exists() else set()
        if done:
            return done, f"{len(done)} analysed wells from {P.MM_DIR.name}\\ (no TIF / AVI found)"
        return set(), ""

    def _scan_wells(self):
        self._apply_config_from_form()
        wells, note = self._discover_wells()
        if not wells:
            messagebox.showwarning(
                "Scan wells",
                "No wells found. Looked for:\n"
                f"  - W####F####T####Z###C#.tif in\n    {P.INPUT_DIR}\n"
                f"  - W*.avi in\n    {P.AVI_DIR}\n"
                f"  - W*-Contr-Results in\n    {P.MM_DIR}")
            return
        existing = {}
        md = P.load_metadata()
        if md is not None:
            existing = dict(zip(md.well_name, md.treatment))
        for c in self.meta_inner.winfo_children():
            c.destroy()
        self.well_entries.clear()
        ncol = 3
        for i, w in enumerate(sorted(wells)):
            nm = P.well_name(w)
            var = tk.StringVar(value=existing.get(nm, ""))
            self.well_entries[nm] = var
            cell = ttk.Frame(self.meta_inner)
            cell.grid(row=i // ncol, column=i % ncol, sticky="w", padx=8, pady=3)
            ttk.Label(cell, text=f"{nm}  (W{w:04d})", width=13).pack(side="left")
            ttk.Entry(cell, textvariable=var, width=16).pack(side="left")
        self.status.set(f"scanned {note}")

    def _fill_by_layout(self):
        """Paste one sample name per line -> fill a whole row (or column) at once."""
        if not self.well_entries:
            messagebox.showinfo("Fill rows", "Scan wells first.")
            return
        dlg = tk.Toplevel(self)
        dlg.title("Fill by row / column")
        dlg.transient(self)
        dlg.geometry("440x440")
        orient = tk.StringVar(value="row")
        top = ttk.Frame(dlg, padding=(10, 10, 10, 2))
        top.pack(fill="x")
        ttk.Radiobutton(top, text="One sample per ROW   (replicate = column number)",
                        variable=orient, value="row").pack(anchor="w")
        ttk.Radiobutton(top, text="One sample per COLUMN   (replicate = row: A=1, B=2, …)",
                        variable=orient, value="col").pack(anchor="w")
        ttk.Label(dlg, foreground=MUTE, padding=(10, 4), justify="left", text=(
            "One sample name per line.\n"
            "Line 1 → row A (or column 01), line 2 → row B (or column 02), …\n"
            "A blank line skips that row / column.")).pack(anchor="w")
        txt = tk.Text(dlg, height=13)
        txt.pack(fill="both", expand=True, padx=10, pady=4)
        txt.focus_set()

        def apply():
            lines = txt.get("1.0", "end").splitlines()
            filled = 0
            for i, raw in enumerate(lines):
                s = raw.strip()
                if not s:
                    continue
                for nm, var in self.well_entries.items():
                    rl, cn = nm[0], int(nm[1:])
                    if orient.get() == "row" and rl == chr(ord("A") + i):
                        var.set(f"{s}_{cn}")
                        filled += 1
                    elif orient.get() == "col" and cn == i + 1:
                        var.set(f"{s}_{ord(rl) - ord('A') + 1}")
                        filled += 1
            self.status.set(f"filled {filled} wells")
            dlg.destroy()

        ttk.Button(dlg, text="Apply", style="Accent.TButton",
                   command=apply).pack(pady=8)

    def _fill_down(self):
        last = ""
        for nm in self.well_entries:
            v = self.well_entries[nm].get().strip()
            if v:
                last = v
            elif last:
                s, _, r = last.rpartition("_")
                if r.isdigit():
                    last = f"{s}_{int(r) + 1}"
                self.well_entries[nm].set(last)

    def _clear_meta(self):
        for v in self.well_entries.values():
            v.set("")

    def _paste_meta(self):
        dlg = tk.Toplevel(self)
        dlg.title("Paste treatments")
        dlg.geometry("400x360")
        dlg.transient(self)
        ttk.Label(dlg, text="One per line:   A01: Control_1    (or  A01,Control_1)").pack(
            anchor="w", padx=10, pady=6)
        txt = tk.Text(dlg, height=16)
        txt.pack(fill="both", expand=True, padx=10)

        def apply():
            import re
            n = 0
            for ln in txt.get("1.0", "end").splitlines():
                m = re.match(r"\s*([A-Za-z]\d{1,2})\s*[:,\t]\s*(.+?)\s*$", ln)
                if not m:
                    continue
                nm = m.group(1).upper()
                nm = nm[0] + nm[1:].zfill(2)
                if nm in self.well_entries:
                    self.well_entries[nm].set(m.group(2).strip())
                    n += 1
            self.status.set(f"pasted {n} wells")
            dlg.destroy()
        ttk.Button(dlg, text="Apply", style="Accent.TButton", command=apply).pack(pady=8)

    def _load_meta_csv(self):
        p = filedialog.askopenfilename(filetypes=[("CSV", "*.csv"), ("all", "*.*")])
        if not p:
            return
        md = P.load_metadata(Path(p))
        if md is None:
            messagebox.showwarning("Load CSV", "Need a 'well_name' (or 'well') column plus "
                                               "'treatment' or 'sample'+'replicate'.")
            return
        if not self.well_entries:
            self._scan_wells()
        for _, row in md.iterrows():
            if row.well_name in self.well_entries:
                self.well_entries[row.well_name].set(row.treatment)
        self.status.set(f"loaded {len(md)} rows from {Path(p).name}")

    def _save_meta(self):
        if not self.well_entries:
            messagebox.showinfo("Save metadata", "Scan wells first.")
            return
        rows, n = ["well_name,sample,replicate,treatment"], 0
        for nm, var in self.well_entries.items():
            t = var.get().strip()
            if not t:
                continue
            s, _, r = t.rpartition("_")
            rows.append(f"{nm},{s or t},{r},{t}")
            n += 1
        P.METADATA_PATH.write_text("\n".join(rows) + "\n")
        self.status.set(f"wrote {n} wells -> {P.METADATA_PATH.name}")
        messagebox.showinfo("Save metadata", f"{n} wells written to\n{P.METADATA_PATH}")

    # ---- tab 3: run --------------------------------------------------
    def _build_run(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Run")
        self._run_tab = f

        top = ttk.Frame(f)
        top.pack(fill="x")
        ttk.Label(top, text="wells").pack(side="left")
        ttk.Entry(top, textvariable=self.vars["wells"], width=12).pack(side="left", padx=4)
        ttk.Checkbutton(top, text="overwrite existing",
                        variable=self.overwrite).pack(side="left", padx=12)
        self.prog = ttk.Progressbar(top, mode="indeterminate", length=180)
        self.prog.pack(side="right")

        btns = ttk.Frame(f)
        btns.pack(fill="x", pady=10)
        self.stage_btns = {}
        for s in self.STAGES:
            style = "Accent.TButton" if s == "all" else "TButton"
            b = ttk.Button(btns, text=s.capitalize(), style=style,
                           command=lambda s=s: self._start(s))
            b.pack(side="left", padx=3)
            self.stage_btns[s] = b
        self.stop_btn = ttk.Button(btns, text="Stop", command=P.cancel, state="disabled")
        self.stop_btn.pack(side="left", padx=14)
        ttk.Button(btns, text="Clear log",
                   command=lambda: self.log.delete("1.0", "end")).pack(side="right")
        ttk.Button(btns, text="Open output", command=self._open_output).pack(side="right", padx=6)

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True)
        self.log = tk.Text(wrap, wrap="none", height=24, bg=LOGBG, fg=LOGFG,
                           insertbackground=LOGFG, font=("Consolas", 9),
                           relief="flat", padx=8, pady=6)
        ys = ttk.Scrollbar(wrap, command=self.log.yview)
        self.log.configure(yscrollcommand=ys.set)
        self.log.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")

        self._active_log = self.log
        self._busy_btns = list(self.stage_btns.values())

    # ---- tab: compare plates --------------------------------------
    def _build_compare(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="Compare plates")
        ttk.Label(f, foreground=MUTE, text=(
            "Pool  summary.csv  from separate plate runs (each = one condition) "
            "and plot the condition × sample comparison.")).pack(anchor="w")

        box = ttk.Labelframe(f, text="Plate runs", style="Group.TLabelframe")
        box.pack(fill="x", pady=8)
        hdr = ttk.Frame(box)
        hdr.pack(fill="x")
        ttk.Label(hdr, text="Condition label", width=18).pack(side="left")
        ttk.Label(hdr, text="   Plate output folder").pack(side="left")
        self.cmp_inner = ttk.Frame(box)
        self.cmp_inner.pack(fill="x", pady=2)
        self.cmp_rows: list[tuple[tk.StringVar, tk.StringVar]] = []
        ttk.Button(box, text="+ add run",
                   command=lambda: self._cmp_add_row()).pack(anchor="w", pady=(4, 2))

        orow = ttk.Frame(f)
        orow.pack(fill="x", pady=(8, 4))
        ttk.Label(orow, text="Combined output folder", width=18).pack(side="left")
        self.cmp_out = tk.StringVar(value=str(P.APP_DIR / "combined"))
        ttk.Entry(orow, textvariable=self.cmp_out).pack(side="left", fill="x",
                                                        expand=True, padx=6)
        ttk.Button(orow, text="Browse",
                   command=lambda: self._pick_dir(self.cmp_out)).pack(side="left")

        run = ttk.Frame(f)
        run.pack(fill="x", pady=6)
        self.cmp_btn = ttk.Button(run, text="Combine & plot", style="Accent.TButton",
                                  command=self._combine)
        self.cmp_btn.pack(side="left")
        ttk.Button(run, text="Open combined folder",
                   command=lambda: self._open_dir(self.cmp_out.get())).pack(side="left", padx=6)
        ttk.Button(run, text="Clear log",
                   command=lambda: self.clog.delete("1.0", "end")).pack(side="right")

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True, pady=(4, 0))
        self.clog = tk.Text(wrap, wrap="none", height=16, bg=LOGBG, fg=LOGFG,
                            insertbackground=LOGFG, font=("Consolas", 9),
                            relief="flat", padx=8, pady=6)
        ys = ttk.Scrollbar(wrap, command=self.clog.yview)
        self.clog.configure(yscrollcommand=ys.set)
        self.clog.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")

        self._busy_btns.append(self.cmp_btn)
        self._cmp_add_row(label="Normoxia", folder=str(P.OUTPUT_DIR))
        self._cmp_add_row(label="Hypoxia")

    def _cmp_add_row(self, label: str = "", folder: str = ""):
        lv, fv = tk.StringVar(value=label), tk.StringVar(value=folder)
        self.cmp_rows.append((lv, fv))
        row = ttk.Frame(self.cmp_inner)
        row.pack(fill="x", pady=2)
        ttk.Entry(row, textvariable=lv, width=18).pack(side="left")
        ttk.Entry(row, textvariable=fv).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="Browse",
                   command=lambda: self._pick_dir(fv)).pack(side="left")

        def remove():
            self.cmp_rows.remove((lv, fv))
            row.destroy()
        ttk.Button(row, text="✕", width=3, command=remove).pack(side="left", padx=(4, 0))

    def _combine(self):
        specs = [(fv.get().strip(), lv.get().strip())
                 for lv, fv in self.cmp_rows if fv.get().strip()]
        if len(specs) < 2:
            messagebox.showinfo("Compare plates",
                                "Add at least two plate runs (folder + label).")
            return
        self._apply_config_from_form()
        ns = SimpleNamespace(inputs=specs, out=self.cmp_out.get().strip() or None,
                             framerate=_int(self.vars["framerate"].get(), 40))
        self._run_worker(P.cmd_combine, ns, "combine", self.clog)

    def _pick_dir(self, var: tk.StringVar):
        p = filedialog.askdirectory(initialdir=var.get() or ".")
        if p:
            var.set(p)

    def _open_dir(self, path: str):
        p = Path(path or ".")
        p.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(p)                                   # noqa: S606
        except Exception:
            messagebox.showinfo("Folder", str(p))

    # ---- tab: QC ------------------------------------------------------
    def _build_qc(self, nb):
        f = ttk.Frame(nb, padding=12)
        nb.add(f, text="QC")
        ttk.Label(f, foreground=MUTE, text=(
            "Flag non-beating / arrhythmic / outlier wells.  Review below, then "
            "Save - plot and Compare plates then drop the un-ticked wells.")
        ).pack(anchor="w")

        r = ttk.Labelframe(f, text="Rules", style="Group.TLabelframe")
        r.pack(fill="x", pady=8)
        ttk.Label(r, text="min beats").grid(row=0, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(r, textvariable=self.vars["qc_min_beats"], width=6).grid(row=0, column=1, sticky="w")
        ttk.Label(r, text="max RR-interval CV").grid(row=0, column=2, sticky="e", padx=(14, 4))
        ttk.Entry(r, textvariable=self.vars["qc_rr_cv_max"], width=6).grid(row=0, column=3, sticky="w")
        ttk.Label(r, text="min amplitude (a.u.)").grid(row=1, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(r, textvariable=self.vars["qc_min_amplitude"], width=6).grid(row=1, column=1, sticky="w")
        ttk.Label(r, text="max within-well CV").grid(row=1, column=2, sticky="e", padx=(14, 4))
        ttk.Entry(r, textvariable=self.vars["qc_metric_cv_max"], width=6).grid(row=1, column=3, sticky="w")
        ttk.Label(r, text="outlier test").grid(row=2, column=0, sticky="e", padx=4, pady=3)
        ttk.Combobox(r, textvariable=self.vars["qc_outlier"], width=6, state="readonly",
                     values=["none", "iqr", "mad", "sd"]).grid(row=2, column=1, sticky="w")
        ttk.Label(r, text="k").grid(row=2, column=2, sticky="e", padx=(14, 4))
        ttk.Entry(r, textvariable=self.vars["qc_outlier_k"], width=6).grid(row=2, column=3, sticky="w")
        ttk.Label(r, text="always exclude").grid(row=3, column=0, sticky="e", padx=4, pady=3)
        ttk.Entry(r, textvariable=self.vars["qc_exclude"]).grid(
            row=3, column=1, columnspan=3, sticky="ew", padx=2)
        ttk.Label(r, foreground=MUTE, text=(
            "0 = rule off.  amplitude: drops near-noise wells.  within-well CV = "
            "sd/mean of time-to-peak or relaxation across a well's beats (try 0.3).")
        ).grid(row=4, column=0, columnspan=4, sticky="w", pady=(4, 0))
        r.columnconfigure(3, weight=1)

        bar = ttk.Frame(f)
        bar.pack(fill="x", pady=6)
        ttk.Button(bar, text="Run QC", style="Accent.TButton",
                   command=self._run_qc).pack(side="left")
        ttk.Button(bar, text="Save  (qc.csv)", command=self._save_qc).pack(side="left", padx=4)
        ttk.Button(bar, text="Clear qc.csv", command=self._clear_qc).pack(side="left", padx=4)
        self.qc_note = ttk.Label(bar, foreground=MUTE, text="")
        self.qc_note.pack(side="right")

        wrap = ttk.Frame(f)
        wrap.pack(fill="both", expand=True)
        self.qc_canvas = tk.Canvas(wrap, highlightthickness=0, bg=self["bg"])
        sb = ttk.Scrollbar(wrap, orient="vertical", command=self.qc_canvas.yview)
        self.qc_inner = ttk.Frame(self.qc_canvas)
        self.qc_inner.bind("<Configure>", lambda e: self.qc_canvas.configure(
            scrollregion=self.qc_canvas.bbox("all")))
        self.qc_canvas.create_window((0, 0), window=self.qc_inner, anchor="nw")
        self.qc_canvas.configure(yscrollcommand=sb.set)
        self.qc_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.qc_check: dict[str, tk.IntVar] = {}
        self.qc_df = None

    def _run_qc(self):
        self._apply_config_from_form()
        import pandas as pd
        sp = P.AGG_DIR / "summary.csv"
        if not sp.exists():
            messagebox.showinfo("QC", f"No summary.csv yet.\nRun Aggregate first.\n({sp})")
            return
        summ = pd.read_csv(sp)
        beats = (pd.read_csv(P.AGG_DIR / "beats.csv")
                 if (P.AGG_DIR / "beats.csv").exists() else None)
        try:
            qc = P.compute_qc(
                summ, beats,
                min_beats=_int(self.vars["qc_min_beats"].get(), 3),
                rr_cv_max=_float(self.vars["qc_rr_cv_max"].get(), 0.5),
                outlier=self.vars["qc_outlier"].get(),
                k=_float(self.vars["qc_outlier_k"].get(), 3.5),
                exclude=self.vars["qc_exclude"].get(),
                min_amplitude=_float(self.vars["qc_min_amplitude"].get(), 0.0),
                metric_cv_max=_float(self.vars["qc_metric_cv_max"].get(), 0.0))
        except Exception as e:                                  # noqa: BLE001
            messagebox.showerror("QC failed", str(e))
            return
        self.qc_df = qc
        for c in self.qc_inner.winfo_children():
            c.destroy()
        self.qc_check.clear()
        for _, row in qc.iterrows():
            v = tk.IntVar(value=1 if row.include else 0)
            self.qc_check[row.well_name] = v
            line = ttk.Frame(self.qc_inner)
            line.pack(fill="x", anchor="w", pady=1)
            ttk.Checkbutton(
                line, variable=v, width=26,
                text=f"{row.well_name}  {row['sample'] or '-'}  (beats {row.n_beats})"
            ).pack(side="left")
            ttk.Label(line, text=row.reason or "pass",
                      foreground=ERRRED if row.reason else OKGREEN).pack(side="left")
        npass = int(qc["include"].sum())
        self.qc_note.configure(text=f"{npass}/{len(qc)} pass")
        self.status.set(f"QC: {npass}/{len(qc)} wells pass  (not saved yet)")

    def _save_qc(self):
        if self.qc_df is None:
            messagebox.showinfo("QC", "Run QC first.")
            return
        df = self.qc_df.copy()
        df["include"] = [bool(self.qc_check[wn].get()) for wn in df["well_name"]]
        df.to_csv(P.QC_PATH, index=False)          # pandas quotes the reason field
        P._annotate_summary_qc()                   # add qc_pass / qc_reason to summary.csv
        n_drop = int((~df["include"]).sum())
        self.status.set(f"wrote {P.QC_PATH.name} + summary.csv qc_pass  ({n_drop} to drop)")
        messagebox.showinfo("QC", f"{P.QC_PATH}\n\nplot and Compare plates will now drop "
                                  f"{n_drop} well(s).")

    def _clear_qc(self):
        try:
            P.QC_PATH.unlink()
            self.status.set("qc.csv removed - all wells will be used")
        except FileNotFoundError:
            self.status.set("no qc.csv")
        for c in self.qc_inner.winfo_children():
            c.destroy()
        self.qc_check.clear()
        self.qc_df = None
        self.qc_note.configure(text="")

    # ---- tab: Plot & Stats (v1.0.5) ----------------------------------
    def _build_plot_stats(self, nb):
        outer = ttk.Frame(nb, padding=10)
        nb.add(outer, text="Plot & Stats")
        self._plot_stats_tab = outer

        # Top toolbar
        tbar = ttk.Frame(outer)
        tbar.pack(fill="x", pady=(0, 6))
        ttk.Button(tbar, text="Load groups from data",
                   command=self._ps_load_groups_from_data).pack(side="left")
        ttk.Button(tbar, text="Load preset…",
                   command=self._ps_load_preset).pack(side="left", padx=4)
        ttk.Button(tbar, text="Save preset…",
                   command=self._ps_save_preset).pack(side="left", padx=4)
        ttk.Button(tbar, text="Reset defaults",
                   command=self._ps_reset_defaults).pack(side="left", padx=4)
        self.ps_plot_btn = ttk.Button(tbar, text="Save & Generate Plots",
                                      style="Accent.TButton",
                                      command=self._ps_generate_plots)
        self.ps_plot_btn.pack(side="right")
        ttk.Button(tbar, text="Save settings",
                   command=self._save_config).pack(side="right", padx=6)
        self._busy_btns.append(self.ps_plot_btn)

        # Scrollable body so everything fits cleanly on any screen height
        swrap = ttk.Frame(outer)
        swrap.pack(fill="both", expand=True)
        self.ps_canvas = tk.Canvas(swrap, highlightthickness=0, bg=self["bg"])
        sb = ttk.Scrollbar(swrap, orient="vertical", command=self.ps_canvas.yview)
        body = ttk.Frame(self.ps_canvas)
        body.bind("<Configure>", lambda e: self.ps_canvas.configure(
            scrollregion=self.ps_canvas.bbox("all")))
        win_id = self.ps_canvas.create_window((0, 0), window=body, anchor="nw")
        self.ps_canvas.bind(
            "<Configure>",
            lambda e: self.ps_canvas.itemconfigure(win_id, width=e.width),
        )
        self.ps_canvas.configure(yscrollcommand=sb.set)
        self.ps_canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")

        def _on_wheel(e):
            self.ps_canvas.yview_scroll(int(-e.delta / 120), "units")
        self.ps_canvas.bind("<Enter>", lambda e: self.ps_canvas.bind_all("<MouseWheel>", _on_wheel))
        self.ps_canvas.bind("<Leave>", lambda e: self.ps_canvas.unbind_all("<MouseWheel>"))

        # --- Section 1: Group Order, 2-Line Labels & Colors ---
        gbox = ttk.Labelframe(
            body,
            text="1 · Group Order, 2-Line Labels & Colors  (reusable across any project)",
            style="Group.TLabelframe",
        )
        gbox.pack(fill="x", pady=(0, 8))
        ttk.Label(gbox, foreground=MUTE, text=(
            "Use ↑ / ↓ to control left-to-right graph order.  Tick Italic for gene names / genotypes "
            "(e.g. GLIS3 (+/+)).  Click any color box to pick a custom color."
        )).pack(anchor="w", pady=(0, 6))

        ghdr = ttk.Frame(gbox)
        ghdr.pack(fill="x")
        ttk.Label(ghdr, text="Order", width=8).pack(side="left")
        ttk.Label(ghdr, text="Raw Sample", width=14).pack(side="left", padx=(4, 4))
        ttk.Label(ghdr, text="Label Line 1", width=20).pack(side="left", padx=(4, 2))
        ttk.Label(ghdr, text="Ital.", width=5).pack(side="left")
        ttk.Label(ghdr, text="Label Line 2", width=20).pack(side="left", padx=(6, 2))
        ttk.Label(ghdr, text="Ital.", width=5).pack(side="left")
        ttk.Label(ghdr, text="Color", width=16).pack(side="left", padx=(8, 0))

        self.ps_grp_frame = ttk.Frame(gbox)
        self.ps_grp_frame.pack(fill="x", pady=(2, 4))

        # --- Section 2: Typography, Layout & Waveform Window ---
        fbox = ttk.Labelframe(body, text="2 · Font, Export & Averaged Waveform Settings",
                              style="Group.TLabelframe")
        fbox.pack(fill="x", pady=(0, 8))

        avail_fonts = PS.register_system_fonts()
        top_fonts = [f for f in ("Helvetica", "Arial", "Calibri", "Times New Roman", "DejaVu Sans")
                     if f in avail_fonts]
        font_choices = top_fonts + [f for f in avail_fonts if f not in top_fonts]

        pc = self._plot_cfg
        self.ps_vars: dict[str, tk.StringVar] = {
            "font_family": tk.StringVar(value=str(pc.get("font_family", "Helvetica"))),
            "title_fontsize": tk.StringVar(value=str(pc.get("title_fontsize", 11.0))),
            "axis_fontsize": tk.StringVar(value=str(pc.get("axis_fontsize", 10.0))),
            "tick_fontsize": tk.StringVar(value=str(pc.get("tick_fontsize", 9.0))),
            "stat_fontsize": tk.StringVar(value=str(pc.get("stat_fontsize", 8.5))),
            "dpi": tk.StringVar(value=str(pc.get("dpi", 300))),
            "bar_fig_width": tk.StringVar(value=str(pc.get("bar_fig_width", 3.8))),
            "bar_fig_height": tk.StringVar(value=str(pc.get("bar_fig_height", 5.2))),
            "trace_pre_s": tk.StringVar(value=str(pc.get("trace_pre_s", 0.90))),
            "trace_post_s": tk.StringVar(value=str(pc.get("trace_post_s", 1.50))),
            "stat_test_label": tk.StringVar(
                value=SU.STAT_TESTS.get(pc.get("stat_test", "anova_tukey"),
                                        SU.STAT_TESTS["anova_tukey"])
            ),
            "stat_p_format_label": tk.StringVar(
                value=SU.P_FORMATS.get(pc.get("stat_p_format", "p_3sf"),
                                       SU.P_FORMATS["p_3sf"])
            ),
            "stat_p_threshold": tk.StringVar(value=str(pc.get("stat_p_threshold", 0.15))),
            "stat_ns_mode_label": tk.StringVar(
                value=SU.NS_MODES.get(pc.get("stat_ns_mode", "hide"),
                                      SU.NS_MODES["hide"])
            ),
        }
        self.ps_chk: dict[str, tk.IntVar] = {
            "show_individual_plots": tk.IntVar(value=1 if pc.get("show_individual_plots", True) else 0),
            "individual_show_title": tk.IntVar(value=1 if pc.get("individual_show_title", True) else 0),
            "trace_baseline_align": tk.IntVar(value=1 if pc.get("trace_baseline_align", False) else 0),
        }

        r0 = ttk.Frame(fbox)
        r0.pack(fill="x", pady=2)
        ttk.Label(r0, text="Font family").pack(side="left")
        ttk.Combobox(r0, textvariable=self.ps_vars["font_family"], values=font_choices,
                     width=22).pack(side="left", padx=(6, 14))
        for lbl, key in (("Title pt", "title_fontsize"), ("Axis pt", "axis_fontsize"),
                         ("Tick pt", "tick_fontsize"), ("p-val pt", "stat_fontsize"),
                         ("DPI", "dpi")):
            ttk.Label(r0, text=lbl).pack(side="left", padx=(6, 3))
            ttk.Entry(r0, textvariable=self.ps_vars[key], width=5).pack(side="left")

        r1 = ttk.Frame(fbox)
        r1.pack(fill="x", pady=(6, 2))
        ttk.Checkbutton(
            r1, text="Export individual metric figures (plots/individual/)",
            variable=self.ps_chk["show_individual_plots"],
        ).pack(side="left", padx=(0, 14))
        ttk.Checkbutton(
            r1, text="Show title on individual figures",
            variable=self.ps_chk["individual_show_title"],
        ).pack(side="left", padx=(0, 14))
        ttk.Label(r1, text="Bar chart W×H (in)").pack(side="left", padx=(6, 3))
        ttk.Entry(r1, textvariable=self.ps_vars["bar_fig_width"], width=5).pack(side="left")
        ttk.Label(r1, text="×").pack(side="left", padx=2)
        ttk.Entry(r1, textvariable=self.ps_vars["bar_fig_height"], width=5).pack(side="left")

        r2 = ttk.Frame(fbox)
        r2.pack(fill="x", pady=(4, 2))
        ttk.Label(r2, text="Averaged waveform window:  pre-peak (s)").pack(side="left")
        ttk.Entry(r2, textvariable=self.ps_vars["trace_pre_s"], width=6).pack(side="left", padx=(4, 10))
        ttk.Label(r2, text="post-peak (s)").pack(side="left")
        ttk.Entry(r2, textvariable=self.ps_vars["trace_post_s"], width=6).pack(side="left", padx=(4, 14))
        ttk.Checkbutton(
            r2, text="Baseline-align waveforms to 0 a.u.",
            variable=self.ps_chk["trace_baseline_align"],
        ).pack(side="left")

        # --- Section 3: Statistics & Pairwise Comparisons ---
        sbox = ttk.Labelframe(body, text="3 · Statistics & Pairwise Comparisons",
                              style="Group.TLabelframe")
        sbox.pack(fill="x", pady=(0, 8))

        sr0 = ttk.Frame(sbox)
        sr0.pack(fill="x", pady=2)
        ttk.Label(sr0, text="Statistical test").pack(side="left")
        ttk.Combobox(
            sr0, textvariable=self.ps_vars["stat_test_label"],
            values=list(SU.STAT_TESTS.values()), state="readonly", width=28,
        ).pack(side="left", padx=(6, 14))
        ttk.Label(sr0, text="p-value display").pack(side="left")
        ttk.Combobox(
            sr0, textvariable=self.ps_vars["stat_p_format_label"],
            values=list(SU.P_FORMATS.values()), state="readonly", width=30,
        ).pack(side="left", padx=(6, 0))

        sr1 = ttk.Frame(sbox)
        sr1.pack(fill="x", pady=(6, 2))
        ttk.Label(sr1, text="Show p-values ≤").pack(side="left")
        ttk.Entry(sr1, textvariable=self.ps_vars["stat_p_threshold"], width=6).pack(side="left", padx=(6, 14))
        ttk.Label(sr1, text="Above threshold (ns)").pack(side="left")
        ttk.Combobox(
            sr1, textvariable=self.ps_vars["stat_ns_mode_label"],
            values=list(SU.NS_MODES.values()), state="readonly", width=38,
        ).pack(side="left", padx=(6, 0))

        sr2 = ttk.Frame(sbox)
        sr2.pack(fill="x", pady=(8, 4))
        ttk.Label(sr2, text="Global comparisons to include:", font=("Segoe UI Semibold", 9)).pack(side="left")
        ttk.Button(sr2, text="Smart 2×2", command=self._ps_pairs_smart).pack(side="left", padx=(10, 3))
        ttk.Button(sr2, text="All pairs", command=self._ps_pairs_all).pack(side="left", padx=3)
        ttk.Button(sr2, text="Clear", command=self._ps_pairs_clear).pack(side="left", padx=3)
        ttk.Button(
            sr2, text="Edit per-metric p-values / ns…",
            command=self._ps_open_stats_editor,
        ).pack(side="right")

        self.ps_pairs_frame = ttk.Frame(sbox)
        self.ps_pairs_frame.pack(fill="x", pady=(2, 4))
        self.ps_override_note = ttk.Label(sbox, foreground=MUTE, text="")
        self.ps_override_note.pack(anchor="w")

        # Initial population from saved config (or data if config has no groups yet)
        self._ps_populate_from_cfg(self._plot_cfg)

    def _ps_populate_from_cfg(self, pc: dict):
        pc = PS.merge_plot_cfg(pc)
        self._plot_cfg = pc
        self.ps_vars["font_family"].set(str(pc.get("font_family", "Helvetica")))
        self.ps_vars["title_fontsize"].set(str(pc.get("title_fontsize", 11.0)))
        self.ps_vars["axis_fontsize"].set(str(pc.get("axis_fontsize", 10.0)))
        self.ps_vars["tick_fontsize"].set(str(pc.get("tick_fontsize", 9.0)))
        self.ps_vars["stat_fontsize"].set(str(pc.get("stat_fontsize", 8.5)))
        self.ps_vars["dpi"].set(str(pc.get("dpi", 300)))
        self.ps_vars["bar_fig_width"].set(str(pc.get("bar_fig_width", 3.8)))
        self.ps_vars["bar_fig_height"].set(str(pc.get("bar_fig_height", 5.2)))
        self.ps_vars["trace_pre_s"].set(str(pc.get("trace_pre_s", 0.90)))
        self.ps_vars["trace_post_s"].set(str(pc.get("trace_post_s", 1.40)))
        self.ps_vars["stat_test_label"].set(
            SU.STAT_TESTS.get(pc.get("stat_test", "anova_tukey"), SU.STAT_TESTS["anova_tukey"])
        )
        self.ps_vars["stat_p_format_label"].set(
            SU.P_FORMATS.get(pc.get("stat_p_format", "p_3sf"), SU.P_FORMATS["p_3sf"])
        )
        self.ps_vars["stat_p_threshold"].set(str(pc.get("stat_p_threshold", 0.15)))
        self.ps_vars["stat_ns_mode_label"].set(
            SU.NS_MODES.get(pc.get("stat_ns_mode", "hide"), SU.NS_MODES["hide"])
        )
        self.ps_chk["show_individual_plots"].set(1 if pc.get("show_individual_plots", True) else 0)
        self.ps_chk["individual_show_title"].set(1 if pc.get("individual_show_title", True) else 0)
        self.ps_chk["trace_baseline_align"].set(1 if pc.get("trace_baseline_align", False) else 0)

        self._ps_render_group_rows(pc.get("groups", []))
        self._ps_rebuild_pairs_ui(pc.get("stat_pairs", []))
        self._ps_refresh_override_note()

    def _ps_render_group_rows(self, groups: list[dict]):
        for c in self.ps_grp_frame.winfo_children():
            c.destroy()
        self._grp_rows.clear()
        if not groups:
            ttk.Label(
                self.ps_grp_frame, foreground=MUTE,
                text="(No groups loaded yet — click 'Load groups from data' or 'Load preset…')",
            ).pack(anchor="w", pady=6)
            return

        for idx, g in enumerate(groups):
            raw = str(g.get("raw", "")).strip()
            v_l1 = tk.StringVar(value=str(g.get("line1", raw)))
            v_it1 = tk.IntVar(value=1 if g.get("line1_italic", False) else 0)
            v_l2 = tk.StringVar(value=str(g.get("line2", "")))
            v_it2 = tk.IntVar(value=1 if g.get("line2_italic", False) else 0)
            v_col = tk.StringVar(value=str(g.get("color", PS.DEFAULT_PALETTE[idx % len(PS.DEFAULT_PALETTE)])))

            row_f = ttk.Frame(self.ps_grp_frame)
            row_f.pack(fill="x", pady=2)

            b_up = ttk.Button(row_f, text="↑", width=3,
                              command=lambda i=idx: self._ps_move_group(i, -1))
            b_dn = ttk.Button(row_f, text="↓", width=3,
                              command=lambda i=idx: self._ps_move_group(i, 1))
            if idx == 0:
                b_up.configure(state="disabled")
            if idx == len(groups) - 1:
                b_dn.configure(state="disabled")
            b_up.pack(side="left")
            b_dn.pack(side="left", padx=(2, 6))

            ttk.Label(row_f, text=raw, width=14, anchor="w").pack(side="left", padx=(0, 4))
            ttk.Entry(row_f, textvariable=v_l1, width=20).pack(side="left", padx=(4, 2))
            ttk.Checkbutton(row_f, variable=v_it1).pack(side="left", padx=(4, 6))
            ttk.Entry(row_f, textvariable=v_l2, width=20).pack(side="left", padx=(4, 2))
            ttk.Checkbutton(row_f, variable=v_it2).pack(side="left", padx=(4, 8))

            swatch = tk.Button(
                row_f, text="  ", width=3, relief="solid", bd=1,
                bg=_safe_hex(v_col.get()),
            )
            swatch.pack(side="left", padx=(2, 4))
            hex_ent = ttk.Entry(row_f, textvariable=v_col, width=9)
            hex_ent.pack(side="left")

            def _pick(var=v_col, sw=swatch):
                _, hx = colorchooser.askcolor(color=_safe_hex(var.get()), title="Choose group color")
                if hx:
                    var.set(hx.lower())
                    sw.configure(bg=hx.lower())

            def _sync_sw(*_, var=v_col, sw=swatch):
                hx = var.get().strip()
                if re.match(r"^#[0-9a-fA-F]{6}$", hx):
                    sw.configure(bg=hx)

            swatch.configure(command=_pick)
            v_col.trace_add("write", _sync_sw)

            self._grp_rows.append({
                "raw": raw, "line1": v_l1, "line1_italic": v_it1,
                "line2": v_l2, "line2_italic": v_it2, "color": v_col,
            })

    def _ps_collect_groups(self) -> list[dict]:
        return [
            {
                "raw": r["raw"],
                "line1": r["line1"].get().strip() or r["raw"],
                "line1_italic": bool(r["line1_italic"].get()),
                "line2": r["line2"].get().strip(),
                "line2_italic": bool(r["line2_italic"].get()),
                "color": _safe_hex(r["color"].get()),
            }
            for r in self._grp_rows
        ]

    def _ps_move_group(self, idx: int, delta: int):
        grps = self._ps_collect_groups()
        j = idx + delta
        if 0 <= j < len(grps):
            grps[idx], grps[j] = grps[j], grps[idx]
            cur_pairs = self._ps_collect_pairs()
            self._ps_render_group_rows(grps)
            self._ps_rebuild_pairs_ui(cur_pairs)

    def _ps_collect_pairs(self) -> list[list[str]]:
        return [[a, b] for (a, b), var in self._pair_vars.items() if var.get()]

    def _ps_rebuild_pairs_ui(self, selected_pairs: list | None = None):
        import itertools

        for c in self.ps_pairs_frame.winfo_children():
            c.destroy()
        self._pair_vars.clear()

        grps = self._ps_collect_groups()
        raws = [g["raw"] for g in grps]
        if len(raws) < 2:
            ttk.Label(self.ps_pairs_frame, foreground=MUTE,
                      text="(Load at least 2 groups to configure pairwise comparisons)").pack(anchor="w")
            return

        lbl_map = {g["raw"]: PS.plain_group_label(g) for g in grps}
        sel_set = set()
        if selected_pairs:
            for p in selected_pairs:
                if isinstance(p, (list, tuple)) and len(p) == 2:
                    sel_set.add((str(p[0]), str(p[1])))
                    sel_set.add((str(p[1]), str(p[0])))
        else:
            for a, b in SU.suggest_meaningful_pairs(raws):
                sel_set.add((a, b))
                sel_set.add((b, a))

        all_pairs = list(itertools.combinations(raws, 2))
        ncol = 2
        for i, (a, b) in enumerate(all_pairs):
            v = tk.IntVar(value=1 if (a, b) in sel_set else 0)
            self._pair_vars[(a, b)] = v
            txt = f"{lbl_map.get(a, a)}   vs   {lbl_map.get(b, b)}"
            ttk.Checkbutton(self.ps_pairs_frame, text=txt, variable=v).grid(
                row=i // ncol, column=i % ncol, sticky="w", padx=(4, 16), pady=2,
            )

    def _ps_pairs_smart(self):
        raws = [r["raw"] for r in self._grp_rows]
        smart = set(SU.suggest_meaningful_pairs(raws))
        for (a, b), v in self._pair_vars.items():
            v.set(1 if ((a, b) in smart or (b, a) in smart) else 0)

    def _ps_pairs_all(self):
        for v in self._pair_vars.values():
            v.set(1)

    def _ps_pairs_clear(self):
        for v in self._pair_vars.values():
            v.set(0)

    def _ps_refresh_override_note(self):
        ovs = self._plot_cfg.get("stat_overrides") or {}
        n_ov = sum(
            1 for m in ovs.values() if isinstance(m, dict)
            for mode in m.values() if mode != "auto"
        )
        if n_ov:
            self.ps_override_note.configure(
                text=f"Active per-metric p-value/ns overrides: {n_ov}  (edit via 'Edit per-metric p-values / ns…')"
            )
        else:
            self.ps_override_note.configure(
                text="Per-metric overrides: none (using global comparison & threshold rules above)."
            )

    def _ps_collect_plot_cfg(self) -> dict:
        inv_tests = {v: k for k, v in SU.STAT_TESTS.items()}
        inv_fmts = {v: k for k, v in SU.P_FORMATS.items()}
        inv_ns = {v: k for k, v in SU.NS_MODES.items()}

        pc = PS.merge_plot_cfg(self._plot_cfg)
        pc.update({
            "font_family": self.ps_vars["font_family"].get().strip() or "Helvetica",
            "title_fontsize": _float(self.ps_vars["title_fontsize"].get(), 11.0),
            "axis_fontsize": _float(self.ps_vars["axis_fontsize"].get(), 10.0),
            "tick_fontsize": _float(self.ps_vars["tick_fontsize"].get(), 9.0),
            "stat_fontsize": _float(self.ps_vars["stat_fontsize"].get(), 8.5),
            "dpi": max(72, _int(self.ps_vars["dpi"].get(), 300)),
            "bar_fig_width": max(2.2, _float(self.ps_vars["bar_fig_width"].get(), 3.8)),
            "bar_fig_height": max(2.5, _float(self.ps_vars["bar_fig_height"].get(), 5.2)),
            "show_individual_plots": bool(self.ps_chk["show_individual_plots"].get()),
            "individual_show_title": bool(self.ps_chk["individual_show_title"].get()),
            "trace_pre_s": max(0.05, _float(self.ps_vars["trace_pre_s"].get(), 0.60)),
            "trace_post_s": max(0.05, _float(self.ps_vars["trace_post_s"].get(), 1.40)),
            "trace_baseline_align": bool(self.ps_chk["trace_baseline_align"].get()),
            "groups": self._ps_collect_groups(),
            "stat_test": inv_tests.get(self.ps_vars["stat_test_label"].get(), "anova_tukey"),
            "stat_p_format": inv_fmts.get(self.ps_vars["stat_p_format_label"].get(), "p_3sf"),
            "stat_p_threshold": max(0.0, min(1.0, _float(self.ps_vars["stat_p_threshold"].get(), 0.15))),
            "stat_ns_mode": inv_ns.get(self.ps_vars["stat_ns_mode_label"].get(), "hide"),
            "stat_pairs": self._ps_collect_pairs(),
            "stat_overrides": self._plot_cfg.get("stat_overrides", {}),
        })
        self._plot_cfg = pc
        return pc

    def _ps_discover_samples(self) -> list[str]:
        import pandas as pd
        self._apply_config_from_form()
        sp = P.AGG_DIR / "summary.csv"
        if sp.exists():
            df = pd.read_csv(sp)
            if "sample" in df.columns:
                vals = df["sample"].fillna("").astype(str).str.strip()
                vals = [v for v in vals if v and v.lower() != "nan"]
                if vals:
                    return list(dict.fromkeys(vals))
        md = P.load_metadata()
        if md is not None and "sample" in md.columns:
            vals = [v for v in md["sample"].astype(str).str.strip() if v]
            if vals:
                return list(dict.fromkeys(vals))
        return []

    def _ps_load_groups_from_data(self):
        samples = self._ps_discover_samples()
        if not samples:
            messagebox.showinfo(
                "Load groups",
                f"No sample groups found in\n{P.AGG_DIR / 'summary.csv'}\nor {P.METADATA_PATH}.\n\n"
                "Label wells in Treatments and run Aggregate first.",
            )
            return
        cur_pc = self._ps_collect_plot_cfg()
        order, styles = PS.resolve_groups_for_data(samples, cur_pc)
        merged_groups = [styles[s] for s in order]
        self._ps_render_group_rows(merged_groups)
        self._ps_rebuild_pairs_ui(cur_pc.get("stat_pairs"))
        self.status.set(f"loaded {len(merged_groups)} sample group(s) from data")

    def _ps_load_preset(self):
        pdir = P.APP_DIR / "presets"
        pdir.mkdir(exist_ok=True)
        p = filedialog.askopenfilename(
            initialdir=str(pdir),
            filetypes=[("CQMotion preset JSON", "*.json"), ("all files", "*.*")],
        )
        if not p:
            return
        try:
            pc = PS.load_preset(Path(p))
            self._ps_populate_from_cfg(pc)
            self.status.set(f"loaded preset {Path(p).name}")
        except Exception as e:                                  # noqa: BLE001
            messagebox.showerror("Load preset", str(e))

    def _ps_save_preset(self):
        pdir = P.APP_DIR / "presets"
        pdir.mkdir(exist_ok=True)
        p = filedialog.asksaveasfilename(
            initialdir=str(pdir),
            defaultextension=".json",
            filetypes=[("CQMotion preset JSON", "*.json"), ("all files", "*.*")],
        )
        if not p:
            return
        try:
            PS.save_preset(Path(p), self._ps_collect_plot_cfg())
            self.status.set(f"saved preset {Path(p).name}")
            messagebox.showinfo("Save preset", f"Preset saved to\n{p}")
        except Exception as e:                                  # noqa: BLE001
            messagebox.showerror("Save preset", str(e))

    def _ps_reset_defaults(self):
        if not messagebox.askyesno("Reset Plot & Stats",
                                   "Reset fonts, colors, group labels, and stat overrides to defaults?"):
            return
        self._ps_populate_from_cfg(PS.merge_plot_cfg(None))
        self.status.set("plot & stats settings reset to defaults")

    def _ps_generate_plots(self):
        cfg = self._apply_config_from_form()
        P.save_config(cfg)
        self._nb.select(self._run_tab)
        self._run_worker(P.cmd_plot, self._ns(), "plot", self.log)

    def _ps_open_stats_editor(self):
        """Interactive per-metric p-value & ns override editor."""
        import copy
        import itertools
        import pandas as pd

        pc = self._ps_collect_plot_cfg()
        self._apply_config_from_form()
        sp = P.AGG_DIR / "summary.csv"
        if not sp.exists():
            messagebox.showinfo("Per-Metric Stats Editor",
                                f"No summary.csv found at\n{sp}\n\nRun Aggregate first.")
            return
        summ = pd.read_csv(sp)
        if "sample" not in summ.columns:
            messagebox.showinfo("Per-Metric Stats Editor", "summary.csv has no 'sample' column.")
            return
        summ["sample"] = summ["sample"].fillna("").astype(str).str.strip().replace("nan", "")
        qc_drop = P._load_qc(P.AGG_DIR) or set()
        if qc_drop:
            summ = summ[~summ["well_name"].isin(qc_drop)].reset_index(drop=True)
        grp = summ[summ["sample"].ne("")].copy()
        if grp.empty:
            messagebox.showinfo("Per-Metric Stats Editor", "No labelled sample rows in summary.csv.")
            return

        order, styles = PS.resolve_groups_for_data(list(dict.fromkeys(grp["sample"])), pc)
        if len(order) < 2:
            messagebox.showinfo("Per-Metric Stats Editor", "Need at least 2 sample groups.")
            return

        all_stats = P._compute_all_grouped_stats(grp, order, pc)
        metrics = [(k, v) for k, v in P.FULL_METRICS if k in grp.columns]
        if not metrics:
            return

        working_ov: dict[str, dict[str, str]] = copy.deepcopy(pc.get("stat_overrides") or {})
        sel_pairs = [
            (str(p[0]), str(p[1])) for p in (pc.get("stat_pairs") or [])
            if isinstance(p, (list, tuple)) and len(p) == 2 and p[0] in styles and p[1] in styles
        ] or SU.suggest_meaningful_pairs(order)
        sel_set = set()
        for a, b in sel_pairs:
            sel_set.add((a, b))
            sel_set.add((b, a))

        dlg = tk.Toplevel(self)
        dlg.title("Per-Metric Statistics & p-Value / ns Bracket Editor")
        dlg.geometry("920x560")
        dlg.transient(self)
        dlg.grab_set()

        ttk.Label(
            dlg, foreground=MUTE, padding=(12, 8, 12, 4),
            text=(
                f"Test: {SU.STAT_TESTS.get(pc['stat_test'], pc['stat_test'])}   |   "
                f"Global threshold: p ≤ {pc['stat_p_threshold']}   |   "
                "Choose Auto, Force show (p), Force show (ns), or Hide for any comparison on any metric."
            ),
        ).pack(anchor="w")

        split = ttk.Panedwindow(dlg, orient="horizontal")
        split.pack(fill="both", expand=True, padx=10, pady=4)

        left = ttk.Frame(split, padding=4)
        right = ttk.Frame(split, padding=6)
        split.add(left, weight=1)
        split.add(right, weight=3)

        ttk.Label(left, text="Metrics", font=("Segoe UI Semibold", 10)).pack(anchor="w")
        lb = tk.Listbox(left, exportselection=False, width=32, font=("Segoe UI", 9))
        lb.pack(fill="both", expand=True, pady=(4, 0))
        for col, lab in metrics:
            op = all_stats.get(col, {}).get("omnibus_p", float("nan"))
            op_s = SU.format_3sf(op) if op == op else "NA"
            lb.insert("end", f"{lab}  (p={op_s})")

        r_head = ttk.Label(right, text="", font=("Segoe UI Semibold", 11))
        r_head.pack(anchor="w")
        r_sub = ttk.Label(right, text="", foreground=MUTE)
        r_sub.pack(anchor="w", pady=(0, 8))

        tbl = ttk.Frame(right)
        tbl.pack(fill="both", expand=True)

        MODE_LABELS = {
            "auto": "Auto (follow global rule)",
            "show_p": "Force show (exact p)",
            "show_ns": "Force show (ns)",
            "hide": "Hide",
        }
        INV_MODE = {v: k for k, v in MODE_LABELS.items()}
        all_pairs = list(itertools.combinations(order, 2))
        lbl_map = {s: PS.plain_group_label(styles[s]) for s in order}
        cur_col_holder = [metrics[0][0]]

        def _render_metric(col: str, lab: str):
            cur_col_holder[0] = col
            for c in tbl.winfo_children():
                c.destroy()
            st = all_stats.get(col, {})
            r_head.configure(text=lab)
            op = st.get("omnibus_p", float("nan"))
            r_sub.configure(
                text=f"{st.get('omnibus_name', 'Stats')}:  omnibus p = {SU.format_3sf(op)}"
            )

            hdr = ttk.Frame(tbl)
            hdr.pack(fill="x", pady=(0, 4))
            ttk.Label(hdr, text="Comparison", width=44, font=("Segoe UI Semibold", 9)).pack(side="left")
            ttk.Label(hdr, text="Exact p (3sf)", width=12, font=("Segoe UI Semibold", 9)).pack(side="left")
            ttk.Label(hdr, text="Global?", width=8, font=("Segoe UI Semibold", 9)).pack(side="left")
            ttk.Label(hdr, text="Display on this graph", width=24, font=("Segoe UI Semibold", 9)).pack(side="left")

            pw = st.get("pairwise", {})
            m_ov = working_ov.setdefault(col, {})

            for a, b in all_pairs:
                rec = pw.get((a, b)) or pw.get((b, a))
                pv = rec["p_value"] if rec else float("nan")
                p3 = SU.format_3sf(pv)
                pk = SU.pair_key(a, b)
                pk_rev = SU.pair_key(b, a)
                cur_mode = m_ov.get(pk) or m_ov.get(pk_rev) or "auto"
                in_glob = (a, b) in sel_set

                rf = ttk.Frame(tbl)
                rf.pack(fill="x", pady=3)
                ttk.Label(rf, text=f"{lbl_map[a]}  vs  {lbl_map[b]}", width=44, anchor="w").pack(side="left")
                p_col = OKGREEN if (pv == pv and pv < 0.05) else ("#b36b00" if (pv == pv and pv <= pc["stat_p_threshold"]) else MUTE)
                ttk.Label(rf, text=p3, width=12, foreground=p_col).pack(side="left")
                ttk.Label(rf, text="Yes" if in_glob else "No", width=8,
                          foreground=INK if in_glob else MUTE).pack(side="left")

                mv = tk.StringVar(value=MODE_LABELS.get(cur_mode, MODE_LABELS["auto"]))
                cb = ttk.Combobox(rf, textvariable=mv, values=list(MODE_LABELS.values()),
                                  state="readonly", width=24)
                cb.pack(side="left")

                def _on_pick(*_, var=mv, key=pk, key_r=pk_rev, ov_dict=m_ov):
                    mode = INV_MODE.get(var.get(), "auto")
                    ov_dict.pop(key_r, None)
                    if mode == "auto":
                        ov_dict.pop(key, None)
                    else:
                        ov_dict[key] = mode
                mv.trace_add("write", _on_pick)

        def _on_select(_evt=None):
            sel = lb.curselection()
            if sel:
                col, lab = metrics[sel[0]]
                _render_metric(col, lab)

        lb.bind("<<ListboxSelect>>", _on_select)
        lb.selection_set(0)
        _render_metric(*metrics[0])

        foot = ttk.Frame(dlg, padding=10)
        foot.pack(fill="x")

        def _reset_cur():
            working_ov.pop(cur_col_holder[0], None)
            _on_select()

        def _reset_all():
            working_ov.clear()
            _on_select()

        def _apply():
            cleaned = {k: v for k, v in working_ov.items() if v}
            self._plot_cfg["stat_overrides"] = cleaned
            self._ps_refresh_override_note()
            self.status.set("updated per-metric p-value / ns overrides (remember to Save or Generate Plots)")
            dlg.destroy()

        ttk.Button(foot, text="Reset this metric", command=_reset_cur).pack(side="left")
        ttk.Button(foot, text="Reset all overrides", command=_reset_all).pack(side="left", padx=6)
        ttk.Button(foot, text="Cancel", command=dlg.destroy).pack(side="right")
        ttk.Button(foot, text="Apply overrides", style="Accent.TButton",
                   command=_apply).pack(side="right", padx=6)

    # ---- run plumbing -----------------------------------------------
    def _apply_config_from_form(self) -> dict:
        # start from what's on disk so config-only keys (java_xmx, mm_src_macro,
        # analyze_input, analyze_max_stack_mb, ...) survive a Save from the GUI
        cfg = P.load_config()
        cfg.update({
            "input_dir": self.vars["input_dir"].get().strip(),
            "imagej_dir": self.vars["imagej_dir"].get().strip(),
            "fiji_exe": self.vars["fiji_exe"].get().strip(),
            "output_dir": self.vars["output_dir"].get().strip(),
            "framerate": _int(self.vars["framerate"].get(), 40),
            "field": self.vars["field"].get().strip() or "F0001",
            "compression": self.vars["compression"].get(),
            "mm_speed_window": _int(self.vars["mm_speed_window"].get(), 2),
            "mm_snr": self.chk["mm_snr"].get(),
            "mm_auto_ref": self.chk["mm_auto_ref"].get(),
            "mm_transient": self.chk["mm_transient"].get(),
            "fiji_mem": _mem_store(self.vars["fiji_mem"].get()),
            "plate_rows": _int(self.vars["plate_rows"].get(), 8),
            "plate_cols": _int(self.vars["plate_cols"].get(), 12),
            "qc_min_beats": _int(self.vars["qc_min_beats"].get(), 3),
            "qc_rr_cv_max": _float(self.vars["qc_rr_cv_max"].get(), 0.5),
            "qc_outlier": self.vars["qc_outlier"].get() or "mad",
            "qc_outlier_k": _float(self.vars["qc_outlier_k"].get(), 3.5),
            "qc_exclude": self.vars["qc_exclude"].get().strip(),
            "qc_min_amplitude": _float(self.vars["qc_min_amplitude"].get(), 0.0),
            "qc_metric_cv_max": _float(self.vars["qc_metric_cv_max"].get(), 0.0),
            "plot_cfg": self._ps_collect_plot_cfg() if hasattr(self, "ps_vars") else self._plot_cfg,
        })
        P.apply_config(cfg)
        return cfg

    def _save_config(self):
        P.save_config(self._apply_config_from_form())
        self.status.set(f"saved {P.CONFIG_PATH}")
        messagebox.showinfo("Settings", f"written to\n{P.CONFIG_PATH}")

    def _ns(self) -> SimpleNamespace:
        return SimpleNamespace(
            wells=self.vars["wells"].get().strip() or "all",
            framerate=_int(self.vars["framerate"].get(), 40),
            field=self.vars["field"].get().strip() or None,
            compression=self.vars["compression"].get() or None,
            speed_window=_int(self.vars["mm_speed_window"].get(), 2),
            snr=self.chk["mm_snr"].get(),
            auto_ref=self.chk["mm_auto_ref"].get(),
            transient=self.chk["mm_transient"].get(),
            overwrite=bool(self.overwrite.get()),
            regen_macro=False,
            metadata=None,
            preset=None,
            plot_cfg=self._ps_collect_plot_cfg() if hasattr(self, "ps_vars") else self._plot_cfg,
        )

    def _start(self, stage: str):
        fn = {"convert": P.cmd_convert, "analyze": P.cmd_analyze,
              "aggregate": P.cmd_aggregate, "plot": P.cmd_plot, "all": P.cmd_all}[stage]
        self._apply_config_from_form()
        self._run_worker(fn, self._ns(), stage, self.log)

    def _run_worker(self, fn, ns, title: str, log_widget):
        if self.worker and self.worker.is_alive():
            return
        self._active_log = log_widget
        for b in self._busy_btns:
            b.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.prog.start(12)
        self.status.set(f"running {title} ...")
        log_widget.insert("end", f"\n======== {title} ========\n")
        log_widget.see("end")

        def work():
            P._reset_cancel()
            w = TextQueueWriter(self.q)
            try:
                with contextlib.redirect_stdout(w), contextlib.redirect_stderr(w):
                    fn(ns)
                self.q.put("\n[done]\n")
            except SystemExit as e:
                self.q.put(f"\n[stopped] {e}\n")
            except Exception:
                self.q.put("\n" + traceback.format_exc() + "\n")
            finally:
                self.q.put(("__END__", title))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def _drain(self):
        try:
            while True:
                item = self.q.get_nowait()
                if isinstance(item, tuple) and item and item[0] == "__END__":
                    for b in self._busy_btns:
                        b.configure(state="normal")
                    self.stop_btn.configure(state="disabled")
                    self.prog.stop()
                    self.status.set(f"{item[1]} finished")
                else:
                    self._active_log.insert("end", item)
                    self._active_log.see("end")
        except queue.Empty:
            pass
        self.after(80, self._drain)

    # ---- misc -----------------------------------------------------------
    def _refresh_path_marks(self):
        checks = {
            "input_dir": lambda p: Path(p).is_dir(),
            "imagej_dir": lambda p: (Path(p) / "ij.jar").exists(),
            "fiji_exe": lambda p: Path(p).exists(),
            "output_dir": lambda p: True,
        }
        for k, mark in self._marks.items():
            val = self.vars[k].get().strip()
            try:
                ok = bool(val) and checks[k](val)
            except Exception:
                ok = False
            mark.configure(text="✓" if ok else "✗",
                           foreground=OKGREEN if ok else ERRRED)

    def _open_output(self):
        self._apply_config_from_form()
        P.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(P.OUTPUT_DIR)                        # noqa: S606
        except Exception:
            messagebox.showinfo("Output", str(P.OUTPUT_DIR))


def _int(s, default):
    try:
        return int(float(str(s).strip()))
    except (TypeError, ValueError):
        return default


def _float(s, default):
    try:
        return float(str(s).strip())
    except (TypeError, ValueError):
        return default


def _safe_hex(s: str, default: str = "#88ccee") -> str:
    val = str(s or "").strip()
    if re.match(r"^#[0-9a-fA-F]{6}$", val):
        return val.lower()
    return default


def _mem_display(cfg_val) -> str:
    """config 'fiji_mem' -> what the Setup field shows ('Auto' or a GB number)."""
    s = str(cfg_val).strip().lower()
    if s in ("", "auto"):
        return "Auto"
    m = re.match(r"^(\d+)\s*([mg])?$", s)
    if m:
        n = int(m.group(1))
        if m.group(2) == "g":
            return str(n)
        return str(round(n / 1000)) if n >= 1000 else str(n)   # 16000m -> "16"
    return str(cfg_val)


def _mem_store(field_val) -> str:
    """Setup field text -> config 'fiji_mem' ('auto' or '<MB>m'). Junk -> 'auto'."""
    s = str(field_val).strip().lower()
    if s in ("", "auto"):
        return "auto"
    m = re.match(r"^(\d+)\s*([mg])?$", s)
    if not m:
        return "auto"
    n = int(m.group(1))
    if m.group(2) == "m":
        mb = n
    elif m.group(2) == "g":
        mb = n * 1000
    else:                                    # bare number = GB
        mb = n * 1000 if n <= 128 else n
    return f"{mb}m" if mb >= 2000 else "auto"


if __name__ == "__main__":
    App().mainloop()
