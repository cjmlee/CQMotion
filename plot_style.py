"""Reusable plot styling, Windows font registration (Helvetica + Italic),
2-line rich group labels, and project preset persistence for CQMotion.

Nothing in this module is hardcoded to any specific gene or experiment.
"""
from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any

# Generic fallback palette (distinct, publication-friendly)
DEFAULT_PALETTE: list[str] = [
    "#90bff9",
    "#5757f9",
    "#ffa0a0",
    "#f94040",
    "#7fc97f",
    "#beaed4",
    "#fdc086",
    "#386cb0",
    "#66c2a5",
    "#fc8d62",
]

DEFAULT_PLOT_CFG: dict[str, Any] = {
    "font_family": "Helvetica",
    "title_fontsize": 11.0,
    "axis_fontsize": 10.0,
    "tick_fontsize": 9.0,
    "stat_fontsize": 8.5,
    "dpi": 300,
    "bar_alpha": 0.92,
    "bar_edgecolor": "#222222",
    "dot_size": 20.0,
    "dot_color": "#222222",
    "dot_alpha": 0.78,
    "bar_fig_width": 4.1,
    "bar_fig_height": 5.4,
    "show_individual_plots": True,
    "individual_show_title": True,
    "trace_pre_s": 0.90,
    "trace_post_s": 1.50,
    "trace_baseline_align": False,
    # Ordered list of group styling dicts:
    #   {"raw": str, "line1": str, "line1_italic": bool,
    #    "line2": str, "line2_italic": bool, "color": "#rrggbb"}
    "groups": [],
    "palette": list(DEFAULT_PALETTE),
    # Statistics configuration
    "stat_test": "anova_tukey",
    "stat_p_format": "p_3sf",
    "stat_p_threshold": 0.15,
    "stat_ns_mode": "hide",
    "stat_pairs": [],        # list of [raw_a, raw_b]; empty -> auto smart selection
    "stat_overrides": {},    # {metric_key: {"raw_a||raw_b": "auto"|"show_p"|"show_ns"|"hide"}}
}

_FONTS_REGISTERED = False
_FONT_FILE_CACHE: dict[tuple[str, str], str] = {}   # (family_lower, "normal"|"italic") -> filepath


def register_system_fonts() -> list[str]:
    """Register user-installed Windows fonts (e.g. Helvetica / Helvetica LT Italic)
    into matplotlib's FontManager and build a normal/italic file lookup map.

    Returns a sorted list of available font family names.
    """
    global _FONTS_REGISTERED
    from matplotlib import font_manager

    if not _FONTS_REGISTERED:
        # Windows 10/11 stores per-user installed fonts in %LOCALAPPDATA%\Microsoft\Windows\Fonts
        extra_dirs: list[Path] = []
        local_app = os.environ.get("LOCALAPPDATA", "")
        if local_app:
            extra_dirs.append(Path(local_app) / "Microsoft" / "Windows" / "Fonts")
        win_dir = os.environ.get("WINDIR", r"C:\Windows")
        extra_dirs.append(Path(win_dir) / "Fonts")

        existing = {str(Path(f.fname)).lower() for f in font_manager.fontManager.ttflist}
        for d in extra_dirs:
            if not d.is_dir():
                continue
            for ext in ("*.ttf", "*.otf"):
                for p in d.glob(ext):
                    if str(p).lower() not in existing:
                        try:
                            font_manager.fontManager.addfont(str(p))
                            existing.add(str(p).lower())
                        except Exception:
                            pass

        # Build lookup cache: (family_lower, style_bucket) -> fname
        _FONT_FILE_CACHE.clear()
        for f in font_manager.fontManager.ttflist:
            fam_l = f.name.lower()
            is_bold = str(f.weight).lower() in ("bold", "700", "800", "900") or (
                isinstance(f.weight, (int, float)) and f.weight >= 600
            )
            if is_bold:
                continue
            is_it = str(f.style).lower() in ("italic", "oblique")
            key = (fam_l, "italic" if is_it else "normal")
            if key not in _FONT_FILE_CACHE:
                _FONT_FILE_CACHE[key] = f.fname

        # Companion italic fallback: e.g. "Helvetica" (regular) + "Helvetica LT" (oblique/italic)
        # If a regular family has no italic file under its exact name, check "<family> lt",
        # "<family> pro", "<family> neue", etc.
        reg_fams = [fam for fam, st in list(_FONT_FILE_CACHE.keys()) if st == "normal"]
        for fam in reg_fams:
            if (fam, "italic") in _FONT_FILE_CACHE:
                continue
            for (cand_fam, cand_st), cand_file in list(_FONT_FILE_CACHE.items()):
                if cand_st == "italic" and (
                    cand_fam.startswith(fam + " ") or fam.startswith(cand_fam + " ")
                ):
                    _FONT_FILE_CACHE[(fam, "italic")] = cand_file
                    break

        _FONTS_REGISTERED = True

    fams = sorted({f.name for f in font_manager.fontManager.ttflist})
    return fams


def resolve_font_props(font_family: str = "Helvetica", italic: bool = False,
                       weight: str = "normal", size: float | None = None):
    """Return a matplotlib FontProperties guaranteed to resolve the requested
    family (including companion italic files like Helvetica LT Italic.ttf)."""
    from matplotlib import font_manager

    register_system_fonts()
    fam = (font_family or "Helvetica").strip()
    fam_l = fam.lower()

    # Check exact file cache for non-bold regular/italic first
    if weight == "normal":
        fname = _FONT_FILE_CACHE.get((fam_l, "italic" if italic else "normal"))
        if fname and Path(fname).exists():
            fp = font_manager.FontProperties(fname=fname)
            if size is not None:
                fp.set_size(size)
            return fp

    # Fallback: pick an installed family (requested -> Arial -> DejaVu Sans)
    avail = {f.name.lower(): f.name for f in font_manager.fontManager.ttflist}
    chosen = None
    for cand in (fam, "Helvetica", "Arial", "DejaVu Sans"):
        if cand.lower() in avail:
            chosen = avail[cand.lower()]
            break
    fp = font_manager.FontProperties(
        family=chosen or "sans-serif",
        style="italic" if italic else "normal",
        weight=weight,
        size=size,
    )
    return fp


def apply_matplotlib_style(plt, plot_cfg: dict[str, Any] | None = None) -> str:
    """Apply font family and publication vector-PDF settings to matplotlib rcParams.

    Returns the resolved primary font family name.
    """
    cfg = merge_plot_cfg(plot_cfg)
    avail_list = register_system_fonts()
    avail_map = {f.lower(): f for f in avail_list}

    req = str(cfg.get("font_family") or "Helvetica").strip()
    resolved = None
    for cand in (req, "Helvetica", "Arial", "DejaVu Sans"):
        if cand.lower() in avail_map:
            resolved = avail_map[cand.lower()]
            break
    resolved = resolved or "DejaVu Sans"

    # Configure sans-serif chain and TrueType PDF embedding (editable text in Illustrator)
    chain = [resolved]
    for fb in ("Helvetica", "Arial", "DejaVu Sans"):
        if fb not in chain and fb.lower() in avail_map:
            chain.append(avail_map[fb.lower()])
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = chain
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["ps.fonttype"] = 42
    plt.rcParams["svg.fonttype"] = "none"
    plt.rcParams["axes.unicode_minus"] = False

    # Configure mathtext custom fonts so inline mathtext (e.g. legends) also uses Helvetica
    plt.rcParams["mathtext.fontset"] = "custom"
    plt.rcParams["mathtext.rm"] = resolved
    plt.rcParams["mathtext.default"] = "regular"
    it_file = _FONT_FILE_CACHE.get((resolved.lower(), "italic"))
    if it_file:
        from matplotlib import font_manager
        it_name = font_manager.FontProperties(fname=it_file).get_name()
        it_style = "oblique"
        for f in font_manager.fontManager.ttflist:
            if f.fname == it_file:
                it_style = f.style
                break
        plt.rcParams["mathtext.it"] = f"{it_name}:{it_style}"
    else:
        plt.rcParams["mathtext.it"] = f"{resolved}:italic"

    return resolved


def merge_plot_cfg(raw_cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Return a complete plot_cfg dict merged onto DEFAULT_PLOT_CFG."""
    cfg = copy.deepcopy(DEFAULT_PLOT_CFG)
    if isinstance(raw_cfg, dict):
        for k, v in raw_cfg.items():
            if k in cfg:
                cfg[k] = copy.deepcopy(v)
    return cfg


def save_preset(path: Path, plot_cfg: dict[str, Any]) -> None:
    """Save a reusable plot & stats preset JSON file."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps(merge_plot_cfg(plot_cfg), indent=2), encoding="utf-8")


def load_preset(path: Path) -> dict[str, Any]:
    """Load a plot & stats preset JSON file."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return merge_plot_cfg(data)


def resolve_groups_for_data(
    data_samples: list[str],
    plot_cfg: dict[str, Any] | None = None,
) -> tuple[list[str], dict[str, dict[str, Any]]]:
    """Resolve final plotting order and per-group style dicts for `data_samples`.

    - Any sample present in both `plot_cfg["groups"]` and `data_samples` is placed
      first in the exact order specified by `plot_cfg["groups"]`.
    - Any sample in `data_samples` not listed in `plot_cfg["groups"]` is appended
      in its natural discovery order with auto-assigned palette colors and default labels.
    """
    cfg = merge_plot_cfg(plot_cfg)
    palette = cfg.get("palette") or DEFAULT_PALETTE
    unique_data = list(dict.fromkeys(str(s).strip() for s in data_samples if str(s).strip()))
    data_set = set(unique_data)

    order: list[str] = []
    styles: dict[str, dict[str, Any]] = {}

    for entry in cfg.get("groups", []):
        raw = str(entry.get("raw", "")).strip()
        if raw in data_set and raw not in styles:
            order.append(raw)
            styles[raw] = {
                "raw": raw,
                "line1": str(entry.get("line1", raw)),
                "line1_italic": bool(entry.get("line1_italic", False)),
                "line2": str(entry.get("line2", "")),
                "line2_italic": bool(entry.get("line2_italic", False)),
                "color": str(entry.get("color") or palette[(len(order) - 1) % len(palette)]),
            }

    for raw in unique_data:
        if raw not in styles:
            idx = len(order)
            order.append(raw)
            styles[raw] = {
                "raw": raw,
                "line1": raw,
                "line1_italic": False,
                "line2": "",
                "line2_italic": False,
                "color": palette[idx % len(palette)],
            }

    return order, styles


def plain_group_label(style: dict[str, Any], sep: str = " ") -> str:
    """Plain-text display label (for CSV exports / logs)."""
    l1 = str(style.get("line1", style.get("raw", ""))).strip()
    l2 = str(style.get("line2", "")).strip()
    return f"{l1}{sep}{l2}" if l2 else l1


def _escape_mathtext_text(s: str) -> str:
    """Escape a string for use inside matplotlib mathtext \\mathit{...}."""
    out = []
    for ch in s:
        if ch == " ":
            out.append(r"\ ")
        elif ch in ("$", "%", "#", "_", "{", "}", "&"):
            out.append("\\" + ch)
        elif ch == "-":
            out.append(r"\mathrm{-}")
        else:
            out.append(ch)
    return "".join(out)


def mathtext_group_label(style: dict[str, Any], single_line: bool = True) -> str:
    """Rich matplotlib label (with italics via mathtext) for legends/titles."""
    l1 = str(style.get("line1", style.get("raw", ""))).strip()
    l2 = str(style.get("line2", "")).strip()
    if style.get("line1_italic") and l1:
        p1 = r"$\mathit{" + _escape_mathtext_text(l1) + "}$"
    else:
        p1 = l1
    if l2:
        if style.get("line2_italic"):
            p2 = r"$\mathit{" + _escape_mathtext_text(l2) + "}$"
        else:
            p2 = l2
        return f"{p1} {p2}" if single_line else f"{p1}\n{p2}"
    return p1


def _parse_inline_italic(text: str, default_italic: bool) -> list[tuple[str, bool]]:
    """Support optional inline `*italic*` spans inside a line of text."""
    if default_italic or "*" not in text:
        return [(text, default_italic)]
    parts: list[tuple[str, bool]] = []
    pos = 0
    for m in re.finditer(r"\*([^*]+)\*", text):
        if m.start() > pos:
            parts.append((text[pos : m.start()], False))
        parts.append((m.group(1), True))
        pos = m.end()
    if pos < len(text):
        parts.append((text[pos:], False))
    return parts or [(text, False)]


def draw_group_xticks(
    ax,
    order: list[str],
    styles: dict[str, dict[str, Any]],
    font_family: str = "Helvetica",
    fontsize: float = 9.0,
    rotation: float = 0.0,
) -> None:
    """Render crisp 1- or 2-line x-axis group labels with independent regular/italic
    TrueType fonts (no mathtext glyph quirks on +, -, /, parentheses).

    Uses an invisible multi-line dummy tick label so matplotlib's tight_layout /
    bbox_inches='tight' automatically reserves the exact vertical space needed.
    """
    x = list(range(len(order)))
    ax.set_xticks(x)
    has_two_lines = any(bool(styles[g].get("line2", "").strip()) for g in order)

    # Invisible placeholder tick labels reserve exact bottom margin for tight_layout
    placeholders = []
    for g in order:
        st = styles[g]
        l1 = st.get("line1", g)
        l2 = st.get("line2", "").strip()
        placeholders.append(f"{l1}\n{l2}" if l2 else l1)
    ax.set_xticklabels(
        placeholders,
        fontsize=fontsize,
        rotation=rotation,
        ha="center" if rotation == 0 else "right",
        alpha=0.0,
    )

    fp_reg = resolve_font_props(font_family, italic=False, size=fontsize)
    fp_it = resolve_font_props(font_family, italic=True, size=fontsize)

    trans = ax.get_xaxis_transform()  # x in data coords, y in axes coords (0 = bottom spine)
    # Use point-offset transforms from bottom spine so spacing is identical across figure heights!
    from matplotlib.transforms import offset_copy

    fig = ax.figure
    # Place line 1 at -7 pt below bottom spine, line 2 at -(7 + 1.25*fontsize) pt
    y_off_1 = -(7.0)
    y_off_2 = -(7.0 + fontsize * 1.28)

    t1 = offset_copy(trans, fig=fig, x=0.0, y=y_off_1, units="points")
    t2 = offset_copy(trans, fig=fig, x=0.0, y=y_off_2, units="points")

    for xi, g in enumerate(order):
        st = styles[g]
        l1 = str(st.get("line1", g)).strip()
        l2 = str(st.get("line2", "")).strip()
        it1 = bool(st.get("line1_italic", False))
        it2 = bool(st.get("line2_italic", False))

        # Support either full-line italic or inline *italic* spans
        if l1:
            ax.text(
                xi, 0.0, l1,
                transform=t1,
                ha="center", va="top",
                fontproperties=fp_it if it1 else fp_reg,
                color="#111111",
                clip_on=False,
            )
        if l2:
            ax.text(
                xi, 0.0, l2,
                transform=t2,
                ha="center", va="top",
                fontproperties=fp_it if it2 else fp_reg,
                color="#111111",
                clip_on=False,
            )

    # Suppress tick label padding overlap
    if has_two_lines:
        ax.tick_params(axis="x", pad=4)


def style_axes_clean(ax, font_family: str = "Helvetica", tick_fontsize: float = 9.0) -> None:
    """Apply clean publication-grade Prism-style axes formatting."""
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_linewidth(1.0)
    ax.spines["bottom"].set_linewidth(1.0)
    ax.spines["left"].set_color("#222222")
    ax.spines["bottom"].set_color("#222222")
    ax.tick_params(axis="both", direction="out", length=4, width=1.0,
                   colors="#222222", labelsize=tick_fontsize)
    fp = resolve_font_props(font_family, italic=False, size=tick_fontsize)
    for lbl in ax.get_yticklabels():
        lbl.set_fontproperties(fp)
