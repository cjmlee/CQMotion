"""Statistical analysis, exact 3-sf p-value formatting, and publication bracket drawing.

Generic and reusable across any CQMotion dataset/project (zero hardcoded group names).
Supports:
  - One-way ANOVA + Tukey HSD (Tukey-Kramer for unequal n via scipy.stats.tukey_hsd)
  - One-way ANOVA + Bonferroni
  - Kruskal-Wallis + Dunn's test (Holm-Bonferroni adjusted)
  - Unpaired Welch's t-test (with optional Holm adjustment when >2 groups)
  - Mann-Whitney U (with optional Holm adjustment when >2 groups)
  - None
"""
from __future__ import annotations

import itertools
import math
from typing import Any

import numpy as np

STAT_TESTS: dict[str, str] = {
    "anova_tukey": "One-way ANOVA + Tukey HSD",
    "anova_bonferroni": "One-way ANOVA + Bonferroni",
    "kruskal_dunn": "Kruskal-Wallis + Dunn (Holm)",
    "welch_t": "Unpaired Welch's t-test",
    "mann_whitney": "Mann-Whitney U",
    "none": "None (no statistics)",
}

P_FORMATS: dict[str, str] = {
    "p_3sf": "Exact p (3 s.f., e.g. p = 0.0456)",
    "num_3sf": "Exact number (3 s.f., e.g. 0.0456)",
    "stars": "Significance stars (*, **, ***, ****)",
}

NS_MODES: dict[str, str] = {
    "hide": "Hide ns (show p <= threshold only)",
    "smart_ns": "Smart ns (show ns on metrics with significant effects)",
    "show_all_ns": "Show ns for all selected pairs above threshold",
    "show_all_p": "Show exact p for all selected pairs",
}


def pair_key(a: str, b: str) -> str:
    """Canonical string key for an ordered pair of raw sample names."""
    return f"{a}||{b}"


def format_3sf(p: float) -> str:
    """Format a p-value to 3 significant figures, preserving trailing zeros."""
    if p is None or not np.isfinite(p):
        return "NA"
    if p < 0.0001:
        return "< 0.0001"
    if p >= 0.9995:
        return "> 0.999"
    exp = math.floor(math.log10(p))
    decimals = max(0, 2 - exp)
    # Handle rounding edge case (e.g. 0.09996 -> 0.100 instead of 0.1000)
    rounded = round(p, decimals)
    if rounded >= 1.0:
        return "> 0.999"
    exp2 = math.floor(math.log10(rounded))
    decimals2 = max(0, 2 - exp2)
    return f"{rounded:.{decimals2}f}"


def format_p_label(p: float, p_format: str = "p_3sf", force_ns: bool = False) -> str:
    """Format a p-value according to the chosen display format."""
    if force_ns:
        return "ns"
    if p is None or not np.isfinite(p):
        return "NA"
    if p_format == "stars":
        if p < 0.0001:
            return "****"
        if p < 0.001:
            return "***"
        if p < 0.01:
            return "**"
        if p < 0.05:
            return "*"
        return "ns"
    s = format_3sf(p)
    if p_format == "num_3sf":
        return s
    # default: p_3sf
    if s.startswith("<") or s.startswith(">"):
        return f"p {s}"
    return f"p = {s}"


def suggest_meaningful_pairs(groups: list[str]) -> list[tuple[str, str]]:
    """Suggest scientifically sensible pairwise comparisons for `groups`.

    - For <= 3 groups: all pairs.
    - For 4 groups: detects a 2x2 factorial layout (either by shared tokens between
      group names or by standard 2x2 ordering [A0, A1, B0, B1]) and returns the
      4 main comparisons while excluding cross-diagonal pairs (e.g. A0 vs B1 and
      A1 vs B0).
    - For > 4 groups: adjacent pairs + comparisons against the first (control) group.
    """
    n = len(groups)
    if n < 2:
        return []
    if n <= 3:
        return list(itertools.combinations(groups, 2))
    if n == 4:
        # Try token-based 2x2 detection first (works regardless of order)
        tokens = [set(g.replace("_", " ").replace("-", " - ").split()) for g in groups]
        # More careful token split: split on whitespace and underscores
        raw_toks = [set(g.replace("_", " ").split()) for g in groups]
        shared_pairs = []
        for i, j in itertools.combinations(range(4), 2):
            if raw_toks[i] & raw_toks[j]:
                shared_pairs.append((groups[i], groups[j]))
        # In a clean 2x2 design with distinct factor tokens (e.g., WT/-, WT/+, KO/-, KO/+),
        # exactly 4 pairs share a factor token and 2 diagonal pairs share none.
        if len(shared_pairs) == 4:
            return shared_pairs
        # Fallback for 4 groups in standard [G1_ctrl, G1_stim, G2_ctrl, G2_stim] order:
        return [
            (groups[0], groups[1]),
            (groups[2], groups[3]),
            (groups[0], groups[2]),
            (groups[1], groups[3]),
        ]
    # >4 groups: all vs first group + consecutive pairs (deduplicated)
    out: list[tuple[str, str]] = []
    seen = set()
    for i in range(1, n):
        p = (groups[0], groups[i])
        if p not in seen:
            seen.add(p)
            out.append(p)
    for i in range(n - 1):
        p = (groups[i], groups[i + 1])
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _holm_adjust(pvals: list[float]) -> list[float]:
    """Holm-Bonferroni step-down p-value adjustment."""
    m = len(pvals)
    if m <= 1:
        return list(pvals)
    order = np.argsort(pvals)
    adj = np.empty(m, dtype=float)
    running_max = 0.0
    for rank, idx in enumerate(order):
        val = pvals[idx] * (m - rank)
        running_max = max(running_max, val)
        adj[idx] = min(1.0, running_max)
    return adj.tolist()


def run_metric_stats(
    data_by_group: dict[str, np.ndarray],
    ordered_groups: list[str],
    test: str = "anova_tukey",
) -> dict[str, Any]:
    """Run omnibus and all-pairs statistical tests for a single metric.

    Returns dict:
        {
            "test": test,
            "test_label": STAT_TESTS.get(test, test),
            "omnibus_name": str,
            "omnibus_stat": float,
            "omnibus_p": float,
            "pairwise": {
                (g1, g2): {
                    "group1": g1, "group2": g2,
                    "n1": int, "n2": int,
                    "mean_diff": float,
                    "p_value": float,
                    "p_3sf": str,
                }, ...
            }
        }
    """
    from scipy import stats as S

    clean: dict[str, np.ndarray] = {}
    for g in ordered_groups:
        arr = np.asarray(data_by_group.get(g, []), dtype=float)
        arr = arr[np.isfinite(arr)]
        clean[g] = arr

    valid_groups = [g for g in ordered_groups if len(clean[g]) >= 2]
    res: dict[str, Any] = {
        "test": test,
        "test_label": STAT_TESTS.get(test, test),
        "omnibus_name": "",
        "omnibus_stat": float("nan"),
        "omnibus_p": float("nan"),
        "pairwise": {},
    }
    if test == "none" or len(valid_groups) < 2:
        return res

    arrays = [clean[g] for g in valid_groups]
    k = len(valid_groups)
    all_pairs = list(itertools.combinations(range(k), 2))

    if test == "anova_tukey":
        res["omnibus_name"] = "One-way ANOVA"
        try:
            f_stat, f_p = S.f_oneway(*arrays)
            res["omnibus_stat"] = float(f_stat)
            res["omnibus_p"] = float(f_p)
        except Exception:
            pass
        try:
            tk = S.tukey_hsd(*arrays)
            pmat = np.asarray(tk.pvalue, dtype=float)
            for i, j in all_pairs:
                g1, g2 = valid_groups[i], valid_groups[j]
                pv = float(pmat[i, j])
                res["pairwise"][(g1, g2)] = {
                    "group1": g1,
                    "group2": g2,
                    "n1": int(len(arrays[i])),
                    "n2": int(len(arrays[j])),
                    "mean_diff": float(np.mean(arrays[j]) - np.mean(arrays[i])),
                    "p_value": pv,
                    "p_3sf": format_3sf(pv),
                }
        except Exception:
            pass

    elif test == "anova_bonferroni":
        res["omnibus_name"] = "One-way ANOVA"
        try:
            f_stat, f_p = S.f_oneway(*arrays)
            res["omnibus_stat"] = float(f_stat)
            res["omnibus_p"] = float(f_p)
        except Exception:
            pass
        n_total = sum(len(a) for a in arrays)
        df_err = n_total - k
        if df_err > 0:
            ss_err = sum(float(np.sum((a - np.mean(a)) ** 2)) for a in arrays)
            mse = ss_err / df_err
            m_comp = len(all_pairs)
            for i, j in all_pairs:
                g1, g2 = valid_groups[i], valid_groups[j]
                se = math.sqrt(mse * (1.0 / len(arrays[i]) + 1.0 / len(arrays[j])))
                diff = float(np.mean(arrays[j]) - np.mean(arrays[i]))
                if se > 0:
                    t_val = abs(diff) / se
                    pv = min(1.0, float(2.0 * S.t.sf(t_val, df_err) * m_comp))
                else:
                    pv = 1.0 if diff == 0 else 0.0
                res["pairwise"][(g1, g2)] = {
                    "group1": g1,
                    "group2": g2,
                    "n1": int(len(arrays[i])),
                    "n2": int(len(arrays[j])),
                    "mean_diff": diff,
                    "p_value": pv,
                    "p_3sf": format_3sf(pv),
                }

    elif test == "kruskal_dunn":
        res["omnibus_name"] = "Kruskal-Wallis"
        try:
            h_stat, h_p = S.kruskal(*arrays)
            res["omnibus_stat"] = float(h_stat)
            res["omnibus_p"] = float(h_p)
        except Exception:
            pass
        # Dunn's test with tie correction + Holm-Bonferroni
        pooled = np.concatenate(arrays)
        n_total = len(pooled)
        ranks = S.rankdata(pooled)
        # Tie correction factor
        _, counts = np.unique(pooled, return_counts=True)
        tie_sum = float(np.sum(counts ** 3 - counts))
        tie_corr = tie_sum / (12.0 * (n_total - 1)) if n_total > 1 else 0.0
        base_var = (n_total * (n_total + 1)) / 12.0 - tie_corr

        mean_ranks = []
        pos = 0
        for a in arrays:
            mean_ranks.append(float(np.mean(ranks[pos : pos + len(a)])))
            pos += len(a)

        raw_ps = []
        pair_meta = []
        for i, j in all_pairs:
            se = math.sqrt(max(0.0, base_var * (1.0 / len(arrays[i]) + 1.0 / len(arrays[j]))))
            z = abs(mean_ranks[i] - mean_ranks[j]) / se if se > 0 else 0.0
            raw_ps.append(float(2.0 * S.norm.sf(z)))
            pair_meta.append((i, j))
        adj_ps = _holm_adjust(raw_ps)
        for (i, j), pv in zip(pair_meta, adj_ps):
            g1, g2 = valid_groups[i], valid_groups[j]
            res["pairwise"][(g1, g2)] = {
                "group1": g1,
                "group2": g2,
                "n1": int(len(arrays[i])),
                "n2": int(len(arrays[j])),
                "mean_diff": float(np.mean(arrays[j]) - np.mean(arrays[i])),
                "p_value": pv,
                "p_3sf": format_3sf(pv),
            }

    elif test == "welch_t":
        res["omnibus_name"] = "Welch's t-test" if k == 2 else "Pairwise Welch's t-test (Holm)"
        raw_ps = []
        pair_meta = []
        for i, j in all_pairs:
            _, pv = S.ttest_ind(arrays[i], arrays[j], equal_var=False, nan_policy="omit")
            raw_ps.append(float(pv) if np.isfinite(pv) else 1.0)
            pair_meta.append((i, j))
        adj_ps = _holm_adjust(raw_ps) if k > 2 else raw_ps
        if k == 2:
            res["omnibus_p"] = adj_ps[0]
        for (i, j), pv in zip(pair_meta, adj_ps):
            g1, g2 = valid_groups[i], valid_groups[j]
            res["pairwise"][(g1, g2)] = {
                "group1": g1,
                "group2": g2,
                "n1": int(len(arrays[i])),
                "n2": int(len(arrays[j])),
                "mean_diff": float(np.mean(arrays[j]) - np.mean(arrays[i])),
                "p_value": pv,
                "p_3sf": format_3sf(pv),
            }

    elif test == "mann_whitney":
        res["omnibus_name"] = "Mann-Whitney U" if k == 2 else "Pairwise Mann-Whitney U (Holm)"
        raw_ps = []
        pair_meta = []
        for i, j in all_pairs:
            try:
                _, pv = S.mannwhitneyu(arrays[i], arrays[j], alternative="two-sided")
                raw_ps.append(float(pv))
            except Exception:
                raw_ps.append(1.0)
            pair_meta.append((i, j))
        adj_ps = _holm_adjust(raw_ps) if k > 2 else raw_ps
        if k == 2:
            res["omnibus_p"] = adj_ps[0]
        for (i, j), pv in zip(pair_meta, adj_ps):
            g1, g2 = valid_groups[i], valid_groups[j]
            res["pairwise"][(g1, g2)] = {
                "group1": g1,
                "group2": g2,
                "n1": int(len(arrays[i])),
                "n2": int(len(arrays[j])),
                "mean_diff": float(np.mean(arrays[j]) - np.mean(arrays[i])),
                "p_value": pv,
                "p_3sf": format_3sf(pv),
            }

    return res


def resolve_plot_annotations(
    metric_stats: dict[str, Any],
    ordered_groups: list[str],
    selected_pairs: list[tuple[str, str]] | None = None,
    p_threshold: float = 0.15,
    p_format: str = "p_3sf",
    ns_mode: str = "hide",
    metric_overrides: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Decide which comparison brackets and labels to draw for one metric.

    `metric_overrides`: optional dict mapping `"group1||group2"` (or reversed) to:
        - `"auto"`    : follow global `p_threshold` and `ns_mode`
        - `"show_p"`  : force display of exact 3 s.f. p-value
        - `"show_ns"` : force display of "ns"
        - `"hide"`    : do not display this comparison on this metric
    """
    pw = metric_stats.get("pairwise", {})
    if not pw:
        return []

    pos = {g: i for i, g in enumerate(ordered_groups)}
    if selected_pairs:
        pairs_to_consider = [
            (a, b) for a, b in selected_pairs if a in pos and b in pos and a != b
        ]
    else:
        pairs_to_consider = suggest_meaningful_pairs(ordered_groups)

    overrides = metric_overrides or {}

    # Also include any pair explicitly forced to show in metric_overrides
    seen_set = {tuple(sorted((a, b), key=lambda g: pos[g])) for a, b in pairs_to_consider}
    for k_str, mode in overrides.items():
        if mode in ("show_p", "show_ns") and "||" in k_str:
            a, b = k_str.split("||", 1)
            if a in pos and b in pos and a != b:
                canon = tuple(sorted((a, b), key=lambda g: pos[g]))
                if canon not in seen_set:
                    seen_set.add(canon)
                    pairs_to_consider.append(canon)

    def _lookup(a: str, b: str):
        if (a, b) in pw:
            return pw[(a, b)]
        if (b, a) in pw:
            return pw[(b, a)]
        return None

    def _override_for(a: str, b: str) -> str:
        if pair_key(a, b) in overrides:
            return overrides[pair_key(a, b)]
        if pair_key(b, a) in overrides:
            return overrides[pair_key(b, a)]
        return "auto"

    # For smart_ns: determine if at least one selected pair is clearly significant
    has_sig = any(
        (_lookup(a, b) is not None and _lookup(a, b)["p_value"] < 0.05)
        for a, b in pairs_to_consider
    )

    annots: list[dict[str, Any]] = []
    for a, b in pairs_to_consider:
        rec = _lookup(a, b)
        if rec is None:
            continue
        p = float(rec["p_value"])
        if not np.isfinite(p):
            continue
        ov = _override_for(a, b)
        if ov == "hide":
            continue

        label: str | None = None
        if ov == "show_p":
            label = format_p_label(p, p_format=p_format, force_ns=False)
        elif ov == "show_ns":
            label = "ns"
        else:
            # auto rule
            if p <= p_threshold:
                label = format_p_label(p, p_format=p_format, force_ns=False)
            elif ns_mode == "show_all_p":
                label = format_p_label(p, p_format=p_format, force_ns=False)
            elif ns_mode == "show_all_ns":
                label = "ns"
            elif ns_mode == "smart_ns" and has_sig and p >= max(0.20, p_threshold):
                label = "ns"

        if label is not None:
            x1, x2 = sorted((pos[a], pos[b]))
            annots.append({
                "group1": ordered_groups[x1],
                "group2": ordered_groups[x2],
                "x1": x1,
                "x2": x2,
                "span": x2 - x1,
                "p_value": p,
                "label": label,
            })
    return annots


def draw_stat_brackets(
    ax,
    annotations: list[dict[str, Any]],
    data_top: float,
    data_bottom: float = 0.0,
    font_props=None,
    fontsize: float = 8.5,
    line_width: float = 0.9,
    color: str = "#222222",
) -> float:
    """Draw non-overlapping significance brackets cleanly stacked above data.

    Places non-overlapping short brackets side-by-side on the same tier
    (GraphPad Prism style) and stacks wider brackets on higher tiers.
    Returns the new upper y-limit applied to `ax`.
    """
    if not annotations:
        return ax.get_ylim()[1]

    # Sort by span (narrower pairs on lower tiers), then left-to-right
    items = sorted(annotations, key=lambda d: (d["span"], d["x1"], d["x2"]))

    # Assign horizontal tiers greedily so non-overlapping brackets share a row
    tiers: list[list[tuple[float, float]]] = []
    assigned: list[tuple[int, dict[str, Any]]] = []
    pad_x = 0.12  # minimal horizontal separation between adjacent brackets on same tier
    for item in items:
        x1, x2 = float(item["x1"]), float(item["x2"])
        placed = -1
        for ti, intervals in enumerate(tiers):
            if all((x2 + pad_x <= a) or (x1 - pad_x >= b) for a, b in intervals):
                intervals.append((x1, x2))
                placed = ti
                break
        if placed < 0:
            placed = len(tiers)
            tiers.append([(x1, x2)])
        assigned.append((placed, item))

    y_span = max(data_top - data_bottom, abs(data_top) * 0.25, 1.0)
    base_offset = 0.055 * y_span
    tier_step = 0.115 * y_span
    tick_h = 0.022 * y_span
    text_gap = 0.015 * y_span

    max_y = data_top
    for tier, item in assigned:
        x1, x2 = float(item["x1"]), float(item["x2"])
        y = data_top + base_offset + tier * tier_step
        ax.plot(
            [x1, x1, x2, x2],
            [y, y + tick_h, y + tick_h, y],
            color=color,
            lw=line_width,
            clip_on=False,
            zorder=5,
        )
        kw: dict[str, Any] = {
            "ha": "center",
            "va": "bottom",
            "color": color,
            "zorder": 6,
            "clip_on": False,
        }
        if font_props is not None:
            fp = font_props.copy()
            fp.set_size(fontsize)
            kw["fontproperties"] = fp
        else:
            kw["fontsize"] = fontsize
        ax.text((x1 + x2) / 2.0, y + tick_h + text_gap, item["label"], **kw)
        max_y = max(max_y, y + tick_h + text_gap + 0.08 * y_span)

    cur_lo, cur_hi = ax.get_ylim()
    new_hi = max(cur_hi, max_y + 0.04 * y_span)
    ax.set_ylim(cur_lo, new_hi)
    return new_hi
