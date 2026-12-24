# CQMotion

**End-to-end workflow for contraction analysis from CQ1 image files.**
Yokogawa CQ1 `.tif` stacks → `.avi` → **MuscleMotion** → values → plots.
v1.0.5 Beta  ·  Mick Lee  ·  Foo Lab

### New in 1.0.5 Beta

* **Fixed blank averaged contractility profile (`grouped_traces` / `grouped_traces_measures`).**
  1. Newer headless Fiji builds no longer stream ImageJ `Log` output to stdout,
     leaving `_analyze_log.txt` without peak frames. `pipeline.py` now
     reconstructs exact peak frame indices from `traces_contraction.csv` +
     `beats.csv` automatically (works on existing datasets without re-running
     MuscleMotion), and `mm_patch.py` also dumps `peaks.txt` directly per well.
  2. `_beat_average` now handles variable-length wells (trailing `NaN` padding)
     cleanly and exports an additional publication-ready **Mean ± SEM overlay**
     (`grouped_traces_sem.png/.pdf`).
* **New *Plot & Stats* tab (non-hardcoded, reusable across all projects).**
  1. Reorder groups (↑ / ↓), customize 2-line display labels with independent
     italic toggles (e.g. italicized gene/genotype on line 1), pick custom hex
     colors per group, adjust font family (auto-discovers user-installed
     Windows fonts such as Helvetica + Helvetica LT Italic), font sizes, DPI,
     and save/load reusable JSON presets in `presets/`.
  2. Built-in statistics (`One-way ANOVA + Tukey HSD`, `ANOVA + Bonferroni`,
     `Kruskal-Wallis + Dunn`, `Welch's t-test`, `Mann-Whitney U`) with exact
     3-significant-figure *p*-values, smart 2×2 comparison filtering, adjustable
     *p*-value threshold & `ns` rules, an interactive per-metric *p*-value / `ns`
     override editor, and exported `stats_summary.csv` + `stats_pairwise.csv`.
  3. Publication-ready **individual metric figures** exported to
     `aggregated/plots/individual/` as both high-DPI `.png` and editable
     TrueType vector `.pdf` (Helvetica embedded, clean Prism-style axes, proper
     capitalisation).

### New in 1.0.4 Beta

* **`analyze` no longer runs out of memory on long / RGB AVIs.** Three changes:
  1. Each well's AVI is transcoded to an 8-bit grayscale TIFF stack first, which
     Fiji opens as a disk-backed virtual stack instead of holding the whole
     movie (×2–3) in RAM (~75 s/well). Config: `analyze_input` (`tiff` default,
     `avi` = old path), `analyze_max_stack_mb` (2×2-bin above this, default 3500).
  2. MuscleMotion's per-frame image loops now call `run("Collect Garbage")` every
     50 frames (headless ImageJ otherwise never frees the intermediates). The
     analysis maths is unchanged — verified byte-identical.
  3. `fiji_mem` defaults to `"auto"` = ~55 % of the machine's RAM, clamped to
     6–24 GB. Put an explicit `"16000m"` in `config.json` to override. `analyze`
     and `info` print the value in use.
  Needs ~16 GB RAM for a full-length recording with SNR/max-projection on; on a
  smaller box use `--snr 0`. See *Stage 2 – analyze*.

## Run it — GUI

```
run_gui.bat            (or:  python gui.py)
```

* **Setup tab** — pick the four folders (TIF input, ImageJ, Fiji, output) and set
  frame rate / MuscleMotion options / Fiji memory (`Auto`, or a GB number if
  Analyze hits an out-of-memory error). `OK` / `X` next to each path shows if
  it's valid. **Save settings** writes `config.json` (hand-edited advanced keys
  like `analyze_input` are preserved).
* **Treatments tab** — `Scan wells` (reads the TIF input folder; if there are no
  TIFs it falls back to `output/avi/` then `output/mm_results/`, so you can
  still label wells you only have AVIs or results for), then type a treatment
  per well as `Sample_Replicate` (e.g. `Control_1`, `WL124_2`). `Paste` accepts
  `A01: Control_1` lines; `Load CSV` accepts a `well_name,treatment` (or
  `well[_name],sample,replicate`) file; `Fill down` auto-increments the
  replicate. **Save** writes `metadata.csv` next to the app — the path is shown
  in the confirmation. `aggregate` merges it onto the analysed wells by
  `well_name`.
* **Run tab** — `Convert` / `Analyze` / `Aggregate` / `Plot` (or `All`), with a
  live log and a `Stop` button. `overwrite` re-does wells already processed.
* **QC tab** — flag non-beating / arrhythmic / outlier wells, review and adjust
  the keep list, `Save` → `aggregated/qc.csv`. `plot` and `combine` then drop the
  excluded wells (`Clear qc.csv` to use all wells again).
* **Compare plates tab** — pool `summary.csv` from two or more separate plate
  runs (each tagged with a condition label, e.g. Normoxia / Hypoxia) and plot
  the condition × sample comparison.
* **About tab** — how to use the app.

### Icon / branding

The built-in CQMotion mark (vector source `assets\cqmotion_icon.svg` /
`cqmotion_logo.svg`) is rendered to the raster files the app needs with:

```
python -m pip install pillow
python make_logo.py    # -> assets\logo.png  assets\cqmotion.ico  assets\logo_lockup.png
```

To use your own image instead, save it as `assets\foo_lab.png` (or `.jpg` /
`.jpeg` / `.bmp` / `.tif` / `.webp`) and run `python make_icon.py`.

`logo.png` shows in the app header + window icon; `cqmotion.ico` is the `.exe`
icon. Both the GUI and the build work fine without them (text-only header).
App name / version / author live in `appinfo.py`; the `.exe`'s file-properties
metadata is in `version_info.txt`.

### Standalone .exe

`build_exe.bat` → `dist\CQMotion.exe` (no Python needed on the target machine;
still needs a local ImageJ + Fiji, pointed at from the Setup tab). Run it from a
writable folder — `config.json`, `metadata.csv`, the generated macro and
`output\` are written next to it.

## Run it — command line

```
python pipeline.py info                       # show config + dataset summary
python pipeline.py all --wells all            # convert -> analyze -> aggregate -> plot
python pipeline.py convert --wells 1-4
python pipeline.py analyze --snr 0 --transient 0     # faster: traces only
python pipeline.py aggregate --metadata mymap.csv
python pipeline.py qc --min-beats 3 --rr-cv-max 0.5 --outlier mad --exclude A11,B03
python pipeline.py plot                              # drops wells failing qc.csv
python pipeline.py combine --input "D:\plate1\output|Normoxia" \
                          --input "D:\plate2\output|Hypoxia"  --out D:\combined
```

Config resolution: built-in defaults ← `config.json` (next to `pipeline.py`) ←
command-line flags. The GUI and the CLI share the same `config.json`.

## Input

Flat folder of `W####F####T####Z###C#.tif` (well / field / timepoint / z / channel).
This trial: 24 wells, 1 field, 1 z, 1 channel, 400 frames/well, 500×500 16-bit, 40 fps.

## metadata.csv

```
well_name,sample,replicate,treatment
A01,Control,1,Control_1
A07,WL124,1,WL124_1
...
```

Only `well_name` + `treatment` are strictly needed — `sample`/`replicate` are
split from `treatment` on the last `_` if missing. `metadata_example.csv` is a
filled-in template. When present, `sample`/`replicate`/`treatment` are merged
into `beats.csv` and `summary.csv`, and two extra figures are produced
(`grouped_metrics.png`, `grouped_traces.png`).

## Stage 1 – convert  (`macros/tif_to_avi.ijm`, plain ImageJ)

Per well: import the frames as an ordered stack, rescale 16→8-bit on the
**whole-stack** min/max (per-frame scaling would flatten the contraction
signal), write a lossless PNG-compressed grayscale AVI at the recording
framerate. ~7 s/well. `output/avi/_convert_log.txt` records the 16-bit range used.

## Stage 2 – analyze  (`musclemotion_auto.ijm`, Fiji `--headless`)

The published `MUSCLEMOTION v1.0.ijm` (Sala et al., Circ Res 2018) is a GUI tool
macro and cannot run head-less in plain ImageJ (modal dialogs hang;
`setBatchMode(false)` closes every window). `mm_patch.py` regenerates a
head-less-safe copy on demand:
dialogs + folder pickers → macro argument; every parameter pre-seeded (an
undefined var pops a modal → hang); AVI opened once into a pristine hidden
master, analyses run on in-memory `Duplicate`s of it; all `setBatchMode()` calls
neutralised; a `run("Collect Garbage")` added every 50 frames to the per-frame
image loops (head-less ImageJ never releases the intermediates on its own). The
analysis functions themselves are untouched, so the numbers are genuine
MuscleMotion output (verified byte-identical with and without the GC calls).

One Fiji launch per well (progress + error isolation), each well in its own
scratch dir `output/_avi_run/W####/` (deleted right after the well finishes).
~30 s/well.
Parameters: `--speed-window 2 --snr 1 --auto-ref 1 --transient 1`
(`--snr 0 --transient 0` ≈ 2× faster, traces only).

**Input staging (`analyze_input`, default `"tiff"`).** Head-less Fiji cannot open
an AVI as a virtual stack, so the macro would otherwise load the whole movie
into RAM and keep 2–3 resident copies — fine for short 8-bit clips, but a long
or RGB recording exhausts the heap regardless of `--mem`. Instead `analyze`
first transcodes each well's AVI to an **8-bit grayscale multipage TIFF**
(`macros/avi_to_stack.ijm`, one extra ~75 s Fiji call/well) and hands *that* to
MuscleMotion, which opens it via `TIFF Virtual Stack` — disk-backed, so memory
no longer scales with frame count. If the 8-bit stack would exceed
`analyze_max_stack_mb` (default 3500) it is 2×2-binned until it fits. Set
`analyze_input: "avi"` in `config.json` to restore the legacy raw-AVI path.

**Heap (`fiji_mem`, default `"auto"`).** MuscleMotion's per-frame loops still
want a lot of headroom head-less even with the virtual stack. `"auto"` picks
~55 % of physical RAM, clamped to 6–24 GB; set an explicit `"16000m"` to
override. `analyze` and `info` print the resolved value. A full-length
recording with `--snr 1` needs ~16 GB RAM; below that, run `--snr 0`.

Per well → `output/mm_results/W####-Contr-Results/`:

| file | contents |
|---|---|
| `contraction.txt` | `time_ms <tab> contraction (a.u.)`, no header |
| `speed-of-contraction.txt` | `time_ms <tab> speed (a.u.)`, no header |
| `Overview-results.txt` | one row per beat, **no header**: contraction-duration-10%, time-to-peak, relaxation-time, TD90, TD50, TD10, baseline, peak amplitude, contraction amplitude, peak-to-peak (ms; 0 for beat 0) |
| `*.jpg` | MuscleMotion's own plots |

`output/mm_results/_analyze_log.txt` — full MuscleMotion log per well (reference
frame, detected peak frames, warnings).

## Stage 3 – aggregate  →  `output/aggregated/`

* `traces_contraction.csv`, `traces_speed.csv` — wide: `time_ms` + one column per well
* `beats.csv` — long, one row per beat
* `summary.csv` — per well: `n_beats`, `beat_rate_bpm` (median peak-to-peak),
  `ref_frame`, mean ± sd of amplitude / time-to-peak / relaxation / TD10-50-90 /
  contraction-duration, plus `trace_contraction_amplitude_au`
* `+ sample, replicate, treatment` columns when `metadata.csv` is present

## Stage 4 – plot  →  `output/aggregated/plots/`

Every figure is written as **both `.png` and `.pdf`** (PDF is vector — for figures).

* `contraction_grid.png`, `speed_grid.png` — one grid **row per plate row**
  (A, B, C…), one panel per well actually used in that row (no wrap / spill-over);
  QC-failed wells are shown greyed with a red "(QC fail)" title. Red lines = beats.
* `summary_metrics.png` — per-well bars, **all MuscleMotion metrics** (beat rate,
  # beats, contraction / peak amplitude, baseline, time-to-peak, relaxation,
  contraction-duration-10 %, TD10/50/90); whiskers = within-well SEM across beats.
* `plate_view.png` — plate heat-maps of **every well** (QC is *not* applied here);
  QC-failed wells just have their value printed in red.

With metadata:
* `grouped_metrics.png` — per-sample bars for the full metric set (mean ± SEM,
  replicate dots).
* `grouped_traces.png` — beat-averaged contraction waveform, thin per well +
  thick per-sample mean (raw traces can't be averaged across wells — they beat
  out of phase).
* `grouped_traces_measures.png` — per-sample mean waveform (± SEM band) with the
  MuscleMotion timing measures drawn on it: time-to-peak, relaxation time, and
  the TD50 / TD90 transient-duration widths.

## `combine`  →  compare plates / conditions

```
python pipeline.py combine --input "<run1>|<label1>" --input "<run2>|<label2>" --out <dir>
```

Each `--input` is a plate run's output folder (the one containing `aggregated/`)
plus a condition label. Reads each `summary.csv` (+ `beats.csv`, + traces), tags
every row with `condition`, and writes to `<out>`:

* `combined_summary.csv`, `combined_beats.csv` — pooled tables with a `condition`
  column, ready for your own stats
* `plots/combined_metrics.png` — grouped bars, x = sample, one bar per condition,
  dots = wells
* `plots/combined_interaction.png` — each sample's mean, drawn condition-to-condition
* `plots/combined_traces.png` — beat-averaged contraction waveform per condition

Samples are matched by the `sample` column, so both plates must have been
aggregated with a `metadata.csv` using the same sample names.

## `qc`  →  drop bad wells

```
python pipeline.py qc [--min-beats 3] [--rr-cv-max 0.5] [--min-amplitude 0]
                      [--metric-cv-max 0] [--outlier none|iqr|mad|sd]
                      [--outlier-k 3.5] [--exclude A11,B03]
```

Reads `aggregated/summary.csv` + `beats.csv`, writes `aggregated/qc.csv` with one
row per well (`include`, `reason`). A well fails if:

* `n_beats` < `min-beats` (not beating),
* peak-to-peak interval **CV** > `rr-cv-max` (arrhythmic / unreliable),
* mean contraction amplitude < `min-amplitude` a.u. (near-noise well; 0 = off) —
  MuscleMotion's shape metrics collapse at low SNR while beat rate survives,
* within-well **CV** (sd/mean across the well's beats) of time-to-peak *or*
  relaxation > `metric-cv-max` (the well's own beats disagree; 0 = off, try 0.3),
* it is a within-sample **outlier** on beat rate / contraction amplitude /
  time-to-peak / relaxation (`mad` = median ± k·MAD, default; `iqr` = Tukey
  fences, use k≈1.5; `sd` = mean ± k·SD; `none` disables), or
* it is in the `--exclude` list.

`plot` and `combine` automatically skip wells with `include == False`. Edit
`qc.csv` by hand or in the GUI's QC tab; delete it to use every well.

Running `qc` (or **Save** in the QC tab) also writes **`qc_pass`** (True/False) and
**`qc_reason`** columns into `summary.csv` — every well stays in the table, just
labelled. Re-running `aggregate` keeps the annotation as long as `qc.csv` exists.

## Requirements

* ImageJ with the MuscleMotion macros in `plugins/`
* Fiji (`ImageJ-win64.exe`)
* Python: `numpy`, `pandas`, `matplotlib` (+ `pyinstaller` only to build the .exe)

## Files

```
pipeline.py            stages + CLI + config
gui.py                 Tkinter front-end (Setup / Treatments / Run / Compare plates / About)
mm_patch.py            stock MuscleMotion macro -> headless macro
appinfo.py             app name / version / author / usage text
macros/tif_to_avi.ijm  stage-1 ImageJ macro
assets/                foo_lab logo + generated icon
config.json            paths + parameters   (written by the GUI)
metadata.csv           per-well treatments  (written by the GUI)
run_gui.bat            launch the GUI
make_logo.py           built-in CQMotion mark -> assets/logo.png + assets/cqmotion.ico
make_icon.py           your own image -> assets/foo_lab.ico + assets/logo.png
build_exe.bat          build dist\CQMotion.exe
```
