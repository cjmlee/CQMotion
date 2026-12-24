#!/usr/bin/env python3
r"""
CQMotion pipeline
================

End-to-end workflow for contraction analysis from CQ1 image files:
Yokogawa CQ1 .tif stacks -> .avi -> MuscleMotion -> values -> plots

Stages (run individually or with `all`):
    convert     .tif stacks       -> <output>/avi/W####.avi          (ImageJ)
    analyze     <output>/avi/*.avi -> <output>/mm_results/           (Fiji --headless + MuscleMotion)
    aggregate   mm_results/*.txt   -> <output>/aggregated/*.csv      (+ merges treatment metadata)
    plot        aggregated/*.csv   -> <output>/aggregated/plots/

Configuration lives in `config.json` next to this file (written by the GUI, or
edit by hand). Anything not in config.json falls back to DEFAULTS below.
Per-well treatments live in `metadata.csv` (columns: well_name, sample,
replicate, treatment) - also written by the GUI.

Examples
--------
    python pipeline.py info
    python pipeline.py all --wells all
    python pipeline.py convert --wells 1-4
    python pipeline.py analyze --snr 0 --transient 0     # faster: traces only
    python pipeline.py aggregate && python pipeline.py plot
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import plot_style as PS
import stats_utils as SU

# --------------------------------------------------------------------------- #
# frozen (PyInstaller) vs. source layout
# --------------------------------------------------------------------------- #
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))   # read-only assets
APP_DIR = (Path(sys.executable).resolve().parent if FROZEN
           else Path(__file__).resolve().parent)                              # writable
MACRO_ASSET_DIR = BUNDLE_DIR / "macros"          # ships tif_to_avi.ijm
CONFIG_PATH = APP_DIR / "config.json"

# --------------------------------------------------------------------------- #
# defaults - overridden by config.json / GUI / CLI
# --------------------------------------------------------------------------- #
DEFAULTS: dict = {
    # blank on a fresh install - set these in the GUI's Setup tab (-> config.json)
    "input_dir":     "",     # folder of  W####F####T####Z###C#.tif  files
    "imagej_dir":    "",     # ImageJ install (has ij.jar + plugins\MUSCLEMOTION v1.0.ijm)
    "fiji_exe":      "",     # ...\Fiji.app\ImageJ-win64.exe
    "mm_src_macro":  "",     # blank -> <imagej_dir>/plugins/MUSCLEMOTION v1.0.ijm
    "output_dir":    "",     # blank -> <APP_DIR>/output
    "framerate":     40,
    "field":         "F0001",
    "compression":   "PNG",  # PNG (lossless) | JPEG | None
    "mm_speed_window": 2,
    "mm_snr":        1,       # max-projection SNR mask
    "mm_auto_ref":   1,       # automatic reference-frame detection
    "mm_transient":  1,       # automatic transient / peak detection
    "java_xmx":      "4096m",
    "fiji_mem":      "auto",   # "auto" = ~55% of physical RAM, clamped 6-24 GB
                               # (MuscleMotion's head-less per-frame loops are
                               # memory-hungry). Or set an explicit "16000m".
    # --- analyze input handling ------------------------------------------------
    # "tiff": transcode each well's AVI to an 8-bit grayscale multipage TIFF in
    #         scratch and let MuscleMotion open it as a disk-backed VIRTUAL stack
    #         (headless-safe, memory no longer scales with movie length).
    # "avi" : legacy behaviour - hand the raw .avi straight to the macro.
    "analyze_input": "tiff",
    "analyze_max_stack_mb": 3500,   # bin 2x until the 8-bit stack fits under this
    "plate_rows":    8,
    "plate_cols":    12,
    # --- quality control (aggregated/qc.csv; plot & combine drop failing wells)
    "qc_min_beats":  3,       # fewer detected beats -> fail
    "qc_rr_cv_max":  0.5,     # peak-to-peak interval coeff. of variation -> fail
    "qc_outlier":    "mad",   # none | iqr | mad | sd  (within-sample outlier test)
    "qc_outlier_k":  3.5,     # fence width (mad/sd); use ~1.5 for iqr
    "qc_exclude":    "",      # always-drop wells, e.g. "A11,B03"
    "qc_min_amplitude": 0.0,  # drop wells with mean contraction amplitude below this a.u. (0 = off)
    "qc_metric_cv_max": 0.0,  # drop wells whose within-well CV (sd/mean) of time-to-peak OR
                              #   relaxation exceeds this (0 = off; try 0.3)
    # --- plot appearance, group ordering/labels/colors, & statistics (v1.0.5)
    "plot_cfg":      PS.merge_plot_cfg(None),
}

FNAME_RE = re.compile(r"^W(\d+)F(\d+)T(\d+)Z(\d+)C(\d+)\.tif$", re.IGNORECASE)

# populated by apply_config()
CFG: dict = {}


def load_config() -> dict:
    cfg = dict(DEFAULTS)
    cfg["plot_cfg"] = PS.merge_plot_cfg(None)
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for k, v in raw.items():
                if k == "plot_cfg":
                    cfg["plot_cfg"] = PS.merge_plot_cfg(v)
                elif k in DEFAULTS:
                    cfg[k] = v
        except Exception as e:                                    # noqa: BLE001
            print(f"WARNING: could not read {CONFIG_PATH}: {e}")
    return cfg


def _physical_ram_mb() -> int:
    """Best-effort total physical RAM in MB (0 if it can't be determined)."""
    try:
        return int(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1048576)
    except (AttributeError, ValueError, OSError):
        pass
    try:                                                     # Windows
        import ctypes

        class _MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

        m = _MS()
        m.dwLength = ctypes.sizeof(_MS)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return int(m.ullTotalPhys / 1048576)
    except Exception:                                         # noqa: BLE001
        pass
    return 0


def resolve_fiji_mem(value: str) -> str:
    """'auto' -> ~55% of physical RAM clamped to 6-24 GB; anything else passes through."""
    if str(value).strip().lower() != "auto":
        return str(value)
    ram = _physical_ram_mb()
    if ram <= 0:
        return "8000m"                                        # unknown box: safe-ish
    return f"{max(6000, min(24000, round(ram * 0.55 / 1000) * 1000))}m"


def save_config(cfg: dict) -> None:
    merged = dict(DEFAULTS)
    merged["plot_cfg"] = PS.merge_plot_cfg(None)
    for k, v in cfg.items():
        if k == "plot_cfg":
            merged["plot_cfg"] = PS.merge_plot_cfg(v)
        elif k in DEFAULTS:
            merged[k] = v
    CONFIG_PATH.write_text(json.dumps(merged, indent=2), encoding="utf-8")


def apply_config(overrides: dict | None = None) -> dict:
    """Merge DEFAULTS <- config.json <- overrides; publish as module globals."""
    cfg = load_config()
    if overrides:
        for k, v in overrides.items():
            if v is None:
                continue
            if k == "plot_cfg":
                cfg["plot_cfg"] = PS.merge_plot_cfg(v)
            else:
                cfg[k] = v
    CFG.clear()
    CFG.update(cfg)

    g = globals()
    g["INPUT_DIR"] = Path(cfg["input_dir"])
    g["IMAGEJ_DIR"] = Path(cfg["imagej_dir"])
    g["JAVA_EXE"] = g["IMAGEJ_DIR"] / "jre" / "bin" / "java.exe"
    g["IJ_JAR"] = g["IMAGEJ_DIR"] / "ij.jar"
    g["FIJI_EXE"] = Path(cfg["fiji_exe"])
    g["JAVA_XMX"] = str(cfg["java_xmx"])
    g["FIJI_MEM"] = resolve_fiji_mem(cfg["fiji_mem"])
    g["MM_SRC_MACRO"] = (Path(cfg["mm_src_macro"]) if cfg["mm_src_macro"]
                         else g["IMAGEJ_DIR"] / "plugins" / "MUSCLEMOTION v1.0.ijm")
    out = Path(cfg["output_dir"]) if cfg["output_dir"] else APP_DIR / "output"
    g["OUTPUT_DIR"] = out
    g["AVI_DIR"] = out / "avi"
    g["MM_DIR"] = out / "mm_results"
    g["AGG_DIR"] = out / "aggregated"
    g["GEN_MACRO"] = APP_DIR / "musclemotion_auto.ijm"
    g["METADATA_PATH"] = APP_DIR / "metadata.csv"
    g["FRAMERATE"] = int(cfg["framerate"])
    g["FIELD"] = cfg["field"]
    g["COMPRESSION"] = cfg["compression"]
    g["ANALYZE_INPUT"] = str(cfg["analyze_input"]).lower()
    g["ANALYZE_MAX_STACK_MB"] = int(cfg["analyze_max_stack_mb"])
    g["MM_SPEED_WINDOW"] = int(cfg["mm_speed_window"])
    g["MM_SNR"] = int(cfg["mm_snr"])
    g["MM_AUTO_REF"] = int(cfg["mm_auto_ref"])
    g["MM_TRANSIENT"] = int(cfg["mm_transient"])
    g["PLATE_ROWS"] = int(cfg["plate_rows"])
    g["PLATE_COLS"] = int(cfg["plate_cols"])
    g["QC_MIN_BEATS"] = int(cfg["qc_min_beats"])
    g["QC_RR_CV_MAX"] = float(cfg["qc_rr_cv_max"])
    g["QC_OUTLIER"] = str(cfg["qc_outlier"]).lower()
    g["QC_OUTLIER_K"] = float(cfg["qc_outlier_k"])
    g["QC_EXCLUDE"] = str(cfg["qc_exclude"])
    g["QC_MIN_AMPLITUDE"] = float(cfg["qc_min_amplitude"])
    g["QC_METRIC_CV_MAX"] = float(cfg["qc_metric_cv_max"])
    g["QC_PATH"] = g["AGG_DIR"] / "qc.csv"
    g["PLOT_CFG"] = PS.merge_plot_cfg(cfg.get("plot_cfg"))
    return cfg


apply_config()          # run at import so the CLI and the GUI share config.json


# --------------------------------------------------------------------------- #
# subprocess plumbing (streams child stdout live; cancellable)
# --------------------------------------------------------------------------- #
_CURRENT_PROC: subprocess.Popen | None = None
_CANCELLED = False


def cancel() -> None:
    """Ask the running stage to stop (kills the current ImageJ/Fiji child)."""
    global _CANCELLED
    _CANCELLED = True
    p = _CURRENT_PROC
    if p and p.poll() is None:
        try:
            p.terminate()
        except Exception:                                       # noqa: BLE001
            pass


def _reset_cancel() -> None:
    global _CANCELLED
    _CANCELLED = False


_NOISE = ("HotSpot", "deprecated", "PermSize", "using incremental CMS",
          "ignoring option")


def _run(cmd: list[str], cwd: Path, tag: str) -> tuple[int, str]:
    global _CURRENT_PROC
    for exe in (cmd[0],):
        if not Path(exe).exists():
            print(f"[{tag}] NOT FOUND: {exe}")
            return 127, ""
    print(f"[{tag}] {' '.join(Path(c).name if os.path.sep in c else c for c in cmd[:2])} ...")
    t0 = time.time()
    proc = subprocess.Popen(cmd, cwd=str(cwd), text=True, bufsize=1,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    _CURRENT_PROC = proc
    lines: list[str] = []
    try:
        for line in proc.stdout:                                # type: ignore[union-attr]
            s = line.rstrip("\n")
            if s and not any(n in s for n in _NOISE):
                print(s)
                lines.append(s)
        proc.wait()
    finally:
        _CURRENT_PROC = None
    print(f"[{tag}] exit {proc.returncode} in {time.time() - t0:.1f}s")
    return proc.returncode, "\n".join(lines)


def run_imagej(macro: Path, arg: str) -> tuple[int, str]:
    if not IJ_JAR.exists():
        sys.exit(f"ij.jar not found - check imagej_dir in config: {IJ_JAR}")
    return _run([str(JAVA_EXE), f"-Xmx{JAVA_XMX}", "-cp", str(IJ_JAR),
                 "ij.ImageJ", "-batch", str(macro), arg], IMAGEJ_DIR, "imagej")


def run_fiji(macro: Path, arg: str) -> tuple[int, str]:
    if not FIJI_EXE.exists():
        sys.exit(f"Fiji not found - check fiji_exe in config: {FIJI_EXE}")
    return _run([str(FIJI_EXE), "--headless", "--console", f"--mem={FIJI_MEM}",
                 "-macro", str(macro), arg], FIJI_EXE.parent, "fiji")


def _robust_rmtree(p: Path, tries: int = 6, wait: float = 1.5) -> None:
    for i in range(tries):
        if not p.exists():
            return
        try:
            shutil.rmtree(p)
            return
        except PermissionError:
            if i == tries - 1:
                print(f"  (warning: could not remove {p} - still locked)")
                return
            time.sleep(wait)


# --------------------------------------------------------------------------- #
# shared helpers
# --------------------------------------------------------------------------- #
def scan_input(input_dir: Path) -> dict[int, dict]:
    wells: dict[int, dict] = {}
    for p in input_dir.glob("*.tif"):
        m = FNAME_RE.match(p.name)
        if not m:
            continue
        w, f, t, z, c = (int(x) for x in m.groups())
        d = wells.setdefault(w, {"frames": 0, "fields": set(), "zs": set(), "channels": set()})
        d["frames"] += 1
        d["fields"].add(f)
        d["zs"].add(z)
        d["channels"].add(c)
    return dict(sorted(wells.items()))


def parse_wells(spec: str, available: list[int]) -> list[int]:
    if not spec or str(spec).lower() == "all":
        return list(available)
    out: set[int] = set()
    for chunk in str(spec).split(","):
        chunk = chunk.strip()
        if "-" in chunk:
            a, b = chunk.split("-", 1)
            out.update(range(int(a), int(b) + 1))
        elif chunk:
            out.add(int(chunk))
    return sorted(out)


def well_name(w: int) -> str:
    """Well index (1-based, row-major) -> 'A01' style, using the plate size."""
    idx = w - 1
    return f"{chr(ord('A') + idx // PLATE_COLS)}{idx % PLATE_COLS + 1:02d}"


def _arg(a, name, default=None):
    """getattr(a, name), but treat missing/None as 'use default' (0 is kept)."""
    v = getattr(a, name, None) if a is not None else None
    return default if v is None else v


# --------------------------------------------------------------------------- #
# treatment metadata
# --------------------------------------------------------------------------- #
def load_metadata(path: Path | None = None):
    """Return a DataFrame [well_name, sample, replicate, treatment] or None."""
    import pandas as pd
    p = Path(path) if path else METADATA_PATH
    if not p.exists():
        return None
    df = pd.read_csv(p, dtype=str).fillna("")
    df.columns = [c.strip().lower() for c in df.columns]
    if "well_name" not in df.columns:
        if "well" in df.columns:
            df["well_name"] = df["well"].apply(
                lambda x: well_name(int(float(x))) if str(x).strip() else "")
        else:
            print(f"WARNING: {p} has no 'well_name' or 'well' column - ignored")
            return None
    df["well_name"] = df["well_name"].str.strip().str.upper()
    for c in ("sample", "replicate", "treatment"):
        if c not in df.columns:
            df[c] = ""
        df[c] = df[c].astype(str).str.strip()
    # treatment = "Sample_Replicate"; split it back if only treatment given
    need = df["treatment"].ne("") & (df["sample"].eq("") | df["replicate"].eq(""))
    for i in df.index[need]:
        t = df.at[i, "treatment"]
        s, _, r = t.rpartition("_")
        df.at[i, "sample"] = df.at[i, "sample"] or (s or t)
        df.at[i, "replicate"] = df.at[i, "replicate"] or r
    blank = df["treatment"].eq("") & df["sample"].ne("")
    df.loc[blank, "treatment"] = (
        df.loc[blank, "sample"] + "_" + df.loc[blank, "replicate"]).str.rstrip("_")
    df = df[df["well_name"].ne("")]
    return df[["well_name", "sample", "replicate", "treatment"]].drop_duplicates("well_name")


# --------------------------------------------------------------------------- #
# stage: info
# --------------------------------------------------------------------------- #
def cmd_info(a=None) -> None:
    print(f"config    : {CONFIG_PATH}  ({'exists' if CONFIG_PATH.exists() else 'defaults'})")
    print(f"input dir : {INPUT_DIR}")
    print(f"imagej    : {IMAGEJ_DIR}   ({'ok' if IJ_JAR.exists() else 'MISSING ij.jar'})")
    print(f"fiji      : {FIJI_EXE}   ({'ok' if FIJI_EXE.exists() else 'MISSING'})")
    print(f"fiji mem  : {FIJI_MEM}   (config: {CFG['fiji_mem']}; RAM {_physical_ram_mb() or '?'} MB)")
    print(f"MM macro  : {MM_SRC_MACRO}   ({'ok' if MM_SRC_MACRO.exists() else 'MISSING'})")
    print(f"output    : {OUTPUT_DIR}")
    wells = scan_input(INPUT_DIR)
    if not wells:
        print(f"\nNo W####F####T####Z###C#.tif files found in {INPUT_DIR}")
        return
    fc = {w: d["frames"] for w, d in wells.items()}
    uniq = sorted(set(fc.values()))
    anyd = next(iter(wells.values()))
    print(f"\nwells     : {len(wells)}  ({min(wells)}..{max(wells)})")
    print(f"frames    : {uniq if len(uniq) > 1 else uniq[0]} per well")
    print(f"fields    : {sorted(anyd['fields'])}   z {sorted(anyd['zs'])}   c {sorted(anyd['channels'])}")
    if len(uniq) > 1:
        print(f"WARNING   : uneven frame counts: {fc}")
    md = load_metadata()
    if md is not None:
        print(f"metadata  : {len(md)} wells labelled  ({METADATA_PATH})")
    ex = sorted(AVI_DIR.glob('*.avi'))
    print(f"AVIs done : {len(ex)}")
    print(f"MM done   : {len(list(MM_DIR.glob('W*-Contr-Results')))}")


# --------------------------------------------------------------------------- #
# stage: convert   (.tif -> .avi)
# --------------------------------------------------------------------------- #
def cmd_convert(a=None) -> None:
    wells = scan_input(INPUT_DIR)
    if not wells:
        sys.exit(f"No matching .tif files in {INPUT_DIR}")
    want = [w for w in parse_wells(_arg(a, "wells", "all"), list(wells)) if w in wells]
    if not want:
        sys.exit("No wells selected / found.")

    AVI_DIR.mkdir(parents=True, exist_ok=True)
    if _arg(a, "overwrite"):
        for w in want:
            (AVI_DIR / f"W{w:04d}.avi").unlink(missing_ok=True)

    fps = _arg(a, "framerate") or FRAMERATE
    field = _arg(a, "field") or FIELD
    comp = _arg(a, "compression") or COMPRESSION
    macro = MACRO_ASSET_DIR / "tif_to_avi.ijm"
    print(f"convert: wells {want}  fps={fps} field={field} compression={comp}")

    blocks: list[list[int]] = []
    for w in want:
        if blocks and w == blocks[-1][1] + 1:
            blocks[-1][1] = w
        else:
            blocks.append([w, w])

    log, rc_total = [], 0
    for lo, hi in blocks:
        if _CANCELLED:
            break
        rc, out = run_imagej(macro, "|".join(
            [str(INPUT_DIR), str(AVI_DIR), str(fps), str(lo), str(hi), field, comp]))
        rc_total |= rc
        log.append(out)
    (AVI_DIR / "_convert_log.txt").write_text(
        f"# {time.strftime('%Y-%m-%d %H:%M:%S')}\n" + "\n".join(log))

    made = sorted(AVI_DIR.glob("*.avi"))
    print(f"\n{len(made)} AVI(s) in {AVI_DIR}")
    if rc_total:
        print("NOTE: ImageJ returned non-zero - check the log above.")


# --------------------------------------------------------------------------- #
# stage: analyze   (.avi -> MuscleMotion)
# --------------------------------------------------------------------------- #
def ensure_mm_macro(force: bool = False) -> Path:
    import mm_patch
    newer = max((f.stat().st_mtime for f in (MM_SRC_MACRO, Path(mm_patch.__file__))
                 if f.exists()), default=0.0)
    if force or not GEN_MACRO.exists() or GEN_MACRO.stat().st_mtime < newer:
        if not MM_SRC_MACRO.exists():
            sys.exit(f"Stock MuscleMotion macro not found: {MM_SRC_MACRO}")
        print(f"[mm] generating {GEN_MACRO.name}")
        mm_patch.generate(MM_SRC_MACRO, GEN_MACRO)
    return GEN_MACRO


def cmd_analyze(a=None) -> None:
    macro = ensure_mm_macro(force=bool(_arg(a, "regen_macro")))
    avis = sorted(AVI_DIR.glob("W*.avi"))
    if not avis:
        sys.exit(f"No AVIs in {AVI_DIR} - run `convert` first.")
    all_wells = [int(re.search(r"W(\d+)", p.stem).group(1)) for p in avis]
    want = [w for w in parse_wells(_arg(a, "wells", "all"), all_wells) if w in all_wells]
    if not want:
        sys.exit("No wells selected / found among the AVIs.")

    MM_DIR.mkdir(parents=True, exist_ok=True)
    fps = _arg(a, "framerate") or FRAMERATE
    sw = _arg(a, "speed_window", MM_SPEED_WINDOW)
    snr = _arg(a, "snr", MM_SNR)
    aref = _arg(a, "auto_ref", MM_AUTO_REF)
    tr = _arg(a, "transient", MM_TRANSIENT)
    overwrite = bool(_arg(a, "overwrite"))
    scratch_root = OUTPUT_DIR / "_avi_run"

    print(f"analyze: wells {want}  fps={fps} speedWindow={sw} snr={snr} autoRef={aref} transient={tr}"
          f"  fiji_mem={FIJI_MEM} input={ANALYZE_INPUT}\n")
    _robust_rmtree(scratch_root)

    log, done, failed = [], [], []
    t_all = time.time()
    for w in want:
        if _CANCELLED:
            print("cancelled.")
            break
        tag = f"W{w:04d}"
        if overwrite:
            for d in MM_DIR.glob(f"{tag}-Contr-Results*"):
                shutil.rmtree(d, ignore_errors=True)
        elif (MM_DIR / f"{tag}-Contr-Results").exists():
            print(f"{tag}: already analysed - skipped (tick 'overwrite' to redo)")
            done.append(w)
            continue

        wd = scratch_root / tag
        wd.mkdir(parents=True, exist_ok=True)
        src = AVI_DIR / f"{tag}.avi"

        # Stage the input for MuscleMotion.  Default ("tiff"): transcode the AVI
        # to an 8-bit grayscale multipage TIFF so the macro opens it as a
        # disk-backed virtual stack (headless-safe, flat memory).  Legacy
        # ("avi"): hand the raw .avi over as before.
        staged = False
        if ANALYZE_INPUT == "tiff":
            tif = wd / f"{tag}.tif"
            rc_t, out_t = run_fiji(MACRO_ASSET_DIR / "avi_to_stack.ijm",
                                   f"{src}|{tif}|{ANALYZE_MAX_STACK_MB}")
            log.append(f"----- {tag}  avi->tiff (rc={rc_t}) -----\n{out_t}")
            staged = tif.exists() and tif.stat().st_size > 0
            if not staged:
                print(f"  {tag}: AVI->TIFF transcode failed - falling back to raw AVI")
        if not staged:
            dst = wd / f"{tag}.avi"
            if not dst.exists():
                try:
                    os.link(src, dst)
                except OSError:
                    shutil.copy2(src, dst)

        rc, out = run_fiji(macro, "|".join(str(x) for x in
                           [wd, MM_DIR, fps, sw, snr, aref, tr]))
        log.append(f"===== {tag} (rc={rc}) =====\n{out}")
        if (MM_DIR / f"{tag}-Contr-Results" / "contraction.txt").exists():
            done.append(w)
        else:
            failed.append(w)
            print(f"  !! {tag}: no contraction.txt produced")
        _robust_rmtree(wd)          # free the (large) per-well scratch immediately

    _robust_rmtree(scratch_root)
    (MM_DIR / "_analyze_log.txt").write_text(
        f"# {time.strftime('%Y-%m-%d %H:%M:%S')}\n" + "\n\n".join(log))
    print(f"\nanalysed {len(done)}/{len(want)} wells in {(time.time()-t_all)/60:.1f} min"
          + (f"   FAILED: {failed}" if failed else ""))


# --------------------------------------------------------------------------- #
# stage: aggregate
# --------------------------------------------------------------------------- #
# Overview-results.txt column order (from setResult() in MUSCLEMOTION v1.0.ijm).
BEAT_COLS = [
    "contraction_duration_10pct_ms",
    "time_to_peak_ms",
    "relaxation_time_ms",
    "td90_ms",
    "td50_ms",
    "td10_ms",
    "baseline_au",
    "peak_amplitude_au",
    "contraction_amplitude_au",
    "peak_to_peak_ms",           # 0 for beat 0
]
SUMMARY_METRICS = [
    "contraction_amplitude_au", "peak_amplitude_au", "baseline_au",
    "time_to_peak_ms", "relaxation_time_ms",
    "contraction_duration_10pct_ms", "td10_ms", "td50_ms", "td90_ms",
]

# metrics screened for within-sample outliers
QC_METRICS = ["beat_rate_bpm", "mean_contraction_amplitude_au",
              "mean_time_to_peak_ms", "mean_relaxation_time_ms"]

# full set of MuscleMotion outputs shown in the bar figures (properly capitalised)
FULL_METRICS = [
    ("beat_rate_bpm", "Beat Rate (bpm)"),
    ("n_beats", "Number of Beats"),
    ("mean_contraction_amplitude_au", "Contraction Amplitude (a.u.)"),
    ("mean_peak_amplitude_au", "Peak Amplitude (a.u.)"),
    ("mean_baseline_au", "Baseline (a.u.)"),
    ("mean_time_to_peak_ms", "Time to Peak (ms)"),
    ("mean_relaxation_time_ms", "Relaxation Time (ms)"),
    ("mean_contraction_duration_10pct_ms", "Contraction Duration 10% (ms)"),
    ("mean_td10_ms", "Transient Duration 10% (ms)"),
    ("mean_td50_ms", "Transient Duration 50% (ms)"),
    ("mean_td90_ms", "Transient Duration 90% (ms)"),
]


def _savefig(fig, png_path, dpi: int | None = None) -> None:
    """Write the figure as BOTH .png and vector .pdf (png_path ends in .png)."""
    p = Path(png_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    use_dpi = int(dpi if dpi is not None else PLOT_CFG.get("dpi", 300))
    fig.savefig(p.with_suffix(".png"), dpi=use_dpi, bbox_inches="tight", pad_inches=0.14)
    fig.savefig(p.with_suffix(".pdf"), bbox_inches="tight", pad_inches=0.14)


def _robust_bounds(x, method: str, k: float):
    import numpy as np
    good = x.dropna().astype(float)
    if len(good) < 4 or method in ("none", ""):
        return -np.inf, np.inf
    if method == "iqr":
        q1, q3 = good.quantile(.25), good.quantile(.75)
        iqr = q3 - q1
        return q1 - k * iqr, q3 + k * iqr
    if method == "sd":
        mu, sd = good.mean(), good.std()
        return mu - k * sd, mu + k * sd
    med = good.median()                                    # default: MAD
    mad = (good - med).abs().median() * 1.4826
    if not mad:
        return -np.inf, np.inf
    return med - k * mad, med + k * mad


def compute_qc(summ, beats, *, min_beats=None, rr_cv_max=None,
               outlier=None, k=None, exclude=None,
               min_amplitude=None, metric_cv_max=None):
    """-> DataFrame[well, well_name, sample, n_beats, include, reason]."""
    import numpy as np
    import pandas as pd
    min_beats = QC_MIN_BEATS if min_beats is None else int(min_beats)
    rr_cv_max = QC_RR_CV_MAX if rr_cv_max is None else float(rr_cv_max)
    outlier = (QC_OUTLIER if outlier is None else str(outlier)).lower()
    k = QC_OUTLIER_K if k is None else float(k)
    min_amplitude = QC_MIN_AMPLITUDE if min_amplitude is None else float(min_amplitude)
    metric_cv_max = QC_METRIC_CV_MAX if metric_cv_max is None else float(metric_cv_max)
    raw = QC_EXCLUDE if exclude is None else str(exclude)
    excl = {w.strip().upper() for w in raw.replace(";", ",").split(",") if w.strip()}

    summ = summ.copy()
    for c in ("sample", "well_name"):
        if c in summ.columns:
            summ[c] = summ[c].fillna("").astype(str).str.strip().replace("nan", "")

    rr_cv: dict[int, float] = {}
    if beats is not None and len(beats) and "peak_to_peak_ms" in beats.columns:
        for w, g in beats.groupby("well"):
            v = g["peak_to_peak_ms"].iloc[1:].replace(0, np.nan).dropna()
            rr_cv[int(w)] = (float(v.std() / v.mean())
                             if len(v) >= 2 and v.mean() else np.nan)

    outl: dict[str, list[str]] = {}
    if outlier not in ("none", ""):
        grp = (summ.groupby(summ["sample"].replace("", "(none)"))
               if "sample" in summ.columns else [("(all)", summ)])
        for _, sub in grp:
            for m in [c for c in QC_METRICS if c in sub.columns]:
                lo, hi = _robust_bounds(sub[m], outlier, k)
                for _, r in sub.iterrows():
                    val = r[m]
                    if pd.notna(val) and (val < lo or val > hi):
                        outl.setdefault(r["well_name"], []).append(
                            m.replace("mean_", "").replace("_", " ").replace(",", " "))

    rows = []
    for _, r in summ.iterrows():
        wn, wi = r["well_name"], int(r["well"])
        why = []
        if wn.upper() in excl or str(wi) in excl:
            why.append("manual exclude")
        nb = r.get("n_beats", np.nan)
        if pd.notna(nb) and nb < min_beats:
            why.append(f"n_beats {int(nb)} < {min_beats}")
        cv = rr_cv.get(wi, np.nan)
        if pd.notna(cv) and cv > rr_cv_max:
            why.append(f"RR-interval CV {cv:.2f} > {rr_cv_max}")
        amp = r.get("mean_contraction_amplitude_au", np.nan)
        if min_amplitude > 0 and pd.notna(amp) and amp < min_amplitude:
            why.append(f"amplitude {amp:.0f} < {min_amplitude:g}")
        if metric_cv_max > 0:
            for mcol, scol, lab in (
                ("mean_time_to_peak_ms", "sd_time_to_peak_ms", "time-to-peak"),
                ("mean_relaxation_time_ms", "sd_relaxation_time_ms", "relaxation")):
                mv, sv = r.get(mcol, np.nan), r.get(scol, np.nan)
                if pd.notna(mv) and pd.notna(sv) and mv and sv / mv > metric_cv_max:
                    why.append(f"{lab} within-well CV {sv / mv:.2f} > {metric_cv_max:g}")
        if wn in outl:
            why.append("outlier: " + " / ".join(sorted(set(outl[wn]))))
        rows.append({"well": wi, "well_name": wn,
                     "sample": r.get("sample", ""),
                     "n_beats": (int(nb) if pd.notna(nb) else 0),
                     "include": len(why) == 0,
                     "reason": "; ".join(why)})
    return pd.DataFrame(rows)


def _load_qc(agg_dir: Path):
    """-> set of well_name strings to DROP, or None if no/broken qc.csv.

    Parsed by hand (not pandas): the last column, `reason`, may itself contain
    commas, and older files were written unquoted.
    """
    p = Path(agg_dir) / "qc.csv"
    if not p.exists():
        return None
    try:
        lines = [ln for ln in p.read_text().splitlines() if ln.strip()]
        hdr = [h.strip().strip('"').lower() for h in lines[0].split(",")]
        i_name, i_inc, ncol = hdr.index("well_name"), hdr.index("include"), len(hdr)
        drop = set()
        for ln in lines[1:]:
            parts = ln.split(",", ncol - 1)          # keep commas in trailing field
            if len(parts) < ncol:
                continue
            if parts[i_inc].strip().strip('"').lower() not in ("true", "1", "yes"):
                drop.add(parts[i_name].strip().strip('"'))
        return drop
    except (ValueError, IndexError, OSError) as e:
        print(f"WARNING: could not read {p} ({e}); ignoring QC.")
        return None


def _annotate_summary_qc(agg_dir: Path | None = None) -> int:
    """Refresh `qc_pass` (+ `qc_reason`) columns in summary.csv from qc.csv.

    summary.csv keeps every well; the columns just record the QC verdict.
    Returns the number of wells marked fail (0 if nothing to do).
    """
    import pandas as pd
    agg = Path(agg_dir) if agg_dir else AGG_DIR
    sp, qp = agg / "summary.csv", agg / "qc.csv"
    if not (sp.exists() and qp.exists()):
        return 0
    summ = pd.read_csv(sp)
    q = pd.read_csv(qp).set_index("well_name")
    inc = q["include"].astype(str).str.strip().str.lower().isin(("true", "1", "yes"))
    reason = q["reason"] if "reason" in q.columns else pd.Series("", index=q.index)
    summ["qc_pass"] = summ["well_name"].map(inc).fillna(True).astype(bool)
    summ["qc_reason"] = summ["well_name"].map(reason).fillna("")
    base = [c for c in summ.columns if c not in ("qc_pass", "qc_reason")]
    i = base.index("well_name") + 1 if "well_name" in base else 0
    summ = summ.reindex(columns=base[:i] + ["qc_pass", "qc_reason"] + base[i:])
    summ.to_csv(sp, index=False)
    return int((~summ["qc_pass"]).sum())


def cmd_qc(a=None) -> None:
    import pandas as pd
    if not (AGG_DIR / "summary.csv").exists():
        sys.exit(f"{AGG_DIR / 'summary.csv'} missing - run `aggregate` first.")
    summ = pd.read_csv(AGG_DIR / "summary.csv")
    beats = (pd.read_csv(AGG_DIR / "beats.csv")
             if (AGG_DIR / "beats.csv").exists() else None)
    qc = compute_qc(summ, beats,
                    min_beats=_arg(a, "min_beats"), rr_cv_max=_arg(a, "rr_cv_max"),
                    outlier=_arg(a, "outlier"), k=_arg(a, "outlier_k"),
                    exclude=_arg(a, "exclude"),
                    min_amplitude=_arg(a, "min_amplitude"),
                    metric_cv_max=_arg(a, "metric_cv_max"))
    qc.to_csv(QC_PATH, index=False)
    nfail = _annotate_summary_qc()
    npass = int(qc["include"].sum())
    print(f"QC: {npass}/{len(qc)} wells pass  ->  {QC_PATH}")
    print(f"    summary.csv annotated with qc_pass / qc_reason ({nfail} fail)")
    for _, r in qc[~qc["include"]].iterrows():
        print(f"  DROP  {r.well_name:4s}  {r.reason}")
    if "sample" in qc.columns:
        for s, g in qc.groupby("sample"):
            if s and len(g) >= 3 and int(g["include"].sum()) < 3:
                print(f"  !! sample '{s}': only {int(g['include'].sum())}/{len(g)} wells pass QC")
    print("\n`plot` and `combine` will now drop the failing wells "
          "(delete qc.csv to use all wells).")


def _read_xy(path: Path):
    import numpy as np
    if not path.exists():
        return None, None
    rows = [ln.split("\t") for ln in path.read_text().splitlines() if ln.strip()]
    a = np.array([(float(r[0]), float(r[1])) for r in rows if len(r) >= 2])
    if a.size == 0:
        return None, None
    return a[:, 0], a[:, 1]


def _parse_peak_frames(log_text: str) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    cur = None
    lines = log_text.splitlines()
    for i, ln in enumerate(lines):
        m = re.search(r"Evaluating file:W0*(\d+)", ln)
        if m:
            cur = int(m.group(1))
        if cur is not None and "Peaks detected at points" in ln and i + 1 < len(lines):
            try:
                out[cur] = [int(x) for x in lines[i + 1].strip().split(",") if x.strip()]
            except ValueError:
                pass
    return out


def _reconstruct_peak_frames(tr, beats, name2well: dict[str, int]) -> dict[int, list[int]]:
    """Exactly reconstruct MuscleMotion peak frame indices from traces_contraction.csv + beats.csv.

    MuscleMotion writes `peak_amplitude_au = y[maxList[k]]` (rounded to 3 dp) and
    `peak_to_peak_ms = (maxList[k] - maxList[k-1]) * dt_ms`. Matching cumulative
    frame deltas against `peak_amplitude_au` recovers the exact frame indices
    even when Fiji's headless launcher does not capture ImageJ Log stdout.
    """
    import numpy as np

    out: dict[int, list[int]] = {}
    if tr is None or tr.empty or "time_ms" not in tr.columns or beats is None or beats.empty:
        return out

    t_vals = tr["time_ms"].to_numpy(dtype=float)
    if len(t_vals) < 2:
        return out
    dt = float(np.median(np.diff(t_vals)))
    if not np.isfinite(dt) or dt <= 0:
        return out

    for wn, g in beats.groupby("well_name"):
        wn = str(wn).strip()
        if wn not in tr.columns or wn not in name2well:
            continue
        wi = int(name2well[wn])
        y_raw = tr[wn].to_numpy(dtype=float)
        fin = np.where(np.isfinite(y_raw))[0]
        if len(fin) == 0:
            continue
        y = y_raw[: int(fin[-1]) + 1]
        g_s = g.sort_values("beat") if "beat" in g.columns else g
        p_amps = g_s["peak_amplitude_au"].to_numpy(dtype=float)
        p2p = g_s["peak_to_peak_ms"].to_numpy(dtype=float)
        if len(p_amps) == 0:
            continue

        deltas = np.zeros(len(p_amps), dtype=int)
        for i in range(1, len(p_amps)):
            if np.isfinite(p2p[i]) and p2p[i] > 0:
                deltas[i] = deltas[i - 1] + int(round(p2p[i] / dt))
            else:
                deltas[i] = deltas[i - 1]

        max_d = int(deltas[-1])
        search_hi = max(0, len(y) - max_d)
        if search_hi == 0:
            continue

        # Exact-match candidates for beat 0 amplitude (Overview-results rounds to 3 dp)
        cands = np.where(np.abs(y[:search_hi] - p_amps[0]) < 0.02)[0]
        if len(cands) == 0:
            cands = np.argsort(np.abs(y[:search_hi] - p_amps[0]))[:20]

        best_p0, best_err = None, float("inf")
        for p0 in cands:
            idx = p0 + deltas
            if idx[-1] < len(y):
                err = float(np.max(np.abs(y[idx] - p_amps)))
                if err < best_err:
                    best_err = err
                    best_p0 = int(p0)

        if best_p0 is not None and best_err < 0.5:
            out[wi] = [int(best_p0 + d) for d in deltas]
        else:
            # Per-beat amplitude fallback (handles non-monotonic or missing p2p)
            pks = []
            for amp in p_amps:
                if np.isfinite(amp):
                    idx_m = int(np.argmin(np.abs(y - amp)))
                    if abs(y[idx_m] - amp) < 0.5:
                        pks.append(idx_m)
            if pks:
                out[wi] = sorted(set(pks))
    return out


def _load_peak_frames(mm_dir: Path, agg_dir: Path, summ, tr=None) -> dict[int, list[int]]:
    """Load per-well detected peak frame indices with robust multi-source fallback:
      1. mm_results/W####-Contr-Results/peaks.txt  (v1.0.5 macro direct dump)
      2. mm_results/_analyze_log.txt               (stdout log parse)
      3. Exact reconstruction from traces_contraction.csv + beats.csv
    """
    import pandas as pd

    out: dict[int, list[int]] = {}

    # Source 1: direct per-well peaks.txt (written by v1.0.5 macro)
    if mm_dir.exists():
        for d in mm_dir.glob("W*-Contr-Results"):
            pf = d / "peaks.txt"
            if not pf.exists():
                continue
            m = re.search(r"W0*(\d+)", d.name)
            if not m:
                continue
            try:
                nums = [int(float(x)) for x in pf.read_text().strip().split(",") if x.strip()]
                if nums:
                    out[int(m.group(1))] = nums
            except ValueError:
                pass

    # Source 2: _analyze_log.txt
    lg = mm_dir / "_analyze_log.txt"
    if lg.exists():
        for wi, pks in _parse_peak_frames(lg.read_text(errors="replace")).items():
            if wi not in out and pks:
                out[wi] = pks

    # Source 3: exact reconstruction from traces_contraction.csv + beats.csv
    need_wells = set(int(w) for w in summ["well"].dropna()) if "well" in summ.columns else set()
    missing = need_wells - set(out.keys())
    if missing:
        tr_df = tr
        if tr_df is None and (agg_dir / "traces_contraction.csv").exists():
            tr_df = pd.read_csv(agg_dir / "traces_contraction.csv")
        beats_df = (pd.read_csv(agg_dir / "beats.csv")
                    if (agg_dir / "beats.csv").exists() else None)
        name2well = dict(zip(summ["well_name"], summ["well"]))
        rec = _reconstruct_peak_frames(tr_df, beats_df, name2well)
        added = 0
        for wi, pks in rec.items():
            if wi not in out and pks:
                out[wi] = pks
                added += 1
        if added:
            print(f"  [peaks] reconstructed exact peak frames for {added} well(s) from traces + beats.csv")
    return out


def cmd_aggregate(a=None) -> None:
    import numpy as np
    import pandas as pd

    res_dirs = sorted(MM_DIR.glob("W*-Contr-Results"),
                      key=lambda p: int(re.search(r"W(\d+)", p.name).group(1)))
    if not res_dirs:
        sys.exit(f"No W*-Contr-Results in {MM_DIR} - run `analyze` first.")
    AGG_DIR.mkdir(parents=True, exist_ok=True)

    log_text = ((MM_DIR / "_analyze_log.txt").read_text()
                if (MM_DIR / "_analyze_log.txt").exists() else "")
    peak_frames = _parse_peak_frames(log_text)
    ref_frames = {int(w): int(f) for w, f in re.findall(
        r"Evaluating file:W0*(\d+)[\s\S]*?reference frame: frame (\d+)", log_text)}
    fps = _arg(a, "framerate") or FRAMERATE
    md = load_metadata(_arg(a, "metadata"))

    contr, speed, beat_rows, summ_rows = {}, {}, [], []
    for d in res_dirs:
        w = int(re.search(r"W(\d+)", d.name).group(1))
        nm = well_name(w)
        ct, cv = _read_xy(d / "contraction.txt")
        st, sv = _read_xy(d / "speed-of-contraction.txt")
        if ct is not None:
            contr[nm] = pd.Series(cv, index=np.round(ct, 3))
        if st is not None:
            speed[nm] = pd.Series(sv, index=np.round(st, 3))

        beats = None
        ov = d / "Overview-results.txt"
        if ov.exists() and ov.stat().st_size:
            recs = [ln.split("\t") for ln in ov.read_text().splitlines() if ln.strip()]
            vals = []
            for r in recs:
                try:
                    vals.append([float(x) for x in r[:len(BEAT_COLS)]])
                except ValueError:
                    continue
            vals = [v for v in vals if len(v) == len(BEAT_COLS)]
            if vals:
                beats = pd.DataFrame(vals, columns=BEAT_COLS)
                beats.insert(0, "beat", range(len(beats)))
                beats.insert(0, "well_name", nm)
                beats.insert(0, "well", w)
                beat_rows.append(beats)

        row = {"well": w, "well_name": nm,
               "ref_frame": ref_frames.get(w, np.nan),
               "rec_duration_s": (ct[-1] / 1000) if ct is not None else np.nan,
               "n_beats": 0 if beats is None else len(beats),
               "trace_contraction_amplitude_au":
                   float(np.nanmax(cv) - np.nanmin(cv)) if cv is not None else np.nan}
        if beats is not None and len(beats):
            p2p = beats["peak_to_peak_ms"].iloc[1:].replace(0, np.nan).dropna()
            row["median_peak_to_peak_ms"] = float(p2p.median()) if len(p2p) else np.nan
            row["beat_rate_hz"] = (1000.0 / row["median_peak_to_peak_ms"]
                                   if len(p2p) else np.nan)
            row["beat_rate_bpm"] = (60.0 * row["beat_rate_hz"]
                                    if len(p2p) else np.nan)
            pf = peak_frames.get(w, [])
            if len(pf) >= 2:
                span = (pf[-1] - pf[0]) / fps
                row["beat_rate_bycount_bpm"] = 60 * (len(pf) - 1) / span if span else np.nan
            for c in SUMMARY_METRICS:
                s = beats[c].replace(0, np.nan)
                row[f"mean_{c}"] = float(s.mean())
                row[f"sd_{c}"] = float(s.std())
        summ_rows.append(row)

    def _wide(traces: dict):
        if not traces:
            return pd.DataFrame()
        df = pd.DataFrame(traces).sort_index()
        df.index.name = "time_ms"
        return df.reset_index()

    _wide(contr).to_csv(AGG_DIR / "traces_contraction.csv", index=False)
    _wide(speed).to_csv(AGG_DIR / "traces_speed.csv", index=False)

    beats_df = (pd.concat(beat_rows, ignore_index=True) if beat_rows
                else pd.DataFrame(columns=["well", "well_name", "beat", *BEAT_COLS]))
    summ = pd.DataFrame(summ_rows)

    if md is not None:
        beats_df = beats_df.merge(md, on="well_name", how="left")
        summ = summ.merge(md, on="well_name", how="left")
        cols = ["well", "well_name", "sample", "replicate", "treatment"]
        summ = summ[[c for c in cols if c in summ] +
                    [c for c in summ.columns if c not in cols]]

    beats_df.to_csv(AGG_DIR / "beats.csv", index=False)
    summ.to_csv(AGG_DIR / "summary.csv", index=False)
    if (AGG_DIR / "qc.csv").exists():          # keep the QC annotation across re-aggregates
        _annotate_summary_qc()

    print(f"wrote to {AGG_DIR}:  traces_contraction.csv  traces_speed.csv  beats.csv  summary.csv")
    show = [c for c in ["well_name", "treatment", "n_beats", "beat_rate_bpm",
                        "mean_contraction_amplitude_au", "mean_time_to_peak_ms",
                        "mean_relaxation_time_ms"] if c in summ.columns]
    with pd.option_context("display.width", 200, "display.max_columns", 30):
        print("\n" + summ[show].to_string(index=False,
              float_format=lambda x: f"{x:.2f}"))


# --------------------------------------------------------------------------- #
# stage: plot
# --------------------------------------------------------------------------- #
def _compute_all_grouped_stats(grp, order: list[str], plot_cfg: dict) -> dict[str, dict]:
    """Compute statistics for every available metric in FULL_METRICS."""
    test = str(plot_cfg.get("stat_test") or "anova_tukey")
    out: dict[str, dict] = {}
    for col, _lab in FULL_METRICS:
        if col not in grp.columns:
            continue
        data_by_g = {
            s: grp.loc[grp["sample"] == s, col].dropna().to_numpy(dtype=float)
            for s in order
        }
        out[col] = SU.run_metric_stats(data_by_g, order, test=test)
    return out


def cmd_plot(a=None) -> None:
    import math
    import numpy as np
    import pandas as pd
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_override = _arg(a, "output_dir")
    if out_override:
        apply_config({"output_dir": str(out_override)})

    for f in ("traces_contraction.csv", "summary.csv"):
        if not (AGG_DIR / f).exists():
            sys.exit(f"{AGG_DIR/f} missing - run `aggregate` first.")

    # Resolve plot_cfg (config.json <- optional --preset / plot_cfg override)
    plot_cfg = PS.merge_plot_cfg(PLOT_CFG)
    preset_path = _arg(a, "preset")
    if preset_path:
        plot_cfg = PS.load_preset(Path(preset_path))
    override_pc = _arg(a, "plot_cfg")
    if isinstance(override_pc, dict):
        plot_cfg = PS.merge_plot_cfg(override_pc)

    resolved_font = PS.apply_matplotlib_style(plt, plot_cfg)
    print(f"  [style] font={resolved_font}  dpi={plot_cfg.get('dpi', 300)}  "
          f"stats={SU.STAT_TESTS.get(plot_cfg.get('stat_test', 'anova_tukey'))}")

    pdir = AGG_DIR / "plots"
    pdir.mkdir(parents=True, exist_ok=True)
    for old in (*pdir.glob("*.png"), *pdir.glob("*.pdf")):        # fully regenerated below
        old.unlink()
    indiv_dir = pdir / "individual"
    if indiv_dir.exists():
        for old in (*indiv_dir.glob("*.png"), *indiv_dir.glob("*.pdf")):
            old.unlink()

    summ_all = pd.read_csv(AGG_DIR / "summary.csv")     # every well (for grid layout)
    for c in ("sample", "treatment"):        # NaN -> "" so string ops are safe
        if c in summ_all.columns:
            summ_all[c] = summ_all[c].fillna("").astype(str).str.strip().replace("nan", "")
    name2smp_all = dict(zip(summ_all.well_name, summ_all.get("sample", "")))
    name2well = dict(zip(summ_all.well_name, summ_all.well))

    qc_drop = _load_qc(AGG_DIR) or set()
    summ = summ_all.copy()
    if qc_drop:
        keep = ~summ["well_name"].isin(qc_drop)
        print(f"QC: excluding {int((~keep).sum())} well(s): "
              f"{sorted(summ.loc[~keep, 'well_name'])}")
        summ = summ[keep].reset_index(drop=True)

    tr_contr = pd.read_csv(AGG_DIR / "traces_contraction.csv")
    peak_frames = _load_peak_frames(MM_DIR, AGG_DIR, summ_all, tr=tr_contr)
    fps = _arg(a, "framerate") or FRAMERATE
    has_grp = "treatment" in summ.columns and summ["treatment"].ne("").any()
    name2smp = (dict(zip(summ.well_name, summ["sample"])) if has_grp else {})

    # ---- per-well trace grids : one grid-row per plate row, no spill-over ---
    def trace_grid(csv, ylab, out, mark, preloaded_df=None):
        df = preloaded_df if preloaded_df is not None else pd.read_csv(AGG_DIR / csv)
        if df.empty or "time_ms" not in df:
            return
        cells = []                            # (row letter, col int, column name)
        for c in df.columns:
            if c == "time_ms":
                continue
            m = re.match(r"([A-Za-z]+)(\d+)$", c)
            if m:
                cells.append((m.group(1).upper(), int(m.group(2)), c))
        if not cells:
            return
        row_letters = sorted({r for r, _, _ in cells})
        ncol = max(cn for _, cn, _ in cells)   # widest plate row actually used
        nrow = len(row_letters)
        by_rc = {(r, cn): name for r, cn, name in cells}
        fig, ax = plt.subplots(nrow, ncol, figsize=(2.7 * ncol, 2.0 * nrow),
                               sharex=True, squeeze=False)
        t = df["time_ms"].to_numpy() / 1000.0
        for ri, rl in enumerate(row_letters):
            for ci in range(ncol):
                b = ax[ri][ci]
                name = by_rc.get((rl, ci + 1))
                if name is None:
                    b.axis("off")
                    continue
                failed = name in qc_drop
                b.plot(t, df[name].to_numpy(), lw=0.8,
                       color="#b9b9b9" if failed else "#1f77b4")
                smp = name2smp_all.get(name, "") or ""
                b.set_title(f"{name}{('  ' + smp) if smp else ''}"
                            f"{'  (QC Fail)' if failed else ''}",
                            fontsize=7, color="crimson" if failed else "black")
                b.tick_params(labelsize=6)
                if mark and not failed:
                    for pf in peak_frames.get(int(name2well.get(name, -1)), []):
                        b.axvline(pf / fps, color="crimson", lw=0.5, alpha=0.55)
        fig.supxlabel("Time (s)")
        fig.supylabel(ylab)
        fig.tight_layout()
        _savefig(fig, pdir / out, dpi=140)
        plt.close(fig)
        print(f"  {out}")

    trace_grid("traces_contraction.csv", "Contraction (a.u.)", "contraction_grid.png",
               True, preloaded_df=tr_contr)
    if (AGG_DIR / "traces_speed.csv").exists():
        trace_grid("traces_speed.csv", "Speed of Contraction (a.u.)", "speed_grid.png", False)

    # ---- per-well summary bars  (all MuscleMotion metrics) ----------------
    METR = [(k, v) for k, v in FULL_METRICS if k in summ.columns]
    if METR:
        fig, ax = plt.subplots(len(METR), 1,
                               figsize=(max(6, 0.32 * len(summ)), 1.9 * len(METR)),
                               squeeze=False)
        nb = summ["n_beats"].clip(lower=1) if "n_beats" in summ.columns else None
        for b, (k, lab) in zip(ax[:, 0], METR):
            yerr = None                       # within-well SEM across beats
            if k.startswith("mean_") and nb is not None:
                sdcol = "sd_" + k[len("mean_"):]
                if sdcol in summ.columns:
                    yerr = (summ[sdcol] / np.sqrt(nb)).to_numpy()
            b.bar(summ.well_name, summ[k], color="#4477aa", yerr=yerr, capsize=2,
                  error_kw={"elinewidth": .7, "ecolor": "#333"})
            b.set_ylabel(lab, fontsize=9)
            b.tick_params(axis="x", rotation=90, labelsize=6)
            b.tick_params(axis="y", labelsize=7)
            b.margins(x=0.01)
            PS.style_axes_clean(b, resolved_font, tick_fontsize=7)
        fig.suptitle("Per-Well Summary (Whiskers = Within-Well SEM Across Beats)")
        fig.tight_layout()
        _savefig(fig, pdir / "summary_metrics.png", dpi=160)
        plt.close(fig)
        print("  summary_metrics.png")

    # ---- plate heat-maps  (ALL wells - QC is not applied here) ------------
    PLATE = [(k, v) for k, v in
             [("beat_rate_bpm", "Beat Rate (bpm)"),
              ("mean_contraction_amplitude_au", "Contraction Amplitude (a.u.)"),
              ("mean_time_to_peak_ms", "Time to Peak (ms)"),
              ("n_beats", "Number of Beats")] if k in summ_all.columns]
    if PLATE:
        fail_idx = {int(name2well[w]) - 1 for w in qc_drop if w in name2well}
        fig, ax = plt.subplots(len(PLATE), 1, figsize=(1 + 0.7 * PLATE_COLS,
                               2.4 * len(PLATE)), squeeze=False)
        for b, (k, lab) in zip(ax[:, 0], PLATE):
            grid = np.full((PLATE_ROWS, PLATE_COLS), np.nan)
            for _, r in summ_all.iterrows():
                idx = int(r.well) - 1
                if 0 <= idx < PLATE_ROWS * PLATE_COLS:
                    grid[idx // PLATE_COLS][idx % PLATE_COLS] = r[k]
            im = b.imshow(grid, cmap="viridis")
            b.set_xticks(range(PLATE_COLS), [f"{c+1:02d}" for c in range(PLATE_COLS)], fontsize=7)
            b.set_yticks(range(PLATE_ROWS), [chr(ord('A') + i) for i in range(PLATE_ROWS)], fontsize=7)
            b.set_title(lab, fontsize=10)
            for idx in range(PLATE_ROWS * PLATE_COLS):
                v = grid[idx // PLATE_COLS][idx % PLATE_COLS]
                if not np.isnan(v):
                    b.text(idx % PLATE_COLS, idx // PLATE_COLS, f"{v:.0f}",
                           ha="center", va="center", fontsize=6,
                           color="crimson" if idx in fail_idx else "w",
                           fontweight="bold" if idx in fail_idx else "normal")
            fig.colorbar(im, ax=b, shrink=0.8)
        ttl = "Plate View - All Wells (Row-Major)"
        if fail_idx:
            ttl += "; Red = QC-Failed"
        fig.suptitle(ttl)
        fig.tight_layout()
        _savefig(fig, pdir / "plate_view.png", dpi=180)
        plt.close(fig)
        print("  plate_view.png")

    # ---- grouped-by-treatment figures + statistics ----------------------
    if has_grp:
        _grouped_plots(summ, name2smp, peak_frames, fps, plt, np, pd, pdir,
                       plot_cfg=plot_cfg, resolved_font=resolved_font, tr=tr_contr)

    print(f"\nfigures in {pdir}")


def _sem(series) -> float:
    """Standard error of the mean;  0 when n < 2."""
    import numpy as np
    s = series.dropna()
    return float(s.std(ddof=1) / np.sqrt(len(s))) if len(s) > 1 else 0.0


def _beat_average(y, peak_idx, fps, pre_s=0.60, post_s=1.40, n=200,
                  baseline_align: bool = False):
    """Average the contraction waveform across beats, aligned on peak frames.

    Handles variable-length wells (trailing NaNs in wide traces_contraction.csv)
    and gracefully falls back to NaN-padded averaging if every beat is near an edge.
    """
    import numpy as np

    y = np.asarray(y, dtype=float)
    fin = np.where(np.isfinite(y))[0]
    if len(fin) == 0 or not peak_idx:
        return None, None
    y = y[: int(fin[-1]) + 1]
    L = len(y)
    pre, post = max(1, int(round(pre_s * fps))), max(1, int(round(post_s * fps)))
    win_len = pre + post
    if win_len < 3:
        return None, None

    t_grid = np.linspace(-pre_s, post_s, n)
    raw_idx = np.linspace(0, win_len - 1, n)

    # Pass 1: clean, full-window beats (no clipping, no NaNs)
    segs = []
    for p in peak_idx:
        p = int(p)
        lo, hi = p - pre, p + post
        if lo < 0 or hi > L:
            continue
        seg = y[lo:hi]
        if not np.all(np.isfinite(seg)):
            continue
        if baseline_align:
            seg = seg - float(np.nanmin(seg))
        segs.append(np.interp(raw_idx, np.arange(win_len), seg))

    if segs:
        return t_grid, np.mean(segs, axis=0)

    # Pass 2: edge-tolerant NaN-padded average so slow-beating wells aren't dropped
    padded = []
    for p in peak_idx:
        p = int(p)
        if p < 0 or p >= L or not np.isfinite(y[p]):
            continue
        buf = np.full(win_len, np.nan, dtype=float)
        src_lo = max(0, p - pre)
        src_hi = min(L, p + post)
        dst_lo = src_lo - (p - pre)
        dst_hi = dst_lo + (src_hi - src_lo)
        buf[dst_lo:dst_hi] = y[src_lo:src_hi]
        if np.sum(np.isfinite(buf)) >= max(3, int(0.4 * win_len)):
            if baseline_align:
                buf = buf - float(np.nanmin(buf))
            # Interpolate onto output grid using finite mask
            valid = np.isfinite(buf)
            xp = np.arange(win_len)[valid]
            yp = buf[valid]
            interp_seg = np.interp(raw_idx, xp, yp, left=np.nan, right=np.nan)
            padded.append(interp_seg)

    if not padded:
        return None, None
    arr = np.vstack(padded)
    with np.errstate(all="ignore"):
        mean_wave = np.nanmean(arr, axis=0)
    if not np.any(np.isfinite(mean_wave)):
        return None, None
    return t_grid, mean_wave


def _draw_metric_bar_panel(
    ax,
    grp,
    order: list[str],
    styles: dict[str, dict],
    col: str,
    label: str,
    plot_cfg: dict,
    resolved_font: str,
    annots: list[dict],
    *,
    is_individual: bool = False,
) -> None:
    """Draw a publication-style bar + SEM + replicate dots + stat brackets panel."""
    import numpy as np

    rng = np.random.default_rng(42)
    x = np.arange(len(order))
    means = []
    sems = []
    colors = []
    y_data_max = 0.0
    y_data_min = 0.0

    for s in order:
        vals = grp.loc[grp["sample"] == s, col].dropna().to_numpy(dtype=float)
        m = float(np.mean(vals)) if len(vals) else np.nan
        se = float(np.std(vals, ddof=1) / np.sqrt(len(vals))) if len(vals) > 1 else 0.0
        means.append(m)
        sems.append(se)
        colors.append(styles[s]["color"])
        if len(vals):
            y_data_max = max(y_data_max, float(np.nanmax(vals)), (m + se) if np.isfinite(m) else 0.0)
            y_data_min = min(y_data_min, float(np.nanmin(vals)))

    bar_alpha = float(plot_cfg.get("bar_alpha", 0.92))
    bar_edge = str(plot_cfg.get("bar_edgecolor", "#222222"))
    dot_size = float(plot_cfg.get("dot_size", 20.0)) * (1.2 if is_individual else 0.85)
    dot_color = str(plot_cfg.get("dot_color", "#222222"))
    dot_alpha = float(plot_cfg.get("dot_alpha", 0.78))

    title_fs = float(plot_cfg.get("title_fontsize", 11.0)) * (1.05 if is_individual else 0.96)
    axis_fs = float(plot_cfg.get("axis_fontsize", 10.0))
    tick_fs = float(plot_cfg.get("tick_fontsize", 9.0)) * (1.0 if is_individual else 0.88)
    stat_fs = float(plot_cfg.get("stat_fontsize", 8.5)) * (1.0 if is_individual else 0.88)

    # Auto-scale x-label font slightly on slim portrait panels so 2-line labels never touch
    max_lbl_len = max(
        (max(len(str(styles[s].get("line1", ""))), len(str(styles[s].get("line2", "")))) for s in order),
        default=8,
    )
    fig_w_per_group = (ax.figure.get_figwidth() / max(1, len(order))) if is_individual else (
        (ax.figure.get_figwidth() / max(1, ax.get_subplotspec().get_gridspec().ncols)) / max(1, len(order))
    )
    est_chars_width_in = max_lbl_len * (tick_fs / 72.0) * 0.56
    if est_chars_width_in > fig_w_per_group * 0.72:
        x_tick_fs = max(6.5, tick_fs * (fig_w_per_group * 0.72 / est_chars_width_in))
    else:
        x_tick_fs = tick_fs

    ax.bar(
        x, means,
        width=0.66,
        yerr=sems,
        capsize=3.5 if is_individual else 2.8,
        color=colors,
        alpha=bar_alpha,
        edgecolor=bar_edge,
        linewidth=0.95,
        error_kw={"elinewidth": 1.0, "ecolor": "#222222", "capthick": 1.0},
        zorder=2,
    )

    for xi, s in enumerate(order):
        y = grp.loc[grp["sample"] == s, col].dropna().to_numpy(dtype=float)
        if len(y):
            jitter = rng.uniform(-0.14, 0.14, len(y))
            ax.scatter(
                np.full(len(y), xi, dtype=float) + jitter,
                y,
                s=dot_size,
                color=dot_color,
                alpha=dot_alpha,
                edgecolors="none",
                zorder=3,
            )

    ax.set_xlim(-0.56, len(order) - 0.44)
    y_lo = min(0.0, y_data_min * 1.08)
    y_hi = max(y_data_max * 1.12, 1.0)
    ax.set_ylim(y_lo, y_hi)

    PS.style_axes_clean(ax, resolved_font, tick_fontsize=tick_fs)
    PS.draw_group_xticks(ax, order, styles, font_family=resolved_font, fontsize=x_tick_fs)

    fp_reg = PS.resolve_font_props(resolved_font, italic=False, size=stat_fs)
    if annots:
        SU.draw_stat_brackets(
            ax,
            annots,
            data_top=y_data_max,
            data_bottom=y_lo,
            font_props=fp_reg,
            fontsize=stat_fs,
            line_width=0.95 if is_individual else 0.8,
            color="#222222",
        )

    fp_title = PS.resolve_font_props(resolved_font, italic=False, size=title_fs)
    fp_axis = PS.resolve_font_props(resolved_font, italic=False, size=axis_fs)
    if is_individual:
        ax.set_ylabel(label, fontproperties=fp_axis, labelpad=6, color="#111111")
        if plot_cfg.get("individual_show_title", True):
            # Clean title without redundant unit suffix in parentheses
            clean_title = re.sub(r"\s*\([^)]*\)\s*$", "", label).strip() or label
            ax.set_title(clean_title, fontproperties=fp_title, pad=10, color="#111111")
    else:
        ax.set_title(label, fontproperties=fp_title, pad=8, color="#111111")


def _grouped_plots(summ, name2smp, peak_frames, fps, plt, np, pd, pdir,
                   *, plot_cfg: dict | None = None, resolved_font: str = "Helvetica",
                   tr=None) -> None:
    import math

    plot_cfg = PS.merge_plot_cfg(plot_cfg or PLOT_CFG)
    grp = summ[summ["sample"].astype(str).str.strip().ne("")].copy()
    if grp.empty:
        return

    raw_samples = list(dict.fromkeys(grp["sample"]))
    order, styles = PS.resolve_groups_for_data(raw_samples, plot_cfg)
    if not order:
        return

    # Resolve pairwise comparison list (user-selected or automatic smart 2x2)
    raw_pairs = plot_cfg.get("stat_pairs") or []
    selected_pairs = [
        (str(p[0]), str(p[1])) for p in raw_pairs
        if isinstance(p, (list, tuple)) and len(p) == 2 and p[0] in styles and p[1] in styles
    ]
    if not selected_pairs:
        selected_pairs = SU.suggest_meaningful_pairs(order)

    p_threshold = float(plot_cfg.get("stat_p_threshold", 0.15))
    p_format = str(plot_cfg.get("stat_p_format", "p_3sf"))
    ns_mode = str(plot_cfg.get("stat_ns_mode", "hide"))
    overrides_all = plot_cfg.get("stat_overrides") or {}
    stat_test = str(plot_cfg.get("stat_test", "anova_tukey"))

    METR = [(k, v) for k, v in FULL_METRICS if k in grp.columns]
    all_stats = _compute_all_grouped_stats(grp, order, plot_cfg)

    # ---- Export full statistics tables (stats_summary.csv & stats_pairwise.csv) ----
    sum_rows = []
    pw_rows = []
    annots_by_metric: dict[str, list[dict]] = {}

    for col, lab in METR:
        st_res = all_stats.get(col, {})
        annots = SU.resolve_plot_annotations(
            st_res,
            order,
            selected_pairs=selected_pairs,
            p_threshold=p_threshold,
            p_format=p_format,
            ns_mode=ns_mode,
            metric_overrides=overrides_all.get(col, {}),
        )
        annots_by_metric[col] = annots
        shown_map = {(a["group1"], a["group2"]): a["label"] for a in annots}

        for s in order:
            vals = grp.loc[grp["sample"] == s, col].dropna().to_numpy(dtype=float)
            q25, q75 = (np.percentile(vals, [25, 75]) if len(vals) else (np.nan, np.nan))
            sum_rows.append({
                "metric": col,
                "metric_label": lab,
                "group_raw": s,
                "group_label": PS.plain_group_label(styles[s]),
                "n": int(len(vals)),
                "mean": float(np.mean(vals)) if len(vals) else np.nan,
                "sd": float(np.std(vals, ddof=1)) if len(vals) > 1 else np.nan,
                "sem": float(np.std(vals, ddof=1) / np.sqrt(len(vals))) if len(vals) > 1 else np.nan,
                "median": float(np.median(vals)) if len(vals) else np.nan,
                "iqr": float(q75 - q25) if len(vals) else np.nan,
                "omnibus_test": st_res.get("omnibus_name", ""),
                "omnibus_stat": st_res.get("omnibus_stat", np.nan),
                "omnibus_p": st_res.get("omnibus_p", np.nan),
                "omnibus_p_3sf": SU.format_3sf(st_res.get("omnibus_p", np.nan)),
            })

        for (g1, g2), rec in st_res.get("pairwise", {}).items():
            sh_lbl = shown_map.get((g1, g2)) or shown_map.get((g2, g1)) or ""
            pw_rows.append({
                "metric": col,
                "metric_label": lab,
                "test": st_res.get("test_label", ""),
                "group1_raw": g1,
                "group2_raw": g2,
                "group1_label": PS.plain_group_label(styles[g1]),
                "group2_label": PS.plain_group_label(styles[g2]),
                "n1": rec["n1"],
                "n2": rec["n2"],
                "mean_diff": rec["mean_diff"],
                "p_value": rec["p_value"],
                "p_3sf": rec["p_3sf"],
                "significant_0.05": bool(np.isfinite(rec["p_value"]) and rec["p_value"] < 0.05),
                "shown_in_plot": bool(sh_lbl),
                "shown_label": sh_lbl,
            })

    if sum_rows:
        pd.DataFrame(sum_rows).to_csv(AGG_DIR / "stats_summary.csv", index=False)
        print("  stats_summary.csv")
    if pw_rows:
        pd.DataFrame(pw_rows).to_csv(AGG_DIR / "stats_pairwise.csv", index=False)
        print("  stats_pairwise.csv")

    # ---- 1. Overview multi-panel grouped_metrics.png / .pdf -------------
    if METR:
        ncol = min(4, len(METR))
        nrow = math.ceil(len(METR) / ncol)
        base_w = float(plot_cfg.get("bar_fig_width", 3.8))
        base_h = float(plot_cfg.get("bar_fig_height", 5.2))
        panel_w = max(base_w * 0.94, 0.90 * len(order))
        panel_h = base_h * 0.93
        fig, ax = plt.subplots(
            nrow, ncol,
            figsize=(panel_w * ncol, panel_h * nrow),
            squeeze=False,
        )
        for i, (col, lab) in enumerate(METR):
            b = ax[i // ncol][i % ncol]
            _draw_metric_bar_panel(
                b, grp, order, styles, col, lab,
                plot_cfg, resolved_font, annots_by_metric.get(col, []),
                is_individual=False,
            )
        for j in range(len(METR), nrow * ncol):
            ax[j // ncol][j % ncol].axis("off")

        test_note = f"  |  {SU.STAT_TESTS.get(stat_test, stat_test)}" if stat_test != "none" else ""
        fp_sup = PS.resolve_font_props(resolved_font, italic=False,
                                       size=float(plot_cfg.get("title_fontsize", 11.0)) + 2.0)
        fig.suptitle(
            f"Grouped Contractility Metrics (Bar = Mean ± SEM, Dots = Replicates){test_note}",
            fontproperties=fp_sup,
            y=0.995,
        )
        fig.tight_layout(rect=[0, 0.015, 1, 0.975], h_pad=1.8, w_pad=0.85)
        _savefig(fig, pdir / "grouped_metrics.png")
        plt.close(fig)
        print("  grouped_metrics.png")

        # ---- 2. Individual publication graphs (plots/individual/) -------
        if plot_cfg.get("show_individual_plots", True):
            indiv_dir = pdir / "individual"
            indiv_dir.mkdir(parents=True, exist_ok=True)
            ind_w = max(base_w, 0.95 * len(order))
            ind_h = base_h
            for col, lab in METR:
                fig, b = plt.subplots(figsize=(ind_w, ind_h))
                _draw_metric_bar_panel(
                    b, grp, order, styles, col, lab,
                    plot_cfg, resolved_font, annots_by_metric.get(col, []),
                    is_individual=True,
                )
                fig.tight_layout()
                _savefig(fig, indiv_dir / f"{col}.png")
                plt.close(fig)
            print(f"  individual/{len(METR)} metric figures (.png + .pdf)")

    # ---- 3. Beat-averaged contraction waveforms -------------------------
    if tr is None:
        tr = pd.read_csv(AGG_DIR / "traces_contraction.csv")
    if tr is not None and not tr.empty and "time_ms" in tr:
        w2well = dict(zip(summ.well_name, summ.well))
        pre_s = float(plot_cfg.get("trace_pre_s", 0.90))
        post_s = float(plot_cfg.get("trace_post_s", 1.50))
        b_align = bool(plot_cfg.get("trace_baseline_align", False))
        title_fs = float(plot_cfg.get("title_fontsize", 11.0))
        axis_fs = float(plot_cfg.get("axis_fontsize", 10.0))
        tick_fs = float(plot_cfg.get("tick_fontsize", 9.0))
        fp_title = PS.resolve_font_props(resolved_font, italic=False, size=title_fs)
        fp_axis = PS.resolve_font_props(resolved_font, italic=False, size=axis_fs)

        waves_by_s: dict[str, tuple[Any, Any]] = {}
        for s in order:
            cols = [wn for wn in tr.columns
                    if wn != "time_ms" and name2smp.get(wn, "") == s]
            ww = []
            tt_ref = None
            for wn in cols:
                pk = peak_frames.get(int(w2well.get(wn, -1)), [])
                tt, wv = _beat_average(
                    tr[wn].to_numpy(dtype=float), pk, fps,
                    pre_s=pre_s, post_s=post_s, baseline_align=b_align,
                )
                if wv is not None:
                    tt_ref = tt
                    ww.append(wv)
            if ww and tt_ref is not None:
                waves_by_s[s] = (tt_ref, np.array(ww))

        if not waves_by_s:
            print("  WARNING: no beat-averaged waveforms could be computed (check beats.csv / peaks).")
            return

        # 3a. grouped_traces.png/.pdf (thin = individual wells, thick = group mean)
        fig, b = plt.subplots(figsize=(8.0, 4.8))
        for s in order:
            if s not in waves_by_s:
                continue
            tt, W = waves_by_s[s]
            col_hex = styles[s]["color"]
            for wv in W:
                b.plot(tt, wv, color=col_hex, lw=0.65, alpha=0.28)
            with np.errstate(all="ignore"):
                mean_w = np.nanmean(W, axis=0)
            leg_lbl = f"{PS.mathtext_group_label(styles[s], single_line=True)} (n = {len(W)})"
            b.plot(tt, mean_w, color=col_hex, lw=2.5, label=leg_lbl, zorder=4)
        b.axvline(0, color="0.55", lw=0.8, ls="--", zorder=1)
        PS.style_axes_clean(b, resolved_font, tick_fontsize=tick_fs)
        b.set_xlabel("Time Relative to Peak (s)", fontproperties=fp_axis, labelpad=6)
        b.set_ylabel("Contraction (a.u.)", fontproperties=fp_axis, labelpad=6)
        b.set_title("Beat-Averaged Contraction Waveform (Thin = Well, Thick = Sample Mean)",
                    fontproperties=fp_title, pad=10)
        b.legend(fontsize=max(8.0, tick_fs - 0.5), frameon=False, loc="best")
        fig.tight_layout()
        _savefig(fig, pdir / "grouped_traces.png")
        if plot_cfg.get("show_individual_plots", True):
            _savefig(fig, pdir / "individual" / "grouped_traces.png")
        plt.close(fig)
        print("  grouped_traces.png")

        # 3b. grouped_traces_sem.png/.pdf (publication clean Mean ± SEM overlay)
        fig, b = plt.subplots(figsize=(7.6, 4.6))
        for s in order:
            if s not in waves_by_s:
                continue
            tt, W = waves_by_s[s]
            col_hex = styles[s]["color"]
            with np.errstate(all="ignore"):
                m = np.nanmean(W, axis=0)
                cnt = np.sum(np.isfinite(W), axis=0)
                se = np.where(cnt > 1, np.nanstd(W, axis=0, ddof=1) / np.sqrt(np.maximum(cnt, 1)), 0.0)
            leg_lbl = f"{PS.mathtext_group_label(styles[s], single_line=True)} (n = {len(W)})"
            b.fill_between(tt, m - se, m + se, color=col_hex, alpha=0.22, lw=0)
            b.plot(tt, m, color=col_hex, lw=2.4, label=leg_lbl, zorder=4)
        b.axvline(0, color="0.55", lw=0.8, ls="--", zorder=1)
        PS.style_axes_clean(b, resolved_font, tick_fontsize=tick_fs)
        b.set_xlabel("Time Relative to Peak (s)", fontproperties=fp_axis, labelpad=6)
        b.set_ylabel("Contraction (a.u.)", fontproperties=fp_axis, labelpad=6)
        b.set_title("Averaged Contraction Profile (Mean ± SEM)", fontproperties=fp_title, pad=10)
        b.legend(fontsize=max(8.0, tick_fs - 0.5), frameon=False, loc="best")
        fig.tight_layout()
        _savefig(fig, pdir / "grouped_traces_sem.png")
        if plot_cfg.get("show_individual_plots", True):
            _savefig(fig, pdir / "individual" / "grouped_traces_sem.png")
        plt.close(fig)
        print("  grouped_traces_sem.png")

        # 3c. grouped_traces_measures.png/.pdf (per-sample mean ± SEM + MuscleMotion timing)
        ordered_waves = [(s, waves_by_s[s]) for s in order if s in waves_by_s]
        ns = len(ordered_waves)
        ncol = min(4, ns)
        nrow = math.ceil(ns / ncol)
        fig, ax = plt.subplots(nrow, ncol, figsize=(3.9 * ncol, 3.2 * nrow),
                               squeeze=False, sharex=True, sharey=True)
        for i, (s, (tt, W)) in enumerate(ordered_waves):
            b = ax[i // ncol][i % ncol]
            col_hex = styles[s]["color"]
            with np.errstate(all="ignore"):
                m = np.nanmean(W, axis=0)
                cnt = np.sum(np.isfinite(W), axis=0)
                se = np.where(cnt > 1, np.nanstd(W, axis=0, ddof=1) / np.sqrt(np.maximum(cnt, 1)), 0.0)
            b.fill_between(tt, m - se, m + se, color=col_hex, alpha=0.35, lw=0)
            b.plot(tt, m, color=col_hex, lw=2.2)
            base, peak = float(np.nanmin(m)), float(np.nanmax(m))
            amp = (peak - base) or 1.0
            row = grp.loc[grp["sample"] == s]
            ttp = row["mean_time_to_peak_ms"].mean() / 1000.0 if "mean_time_to_peak_ms" in row else np.nan
            rt = row["mean_relaxation_time_ms"].mean() / 1000.0 if "mean_relaxation_time_ms" in row else np.nan
            b.axvline(0, color="0.6", lw=0.7, ls="--")
            y_lo_all, y_hi_all = b.get_ylim()
            if np.isfinite(ttp) and -ttp >= tt[0]:
                b.axvline(-ttp, color="#2ca02c", lw=1.0, ls=":")
                b.annotate(f"TTP {ttp*1000:.0f} ms", (-ttp, peak),
                           xytext=(3, 4), textcoords="offset points",
                           fontsize=7.2, color="#2ca02c", ha="left", va="bottom")
            if np.isfinite(rt) and rt <= tt[-1]:
                b.axvline(rt, color="#9467bd", lw=1.0, ls=":")
                b.annotate(f"RT {rt*1000:.0f} ms", (rt, peak),
                           xytext=(-3, 4), textcoords="offset points",
                           fontsize=7.2, color="#9467bd", ha="right", va="bottom")
            for frac, col_l, lab_l in ((0.50, "#d62728", "TD50"), (0.90, "#ff7f0e", "TD90")):
                dcol = f"mean_td{int(frac*100)}_ms"
                if dcol in row:
                    w_sec = row[dcol].mean() / 1000.0
                    if np.isfinite(w_sec):
                        lvl = base + (1.0 - frac) * amp
                        x_l = max(float(tt[0]), -w_sec / 2.0)
                        x_r = min(float(tt[-1]), w_sec / 2.0)
                        b.plot([x_l, x_r], [lvl, lvl], color=col_l, lw=1.6)
                        b.annotate(f"{lab_l} {w_sec*1000:.0f} ms", (0.0, lvl),
                                   xytext=(0, 3), textcoords="offset points",
                                   fontsize=7.2, color=col_l, ha="center", va="bottom")
            b.set_xlim(float(tt[0]), float(tt[-1]))
            PS.style_axes_clean(b, resolved_font, tick_fontsize=max(7.5, tick_fs - 1.0))
            b.set_title(PS.mathtext_group_label(styles[s], single_line=False),
                        fontsize=max(9.0, title_fs - 0.5), pad=6)
        for j in range(ns, nrow * ncol):
            ax[j // ncol][j % ncol].axis("off")
        fig.supxlabel("Time Relative to Peak (s)", fontproperties=fp_axis)
        fig.supylabel("Contraction (a.u.)", fontproperties=fp_axis)
        fig.suptitle(
            "Per-Sample Mean Waveform (Band = SEM Across Wells) with MuscleMotion Timing Measures",
            fontproperties=fp_title,
        )
        fig.tight_layout()
        _savefig(fig, pdir / "grouped_traces_measures.png")
        plt.close(fig)
        print("  grouped_traces_measures.png")


# --------------------------------------------------------------------------- #
# stage: combine   (pool summary.csv across plate runs -> comparison plots)
# --------------------------------------------------------------------------- #
COMBINE_METRICS = FULL_METRICS      # same full MuscleMotion set as the single-plate bars


def _resolve_run(folder: Path) -> tuple[Path, Path]:
    """Accept a run output dir or its aggregated/ subdir -> (run_dir, agg_dir)."""
    folder = Path(folder)
    if (folder / "aggregated" / "summary.csv").exists():
        return folder, folder / "aggregated"
    if folder.name == "aggregated" and (folder / "summary.csv").exists():
        return folder.parent, folder
    return folder, folder                       # summary.csv sits directly in folder


def cmd_combine(a=None) -> None:
    import numpy as np
    import pandas as pd
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    raw = _arg(a, "inputs") or [s for s in _arg(a, "inputs_raw", [])]
    specs: list[tuple[Path, str]] = []
    for item in raw:
        if isinstance(item, (list, tuple)):
            folder, label = str(item[0]), (str(item[1]) if len(item) > 1 else "")
        else:
            folder, _, label = str(item).partition("|")
        folder = folder.strip()
        if not folder:
            continue
        specs.append((Path(folder), label.strip() or Path(folder).name))
    if len(specs) < 2:
        sys.exit("combine: need at least two inputs  (FOLDER|LABEL)")

    out = Path(_arg(a, "out") or (APP_DIR / "combined"))
    (out / "plots").mkdir(parents=True, exist_ok=True)
    fps = _arg(a, "framerate") or FRAMERATE

    srows, brows, traces, peaks = [], [], {}, {}
    for folder, label in specs:
        run_dir, agg = _resolve_run(folder)
        sp = agg / "summary.csv"
        if not sp.exists():
            print(f"  !! {label}: no summary.csv under {folder}  - skipped")
            continue
        s = pd.read_csv(sp)
        drop = _load_qc(agg) or set()
        if drop:
            s = s[~s["well_name"].isin(drop)]
        s.insert(0, "condition", label)
        s.insert(1, "source", run_dir.name)
        srows.append(s)
        if (agg / "beats.csv").exists():
            b = pd.read_csv(agg / "beats.csv")
            if drop:
                b = b[~b["well_name"].isin(drop)]
            b.insert(0, "condition", label)
            brows.append(b)
        if (agg / "traces_contraction.csv").exists():
            tr = pd.read_csv(agg / "traces_contraction.csv")
            traces[label] = tr[[c for c in tr.columns if c not in drop]]
        peaks[label] = _load_peak_frames(run_dir / "mm_results", agg, s, tr=traces.get(label))
        print(f"  {label:12s} {len(s):3d} wells  <-  {agg}"
              + (f"   (QC dropped {len(drop)})" if drop else ""))

    if not srows:
        sys.exit("combine: found no summary.csv files")
    combined = pd.concat(srows, ignore_index=True)
    front = [c for c in ("condition", "source", "well", "well_name",
                         "sample", "replicate", "treatment") if c in combined.columns]
    combined = combined[front + [c for c in combined.columns if c not in front]]
    combined.to_csv(out / "combined_summary.csv", index=False)
    if brows:
        pd.concat(brows, ignore_index=True).to_csv(out / "combined_beats.csv", index=False)

    _combined_plots(combined, traces, peaks, out / "plots", fps, plt, np, pd)
    print(f"\nwrote {out / 'combined_summary.csv'}"
          + (f"\n      {out / 'combined_beats.csv'}" if brows else "")
          + f"\nfigures in {out / 'plots'}")


def _combined_plots(df, traces, peaks, pdir, fps, plt, np, pd) -> None:
    import math
    PS.apply_matplotlib_style(plt, PLOT_CFG)
    for old in (*pdir.glob("*.png"), *pdir.glob("*.pdf")):
        old.unlink()
    for c in ("sample", "treatment", "condition"):     # NaN -> "" for string ops
        if c in df.columns:
            df[c] = df[c].fillna("").astype(str).str.strip().replace("nan", "")
    conds = list(dict.fromkeys(df["condition"]))
    cmap = plt.get_cmap("tab10")
    metrics = [(k, v) for k, v in COMBINE_METRICS if k in df.columns]
    has_s = ("sample" in df.columns
             and df["sample"].astype(str).str.strip().ne("").any())
    samples = (list(dict.fromkeys(
        df.loc[df["sample"].astype(str).str.strip().ne(""), "sample"]))
        if has_s else [])
    ncol = 4
    nrow = math.ceil(len(metrics) / ncol)

    # 1 - grouped bars:  x = sample, one bar per condition  (or x = condition)
    fig, ax = plt.subplots(nrow, ncol, figsize=(4.7 * ncol, 3.5 * nrow), squeeze=False)
    for i, (k, lab) in enumerate(metrics):
        b = ax[i // ncol][i % ncol]
        if has_s:
            x = np.arange(len(samples))
            w = 0.8 / max(1, len(conds))
            for j, c in enumerate(conds):
                off = (j - (len(conds) - 1) / 2) * w
                vals = [df[(df["sample"] == s) & (df.condition == c)][k].dropna()
                        for s in samples]
                b.bar(x + off, [v.mean() for v in vals], w,
                      yerr=[_sem(v) for v in vals], capsize=2, color=cmap(j),
                      edgecolor="#333", linewidth=.4, label=c)
                for xi, v in enumerate(vals):
                    b.scatter(np.full(len(v), x[xi] + off)
                              + np.random.uniform(-w * .18, w * .18, len(v)),
                              v, s=11, color="#222", zorder=3)
            b.set_xticks(x)
            b.set_xticklabels(samples, rotation=30, ha="right", fontsize=8)
        else:
            for j, c in enumerate(conds):
                v = df[df.condition == c][k].dropna()
                b.bar(j, v.mean(), .6, yerr=_sem(v), capsize=3, color=cmap(j))
                b.scatter(np.full(len(v), j) + np.random.uniform(-.1, .1, len(v)),
                          v, s=13, color="#222", zorder=3)
            b.set_xticks(range(len(conds)))
            b.set_xticklabels(conds, rotation=20, ha="right", fontsize=8)
        b.set_title(lab, fontsize=10)
        b.tick_params(axis="y", labelsize=8)
        if i == 0 and has_s:
            b.legend(fontsize=8)
    for j in range(len(metrics), nrow * ncol):
        ax[j // ncol][j % ncol].axis("off")
    fig.suptitle("Combined Comparison (Bar = Mean ± SEM, Dots = Wells)")
    fig.tight_layout()
    _savefig(fig, pdir / "combined_metrics.png")
    plt.close(fig)
    print("  combined_metrics.png")

    # 2 - interaction: per sample, condition means connected
    if has_s and len(conds) >= 2:
        fig, ax = plt.subplots(nrow, ncol, figsize=(4.4 * ncol, 3.2 * nrow), squeeze=False)
        xs = np.arange(len(conds))
        for i, (k, lab) in enumerate(metrics):
            b = ax[i // ncol][i % ncol]
            for si, s in enumerate(samples):
                sub = [df[(df["sample"] == s) & (df.condition == c)][k] for c in conds]
                m = [v.mean() for v in sub]
                e = [_sem(v) for v in sub]
                b.errorbar(xs, m, yerr=e, fmt="-o", color=cmap(si % 10),
                           lw=1.5, ms=5, capsize=3, label=s)
            b.set_xticks(xs)
            b.set_xticklabels(conds, fontsize=8)
            b.set_title(lab, fontsize=10)
            b.tick_params(axis="y", labelsize=8)
            if i == 0:
                b.legend(fontsize=7, ncol=2)
        for j in range(len(metrics), nrow * ncol):
            ax[j // ncol][j % ncol].axis("off")
        fig.suptitle("Condition Effect per Sample (Mean ± SEM)")
        fig.tight_layout()
        _savefig(fig, pdir / "combined_interaction.png")
        plt.close(fig)
        print("  combined_interaction.png")

    # 3 - beat-averaged contraction waveform per condition
    if traces:
        fig, b = plt.subplots(figsize=(8, 4.6))
        drew = False
        pre_s = float(PLOT_CFG.get("trace_pre_s", 0.60))
        post_s = float(PLOT_CFG.get("trace_post_s", 1.40))
        for j, c in enumerate(conds):
            tr = traces.get(c)
            if tr is None or "time_ms" not in tr:
                continue
            sub = df[df.condition == c]
            w2i = dict(zip(sub.well_name, sub.well)) if "well" in sub.columns else {}
            waves, tt = [], None
            for wn in [x for x in tr.columns if x != "time_ms"]:
                pk = peaks.get(c, {}).get(int(w2i.get(wn, -1)), [])
                tt, wv = _beat_average(tr[wn].to_numpy(dtype=float), pk, fps,
                                       pre_s=pre_s, post_s=post_s)
                if wv is not None:
                    b.plot(tt, wv, color=cmap(j), lw=.5, alpha=.22)
                    waves.append(wv)
            if waves:
                with np.errstate(all="ignore"):
                    b.plot(tt, np.nanmean(waves, axis=0), color=cmap(j), lw=2.6,
                           label=f"{c} (n = {len(waves)})")
                drew = True
        if drew:
            b.axvline(0, color="0.6", lw=.7, ls="--")
            b.set_xlabel("Time Relative to Peak (s)")
            b.set_ylabel("Contraction (a.u.)")
            b.set_title("Beat-Averaged Contraction Waveform per Condition")
            b.legend(fontsize=9, frameon=False)
            fig.tight_layout()
            _savefig(fig, pdir / "combined_traces.png")
            print("  combined_traces.png")
        plt.close(fig)


# --------------------------------------------------------------------------- #
def cmd_all(a=None) -> None:
    _reset_cancel()
    for fn in (cmd_convert, cmd_analyze, cmd_aggregate, cmd_plot):
        if _CANCELLED:
            print("cancelled.")
            return
        fn(a)


# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("info", help="summarise config + dataset").set_defaults(func=cmd_info)

    def common(sp):
        sp.add_argument("--wells", default="all", help="'all' | '1-24' | '1,5,9'")
        sp.add_argument("--framerate", type=int, default=None)
        sp.add_argument("--overwrite", action="store_true")

    sp = sub.add_parser("convert", help=".tif -> .avi")
    common(sp)
    sp.add_argument("--field", default=None)
    sp.add_argument("--compression", default=None, choices=["PNG", "JPEG", "None"])
    sp.set_defaults(func=cmd_convert)

    sp = sub.add_parser("analyze", help="Fiji headless MuscleMotion")
    common(sp)
    sp.add_argument("--speed-window", type=int, default=None, dest="speed_window")
    sp.add_argument("--snr", type=int, choices=[0, 1], default=None)
    sp.add_argument("--auto-ref", type=int, choices=[0, 1], default=None, dest="auto_ref")
    sp.add_argument("--transient", type=int, choices=[0, 1], default=None)
    sp.add_argument("--regen-macro", action="store_true", dest="regen_macro")
    sp.set_defaults(func=cmd_analyze)

    sp = sub.add_parser("aggregate", help="MuscleMotion .txt -> CSVs")
    sp.add_argument("--framerate", type=int, default=None)
    sp.add_argument("--metadata", default=None, help="treatment CSV (default metadata.csv)")
    sp.set_defaults(func=cmd_aggregate)

    sp = sub.add_parser("qc", help="flag outlier / non-beating wells -> aggregated/qc.csv")
    sp.add_argument("--min-beats", type=int, default=None, dest="min_beats")
    sp.add_argument("--rr-cv-max", type=float, default=None, dest="rr_cv_max")
    sp.add_argument("--outlier", choices=["none", "iqr", "mad", "sd"], default=None)
    sp.add_argument("--outlier-k", type=float, default=None, dest="outlier_k")
    sp.add_argument("--exclude", default=None, help="always-drop wells, e.g. A11,B03")
    sp.add_argument("--min-amplitude", type=float, default=None, dest="min_amplitude",
                    help="drop wells with mean contraction amplitude below this a.u. (0 = off)")
    sp.add_argument("--metric-cv-max", type=float, default=None, dest="metric_cv_max",
                    help="drop wells whose within-well CV of time-to-peak/relaxation exceeds this")
    sp.set_defaults(func=cmd_qc)

    sp = sub.add_parser("plot", help="CSVs -> figures  (drops wells failing qc.csv)")
    sp.add_argument("--framerate", type=int, default=None)
    sp.add_argument("--preset", default=None, help="optional plot & stats preset JSON")
    sp.add_argument("--output-dir", default=None, dest="output_dir",
                    help="override output folder containing aggregated/")
    sp.set_defaults(func=cmd_plot)

    sp = sub.add_parser("all", help="convert -> analyze -> aggregate -> plot")
    common(sp)
    sp.add_argument("--field", default=None)
    sp.add_argument("--compression", default=None, choices=["PNG", "JPEG", "None"])
    sp.add_argument("--speed-window", type=int, default=None, dest="speed_window")
    sp.add_argument("--snr", type=int, choices=[0, 1], default=None)
    sp.add_argument("--auto-ref", type=int, choices=[0, 1], default=None, dest="auto_ref")
    sp.add_argument("--transient", type=int, choices=[0, 1], default=None)
    sp.add_argument("--metadata", default=None)
    sp.add_argument("--preset", default=None, help="optional plot & stats preset JSON")
    sp.add_argument("--regen-macro", action="store_true", dest="regen_macro")
    sp.set_defaults(func=cmd_all)

    sp = sub.add_parser("combine",
                        help="pool summary.csv across plate runs -> comparison plots")
    sp.add_argument("--input", action="append", default=[], dest="inputs_raw",
                    metavar="FOLDER|LABEL",
                    help="a plate output folder and its condition label; repeatable")
    sp.add_argument("--out", default=None, help="combined output folder")
    sp.add_argument("--framerate", type=int, default=None)
    sp.set_defaults(func=cmd_combine)
    return p


def main() -> None:
    args = build_parser().parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
