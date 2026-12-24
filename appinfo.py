"""Branding / version / help text for CQMotion - imported by gui.py and the build."""
from __future__ import annotations

import sys
from pathlib import Path

APP_NAME = "CQMotion"
APP_VERSION = "1.0.5 Beta"
APP_AUTHOR = "Mick Lee"
APP_ORG = "Foo Lab"
APP_TAGLINE = "End-to-end workflow for contraction analysis from CQ1 image files"
APP_CREDIT = ("Contraction analysis uses the MuscleMotion macro\n"
              "(B.J. van Meer, L. Sala, F. Burton - LUMC).\n"
              "Sala et al., Circ Res 2018;122:e5-e16.")

APP_USAGE = """\
CQMotion turns a folder of Yokogawa CQ1 time-lapse TIFFs into contraction
metrics and figures in four steps, using the published MuscleMotion macro
(MUSCLEMOTION v1.0) for the analysis.

────────────────────────────────────────────────────────────
BEFORE YOU START
────────────────────────────────────────────────────────────
  •  A folder of CQ1 TIFFs named  W####F####T####Z###C#.tif
     (well / field / timepoint / z-slice / channel).
  •  ImageJ, with  "MUSCLEMOTION v1.0.ijm"  in its  plugins\\  folder.
  •  Fiji  (ImageJ-win64.exe).

────────────────────────────────────────────────────────────
1 · SETUP tab
────────────────────────────────────────────────────────────
  •  Point the four boxes at:  the TIF folder,  your ImageJ folder,
     the Fiji launcher,  and an output folder.  A green check means
     the path is valid.
  •  Set the acquisition frame rate (fps).  If your wells are not a
     full 96-well plate filled row-major (A01, A02, ... B01, ...),
     set the plate rows / columns too.
  •  MuscleMotion options - SNR mask, automatic reference frame,
     transient / peak detection - are all on by default.
  •  Fiji memory - leave on "Auto" (uses ~55% of the machine's RAM).
     If Analyze stops with an out-of-memory error, put a bigger number
     of GB here, or turn the SNR mask off.
  •  Save settings  writes  config.json  next to the app and reloads
     it next time.

────────────────────────────────────────────────────────────
2 · TREATMENTS tab   (optional)
────────────────────────────────────────────────────────────
  •  Scan wells,  then type a label per well as  Sample_Replicate
     (e.g. Control_1, WL124_2).
       - Fill rows  one sample name per line -> fills a whole plate row
                    (BEV_1, BEV_2, ...) or column at once
       - Paste      accepts  "A01: Control_1"  lines
       - Load CSV   reads  well_name,treatment  (or well_name,sample,replicate)
       - Fill down  auto-increments the replicate number
  •  Save  writes  metadata.csv.  When present, sample / replicate /
     treatment are added to the result tables and two by-sample
     figures are produced.

────────────────────────────────────────────────────────────
3 · RUN tab
────────────────────────────────────────────────────────────
  •  wells      - a subset:  all  |  1-24  |  1,5,9
  •  overwrite  - re-do wells already processed
  •  Convert    TIF stacks  ->  one 8-bit AVI per well   (~7 s/well)
  •  Analyze    Fiji runs MuscleMotion head-less on each well.  The AVI is
                first transcoded to an 8-bit TIFF stack so Fiji can stream it
                from disk (keeps memory flat on long / RGB recordings);
                allow ~2 min/well.
  •  Aggregate  MuscleMotion text output  ->  CSV tables
  •  Plot       CSV tables  ->  figures
  •  All        runs the four in order
  The log shows progress;  Stop  aborts the current run.

────────────────────────────────────────────────────────────
4 · QC tab   (optional)
────────────────────────────────────────────────────────────
  Flag wells that should not go into the plots (0 in a box = rule off):
    - min beats            fewer detected beats  ->  fail
    - max RR-interval CV    irregular rhythm (peak-to-peak interval
                            coeff. of variation above this)  ->  fail
    - min amplitude (a.u.)  drops near-noise wells whose contraction is
                            barely above background (shape metrics
                            unreliable there, beat rate still ok)
    - max within-well CV    sd/mean of time-to-peak OR relaxation across
                            a well's own beats; catches wells whose
                            beats disagree with each other (try 0.3)
    - outlier test          none / IQR / MAD / SD, with a fence width k;
                            a well far from its own sample group on
                            beat-rate / amplitude / time-to-peak /
                            relaxation is flagged
    - always exclude        wells you already know are bad, e.g. A11,B03
  Run QC  shows every well with a keep tick and the reason it failed;
  adjust the ticks, then  Save  writes  qc.csv .  From then on  plot
  and Compare plates drop the un-ticked wells.  Clear qc.csv  to use
  every well again.

────────────────────────────────────────────────────────────
5 · PLOT & STATS tab   (optional)
────────────────────────────────────────────────────────────
  Customize publication-ready figures for any project (saved in config.json
  or exportable as reusable JSON presets in presets\\):
    - Load groups from data  populates detected sample names
    - Reorder groups (↑ / ↓) to control left-to-right graph order
    - Edit 2-line display labels with independent Italic checkboxes
    - Pick custom bar/trace colors per group and choose any installed font
      (automatically detects Windows user fonts including Helvetica)
    - Select statistical test (default: One-way ANOVA + Tukey HSD), exact
      3 s.f. p-value display, p-value threshold, ns rule, and meaningful
      pairwise comparisons (e.g. Smart 2x2)
    - Edit per-metric p-values / ns... lets you force-show exact p, force
      'ns', or hide any specific comparison on any individual graph
    - Exports overview figures, individual metric figures (plots\\individual\\),
      stats_summary.csv, and stats_pairwise.csv.

────────────────────────────────────────────────────────────
6 · COMPARE PLATES tab   (optional)
────────────────────────────────────────────────────────────
  Pool the results of two or more separate plate runs and plot the
  comparison - e.g. Plate 1 = Normoxia, Plate 2 = Hypoxia of the
  same sample groups.
    - add one row per run:  a condition label + that run's output folder
    - set a combined output folder
    - Combine & plot  writes  combined_summary.csv / combined_beats.csv
      and figures:
         combined_metrics.png      bars, sample x condition, dots = wells
         combined_interaction.png  each sample's mean, condition to condition
         combined_traces.png       beat-averaged waveform per condition

────────────────────────────────────────────────────────────
OUTPUTS   (output\\aggregated\\)
────────────────────────────────────────────────────────────
  summary.csv   one row per well - beat rate, contraction amplitude,
                time-to-peak, relaxation time, transient durations
                (10 / 50 / 90 %), reference frame, beat count.
  beats.csv     one row per detected beat.
  traces_contraction.csv , traces_speed.csv   full time series per well.
  plots\\        per-well trace grids, per-well summary bars, plate
                heat-maps, and - with metadata - by-sample comparisons.
                Each figure is saved as both .png and .pdf.

────────────────────────────────────────────────────────────
NOTES
────────────────────────────────────────────────────────────
  •  16-bit TIFFs are scaled to 8-bit on each well's whole-stack
     min/max, so the contraction signal is preserved.
  •  The diastolic reference frame is detected automatically per well.
  •  Analysis unchanged from the published MuscleMotion macro; CQMotion
     only removes its dialogs so it can run unattended.
"""


def asset(name: str) -> Path | None:
    """Locate a bundled asset both from source and from a PyInstaller build."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    for p in (base / "assets" / name, Path(__file__).resolve().parent / "assets" / name):
        if p.exists():
            return p
    return None
