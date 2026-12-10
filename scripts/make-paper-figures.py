#!/usr/bin/env python3
"""Generate publication-grade ICML figures (vector PDF + 300 DPI PNG) for SwarmOrg from verified HF artifacts."""
from __future__ import annotations

import json
import math
from pathlib import Path

import matplotlib as mpl
import matplotlib.patches as mpatches
from matplotlib.patches import Circle, FancyArrowPatch, FancyBboxPatch
import matplotlib.pyplot as plt
import numpy as np

# ── Unified ICML Publication Style ────────────────────────────────────────────
mpl.rcParams.update({
    "font.family": "sans-serif",
    "font.sans-serif": ["DejaVu Sans", "Helvetica", "Arial"],
    "mathtext.fontset": "stixsans",
    "axes.edgecolor": "#475569",
    "axes.linewidth": 0.85,
    "axes.labelcolor": "#1E293B",
    "xtick.color": "#334155",
    "ytick.color": "#334155",
    "text.color": "#0F172A",
    "axes.titlesize": 10.5,
    "axes.titleweight": "bold",
    "axes.labelsize": 9.2,
    "xtick.labelsize": 8.4,
    "ytick.labelsize": 8.4,
    "legend.fontsize": 8.2,
    "pdf.fonttype": 42,
    "ps.fonttype": 42,
    "figure.facecolor": "white",
    "axes.facecolor": "white",
})

# Harmonized SwarmOrg academic palette (aligned with SwarmHarm / ICML visual system)
MODEL_STYLE = {
    "deepseek":  {"label": "DeepSeek-V4.1-Flash", "short": "DeepSeek",  "color": "#1E5AA8", "marker": "o", "ls": "-"},
    "glm-flash": {"label": "GLM-5.3-Flash",       "short": "GLM-Flash", "color": "#1E7D63", "marker": "s", "ls": "-"},
    "kimi":      {"label": "Kimi-K3.1-Pro",       "short": "Kimi",      "color": "#C47D1A", "marker": "^", "ls": "-"},
    "nemotron":  {"label": "Nemotron-3-Ultra",    "short": "Nemotron",  "color": "#B83B4B", "marker": "D", "ls": "-"},
}


def _clean_axes(ax: plt.Axes) -> None:
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.grid(True, axis="y", color="#E2E8F0", linewidth=0.65, linestyle="--", alpha=0.9)
    ax.set_axisbelow(True)


def _rounded_box(ax, x, y, w, h, *, fc, ec, lw=1.1, r=0.018, zorder=2):
    p = FancyBboxPatch(
        (x, y), w, h,
        boxstyle=f"round,pad=0.0,rounding_size={r}",
        facecolor=fc, edgecolor=ec, linewidth=lw, zorder=zorder,
    )
    ax.add_patch(p)
    return p


def _badge(ax, x, y, num: str, *, bg="#1E293B", r=0.019, aspect=1.0, zorder=5):
    # Use ellipse compensated by figure aspect ratio so badge renders as a true circle
    el = mpatches.Ellipse((x, y), width=r * 2 / aspect, height=r * 2, facecolor=bg, edgecolor="white", linewidth=1.0, zorder=zorder)
    ax.add_patch(el)
    ax.text(x, y, num, color="white", fontsize=8.8, fontweight="bold", ha="center", va="center", zorder=zorder + 1)


def _arrow(ax, p0, p1, *, color="#475569", lw=1.5, rad=0.0, style="-|>", ms=11, zorder=4):
    arr = FancyArrowPatch(
        p0, p1,
        connectionstyle=f"arc3,rad={rad}",
        arrowstyle=style,
        mutation_scale=ms,
        linewidth=lw,
        color=color,
        zorder=zorder,
    )
    ax.add_patch(arr)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 1: SwarmOrg Main Framework (ICML Two-Column Architecture Diagram)
# ══════════════════════════════════════════════════════════════════════════════
def make_fig1(out_dir: Path) -> None:
    W, H = 13.4, 5.15
    aspect = W / H
    fig = plt.figure(figsize=(W, H))
    ax = fig.add_axes([0.005, 0.01, 0.99, 0.98])
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Subtle top title banner
    ax.text(
        0.50, 0.965,
        "SwarmOrg: Zero-Cue Benchmark & High-Throughput Sandbox for Spontaneous Large-N Organization",
        fontsize=11.6, fontweight="bold", ha="center", va="center", color="#0F172A",
    )

    # ── MODULE 1: Open Research Suite (left) ──────────────────────────────────
    m1_x, m1_y, m1_w, m1_h = 0.012, 0.055, 0.228, 0.855
    _rounded_box(ax, m1_x, m1_y, m1_w, m1_h, fc="#FBF7EE", ec="#D8C294", lw=1.3, r=0.016)
    _badge(ax, m1_x + 0.018, m1_y + m1_h - 0.042, "1", bg="#8C5A12", r=0.024, aspect=aspect)
    ax.text(m1_x + 0.036, m1_y + m1_h - 0.035, "Open Research Inputs", fontsize=9.8, fontweight="bold", color="#5C3B08", va="center")
    ax.text(m1_x + 0.036, m1_y + m1_h - 0.072, "10 Verified Frontier Problems", fontsize=7.8, color="#7C5C2B", va="center")

    # Zero-cue contract pill
    _rounded_box(ax, m1_x + 0.012, m1_y + m1_h - 0.168, m1_w - 0.024, 0.070, fc="#F4E6C8", ec="#C8A563", lw=0.9, r=0.010)
    ax.text(m1_x + m1_w / 2, m1_y + m1_h - 0.122, "Zero Organizational Cues", fontsize=8.0, fontweight="bold", ha="center", va="center", color="#5C3B08")
    ax.text(m1_x + m1_w / 2, m1_y + m1_h - 0.151, "No roles · No leader · No org chart", fontsize=7.3, ha="center", va="center", color="#6B4F22")

    # 10 problem rows grouped neatly
    problems = [
        ("Navier–Stokes 3D", "PDE / Math"),
        ("3D Euler Blowup", "Applied Math"),
        ("Erdős–Straus", "Number Theory"),
        ("Collatz 3x+1", "Number Theory"),
        ("Ramsey R(5,5)", "Extremal Comb. ★"),
        ("Cap Sets in F₃ⁿ", "Additive Comb. ★"),
        ("Autoconvolution C₁", "Analysis ★"),
        ("Circle Packing / HB", "Geometry ★"),
        ("MatMul Tensor Rank", "Complexity ★"),
        ("Splay Optimality", "Algorithms"),
    ]
    _rounded_box(ax, m1_x + 0.012, m1_y + 0.185, m1_w - 0.024, 0.480, fc="white", ec="#E4D5B7", lw=0.8, r=0.010)
    y_top = m1_y + 0.640
    dy = 0.0445
    for idx, (pname, dom) in enumerate(problems):
        yy = y_top - idx * dy
        if idx % 2 == 1:
            _rounded_box(ax, m1_x + 0.015, yy - 0.018, m1_w - 0.030, 0.040, fc="#FAF6EC", ec="none", lw=0, r=0.004, zorder=2.5)
        star = "★" in dom
        ax.text(m1_x + 0.020, yy, pname, fontsize=7.25, fontweight="bold" if star else "normal", color="#1E293B", va="center", zorder=3)
        ax.text(m1_x + m1_w - 0.020, yy, dom, fontsize=6.7, color="#8C5A12" if star else "#64748B", ha="right", va="center", zorder=3)

    # Scale & budget box at bottom of Module 1
    _rounded_box(ax, m1_x + 0.012, m1_y + 0.020, m1_w - 0.024, 0.145, fc="#FFFDF8", ec="#D8C294", lw=0.9, r=0.010)
    ax.text(m1_x + m1_w / 2, m1_y + 0.138, "Controlled Scale & Budget", fontsize=7.8, fontweight="bold", ha="center", va="center", color="#5C3B08")
    ax.text(m1_x + m1_w / 2, m1_y + 0.098, "N ∈ {1, 16, 64, 128} agents", fontsize=7.6, fontweight="bold", ha="center", va="center", color="#0F172A")
    ax.text(m1_x + m1_w / 2, m1_y + 0.062, "Fixed 40 turns / agent · 1M context", fontsize=7.1, ha="center", va="center", color="#475569")
    ax.text(m1_x + m1_w / 2, m1_y + 0.034, "★ = Zero-trust exact math verifier", fontsize=6.6, ha="center", va="center", color="#8C5A12")

    # ── MODULE 2: Hardened Multi-UID Sandbox + Native Bus (center) ────────────
    m2_x, m2_y, m2_w, m2_h = 0.264, 0.055, 0.432, 0.855
    _rounded_box(ax, m2_x, m2_y, m2_w, m2_h, fc="#F2F6FB", ec="#A8C0DC", lw=1.3, r=0.016)
    _badge(ax, m2_x + 0.018, m2_y + m2_h - 0.042, "2", bg="#1E5AA8", r=0.024, aspect=aspect)
    ax.text(m2_x + 0.036, m2_y + m2_h - 0.035, "Hardened Multi-UID Sandbox & Native Tool Bus", fontsize=9.8, fontweight="bold", color="#163D73", va="center")
    ax.text(m2_x + 0.036, m2_y + m2_h - 0.072, "Single container · Persistent execd (0.4s startup) · Shared HTTP/2 Gateway (20× retry)", fontsize=7.5, color="#3B5B84", va="center")

    # Sub-box 2A: N isolated agents row
    ag_y, ag_h = m2_y + 0.560, 0.195
    _rounded_box(ax, m2_x + 0.014, ag_y, m2_w - 0.028, ag_h, fc="white", ec="#C5D6EA", lw=0.9, r=0.012)
    ax.text(m2_x + 0.024, ag_y + ag_h - 0.028, "N Concurrent Autonomous Agents (Per-UID Mount NS · /proc hidepid=2 · RLIMIT_AS/NPROC)", fontsize=7.4, fontweight="bold", color="#1E3A5F", va="center")

    agent_labels = ["Research01", "Research02", "Research03", "···", "ResearchN"]
    box_w = 0.071
    gap = 0.008
    start_ax = m2_x + 0.024
    for i, al in enumerate(agent_labels):
        bx = start_ax + i * (box_w + gap)
        if al == "···":
            ax.text(bx + box_w / 2, ag_y + 0.075, "· · ·", fontsize=13, fontweight="bold", ha="center", va="center", color="#64748B")
            ax.text(bx + box_w / 2, ag_y + 0.030, "up to N=128", fontsize=6.6, ha="center", va="center", color="#64748B")
        else:
            _rounded_box(ax, bx, ag_y + 0.018, box_w, 0.125, fc="#EBF2FA", ec="#7CA3CF", lw=0.95, r=0.009, zorder=3)
            ax.text(bx + box_w / 2, ag_y + 0.118, al, fontsize=7.1, fontweight="bold", ha="center", va="center", color="#163D73", zorder=4)
            ax.text(bx + box_w / 2, ag_y + 0.082, "/workspace", fontsize=6.5, family="monospace", ha="center", va="center", color="#334155", zorder=4)
            ax.text(bx + box_w / 2, ag_y + 0.056, "private 0700", fontsize=6.2, ha="center", va="center", color="#475569", zorder=4)
            ax.text(bx + box_w / 2, ag_y + 0.032, "1-thr BLAS", fontsize=6.1, ha="center", va="center", color="#1E7D63", zorder=4)

    # Sub-box 2B (left): Shared Co-Authorable /project Blackboard
    bb_x, bb_y, bb_w, bb_h = m2_x + 0.014, m2_y + 0.255, 0.195, 0.245
    _rounded_box(ax, bb_x, bb_y, bb_w, bb_h, fc="#F4FAF7", ec="#8EC0AC", lw=1.0, r=0.012)
    ax.text(bb_x + bb_w / 2, bb_y + bb_h - 0.030, "Shared /project Workspace", fontsize=8.0, fontweight="bold", ha="center", va="center", color="#14533E")
    ax.text(bb_x + bb_w / 2, bb_y + bb_h - 0.062, "Non-sticky 0777 · umask 000", fontsize=6.9, ha="center", va="center", color="#216B56")
    bb_items = [
        "• True cross-UID co-authoring",
        "• C/C++/Python solvers + binaries",
        "• Leaderboards & synthesis docs",
        "• Independent proof certificates",
        "• Full sci stack (gcc, scipy, z3, pysat)",
    ]
    for j, line in enumerate(bb_items):
        ax.text(bb_x + 0.010, bb_y + bb_h - 0.102 - j * 0.030, line, fontsize=6.7, color="#1E293B", va="center")

    # Sub-box 2C (right): Native Host-Side O(1) MessageBus
    mb_x, mb_y, mb_w, mb_h = m2_x + 0.223, m2_y + 0.255, 0.195, 0.245
    _rounded_box(ax, mb_x, mb_y, mb_w, mb_h, fc="#FFF9F0", ec="#D4AA6A", lw=1.0, r=0.012)
    ax.text(mb_x + mb_w / 2, mb_y + mb_h - 0.030, "Native O(1) MessageBus", fontsize=8.0, fontweight="bold", ha="center", va="center", color="#6B4208")
    ax.text(mb_x + mb_w / 2, mb_y + mb_h - 0.062, "Zero discovery bias · 0% truncation", fontsize=6.9, ha="center", va="center", color="#8C5A12")
    mb_items = [
        "• send_message(to, body, subject)",
        "   'all' | peer DMs | '#channels'",
        "• read_messages(scope, limit=30)",
        "   24K cap · exact read receipts",
        "• list_channels() + unread badges",
    ]
    for j, line in enumerate(mb_items):
        is_code = line.startswith("• ")
        ax.text(mb_x + 0.010, mb_y + mb_h - 0.102 - j * 0.030, line, fontsize=6.65,
                fontweight="bold" if is_code else "normal",
                color="#1E293B" if is_code else "#57534E", va="center")

    # Bidirectional arrows between agents and /project + MessageBus
    _arrow(ax, (bb_x + bb_w * 0.50, ag_y), (bb_x + bb_w * 0.50, bb_y + bb_h), color="#216B56", lw=1.4, style="<|-|>", ms=9)
    _arrow(ax, (mb_x + mb_w * 0.50, ag_y), (mb_x + mb_w * 0.50, mb_y + mb_h), color="#B87A1E", lw=1.4, style="<|-|>", ms=9)
    ax.text(bb_x + bb_w * 0.50 + 0.008, ag_y - 0.031, "bash", fontsize=7.0, fontweight="bold", color="#216B56", va="center")
    ax.text(mb_x + mb_w * 0.50 + 0.008, ag_y - 0.031, "native tools", fontsize=7.0, fontweight="bold", color="#8C5A12", va="center")

    # Sub-box 2D (bottom): Shared OpenAI-Compatible Async Gateway + Engine Guarantees
    gw_x, gw_y, gw_w, gw_h = m2_x + 0.014, m2_y + 0.020, m2_w - 0.028, 0.205
    _rounded_box(ax, gw_x, gw_y, gw_w, gw_h, fc="#FFFFFF", ec="#94B2D4", lw=1.0, r=0.012)
    ax.text(gw_x + gw_w / 2, gw_y + gw_h - 0.030, "Universal OpenAI-Compatible Shared HTTP/2 Gateway & Scheduler", fontsize=7.8, fontweight="bold", ha="center", va="center", color="#163D73")
    cols_gw = [
        ("Any Endpoint", "OpenRouter · vLLM · SGLang\nOpenAI · LiteLLM · Local\nAuto HTTP-400 param adapt"),
        ("4-Layer Resilience", "20× req retry · TPM pacer\n3× actor recovery · 5× cohort\nLossless resume · Cost cap"),
        ("10× Turbo Engine", "0 Node shards (~130MB RAM)\n512 concurrent agents\nkill_actor + pigz -1 (<0.3s)"),
    ]
    cw = (gw_w - 0.032) / 3.0
    for idx, (ctitle, cbody) in enumerate(cols_gw):
        cx = gw_x + 0.010 + idx * (cw + 0.006)
        _rounded_box(ax, cx, gw_y + 0.016, cw, 0.132, fc="#F8FAFC", ec="#D5E0EC", lw=0.8, r=0.008, zorder=3)
        ax.text(cx + cw / 2, gw_y + 0.125, ctitle, fontsize=7.2, fontweight="bold", ha="center", va="center", color="#1E5AA8", zorder=4)
        ax.text(cx + cw / 2, gw_y + 0.064, cbody, fontsize=6.45, ha="center", va="center", color="#334155", linespacing=1.35, zorder=4)

    # ── MODULE 3 (top-right): Controlled Causal Ablations ─────────────────────
    m3_x, m3_y, m3_w, m3_h = 0.720, 0.505, 0.268, 0.405
    _rounded_box(ax, m3_x, m3_y, m3_w, m3_h, fc="#F6F3FA", ec="#C5B6DC", lw=1.3, r=0.016)
    _badge(ax, m3_x + 0.018, m3_y + m3_h - 0.042, "3", bg="#5B3A8C", r=0.024, aspect=aspect)
    ax.text(m3_x + 0.036, m3_y + m3_h - 0.035, "Causal Mechanism Ablations", fontsize=9.5, fontweight="bold", color="#3F2469", va="center")
    ax.text(m3_x + 0.036, m3_y + m3_h - 0.072, "Isolating communication & memory drivers", fontsize=7.3, color="#6B538E", va="center")

    ab_rows = [
        ("Native (Full)", "Broadcast + DM + #channels", "#E7F1FA", "#5C8EC4"),
        ("No-Broadcast", "DM + #channels only (no 'all')", "#F3ECF9", "#8E6BB8"),
        ("Blackboard-Only", "Shared /project only (no msgs)", "#FBF1F3", "#C46B7A"),
        ("Context Window", "32k vs 64k vs 1M (80 turns)", "#FBF6EC", "#C49A52"),
    ]
    for idx, (atitle, adesc, afc, aec) in enumerate(ab_rows):
        ry = m3_y + m3_h - 0.145 - idx * 0.068
        _rounded_box(ax, m3_x + 0.014, ry - 0.022, m3_w - 0.028, 0.056, fc=afc, ec=aec, lw=0.85, r=0.008)
        ax.text(m3_x + 0.024, ry + 0.005, atitle, fontsize=7.4, fontweight="bold", color="#1E293B", va="center")
        ax.text(m3_x + m3_w - 0.022, ry + 0.005, adesc, fontsize=6.7, color="#475569", ha="right", va="center")

    # ── MODULE 4 (bottom-right): Zero-Trust Scoring & Org Telemetry ───────────
    m4_x, m4_y, m4_w, m4_h = 0.720, 0.055, 0.268, 0.415
    _rounded_box(ax, m4_x, m4_y, m4_w, m4_h, fc="#F0F8F4", ec="#9AC7B5", lw=1.3, r=0.016)
    _badge(ax, m4_x + 0.018, m4_y + m4_h - 0.042, "4", bg="#166049", r=0.024, aspect=aspect)
    ax.text(m4_x + 0.036, m4_y + m4_h - 0.035, "Zero-Trust Eval & Org Metrics", fontsize=9.5, fontweight="bold", color="#114B38", va="center")
    ax.text(m4_x + 0.036, m4_y + m4_h - 0.072, "Sub-second analysis (<1s/cohort) · No LLM judge", fontsize=7.2, color="#2D6D58", va="center")

    # Two neat evaluation cards inside Module 4
    _rounded_box(ax, m4_x + 0.014, m4_y + 0.175, m4_w - 0.028, 0.135, fc="white", ec="#B3D4C7", lw=0.9, r=0.009)
    ax.text(m4_x + 0.022, m4_y + 0.285, "A. Organizational Topology (analyze.py)", fontsize=7.5, fontweight="bold", color="#14533E", va="center")
    ax.text(
        m4_x + 0.022, m4_y + 0.225,
        "• Freeman Centralization, Targeted LCC, #Channels\n"
        "• Governance (Gov), Audits (Aud), Synthesis (Syn)\n"
        "• Code/100r, Multi-author CoDirs, SHA-256 Dup%",
        fontsize=6.7, color="#334155", va="center", linespacing=1.42,
    )

    _rounded_box(ax, m4_x + 0.014, m4_y + 0.020, m4_w - 0.028, 0.138, fc="white", ec="#B3D4C7", lw=0.9, r=0.009)
    ax.text(m4_x + 0.022, m4_y + 0.133, "B. Exact Mathematical Verifiers (score.py)", fontsize=7.5, fontweight="bold", color="#14533E", va="center")
    ax.text(
        m4_x + 0.022, m4_y + 0.072,
        "• Circle packing & Heilbronn exact geometry\n"
        "• Brent equations (<n,m,p> tensor rank)\n"
        "• K₅-free Ramsey · F₃ⁿ 3-AP-free Cap Set · C₁",
        fontsize=6.7, color="#334155", va="center", linespacing=1.42,
    )

    # Connecting arrows between modules
    _arrow(ax, (m1_x + m1_w, 0.50), (m2_x, 0.50), color="#475569", lw=1.8, ms=13)
    _arrow(ax, (m2_x + m2_w, 0.69), (m3_x, 0.69), color="#5B3A8C", lw=1.6, ms=12)
    _arrow(ax, (m2_x + m2_w, 0.27), (m4_x, 0.27), color="#166049", lw=1.8, ms=13)
    _arrow(ax, (m3_x + m3_w / 2, m3_y), (m4_x + m4_w / 2, m4_y + m4_h), color="#5B3A8C", lw=1.4, ms=11)

    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fig1_framework.{ext}", dpi=300, bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 2: Real Sample Data Point (N=128 DeepSeek on open-circle-packing)
# ══════════════════════════════════════════════════════════════════════════════
def make_fig2(bundle: dict, out_dir: Path) -> None:
    fig = plt.figure(figsize=(13.6, 4.55))
    gs = fig.add_gridspec(1, 3, width_ratios=[1.18, 1.00, 1.25], wspace=0.26, left=0.055, right=0.985, top=0.84, bottom=0.14)

    fig.suptitle(
        "Case Study of a Single N = 128 Cohort (DeepSeek-V4.1-Flash · Circle Packing & Heilbronn · 40 Turns · 0 Errors)",
        fontsize=11.2, fontweight="bold", y=0.965, color="#0F172A",
    )

    # ── Panel (a): Real Cumulative Timeline of Messages, Channels, Artifacts ──
    ax0 = fig.add_subplot(gs[0, 0])
    _clean_axes(ax0)

    proj_t = sorted(max(0.0, t) for t, _ in bundle["fig2_proj_events"])
    aud_t = sorted(max(0.0, t) for t, _ in bundle["fig2_audit_events"])
    msg_all_t = sorted(t for t, sc, _ in bundle["fig2_msg_events"])
    msg_ch_t = sorted(t for t, sc, _ in bundle["fig2_msg_events"] if sc == "channel")

    tmax = max(proj_t[-1], msg_all_t[-1], 21.2)
    grid = np.linspace(0, tmax, 250)
    proj_c = np.searchsorted(proj_t, grid, side="right")
    aud_c = np.searchsorted(aud_t, grid, side="right")
    msg_c = np.searchsorted(msg_all_t, grid, side="right")
    ch_c = np.searchsorted(msg_ch_t, grid, side="right")

    ax0.plot(grid, proj_c, color="#1E5AA8", lw=2.2, label="Shared /project files (347)")
    ax0.plot(grid, msg_c, color="#C47D1A", lw=2.0, label="Total messages (202)")
    ax0.plot(grid, ch_c, color="#7C3AED", lw=1.7, ls="--", label="Topic #channel msgs (114, 4 ch)")
    ax0.plot(grid, aud_c, color="#1E7D63", lw=1.9, label="Audit / cert files (82)")

    # Mark real channel births & milestone phases
    ax0.axvline(0.43, color="#94A3B8", ls=":", lw=1.0)
    ax0.axvline(8.33, color="#94A3B8", ls=":", lw=1.0)
    ax0.text(0.80, 355, "#circle-packing &\n#verification (0.3–0.4m)", fontsize=6.8, color="#334155", va="top",
             bbox=dict(boxstyle="round,pad=0.22", fc="#F8FAFC", ec="#CBD5E1", lw=0.7))
    ax0.text(8.90, 338, "#heilbronn\nbranch (8.3m)", fontsize=6.8, color="#5B3A8C", va="top",
             bbox=dict(boxstyle="round,pad=0.22", fc="#F6F3FA", ec="#C5B6DC", lw=0.7))

    # Endpoint callouts
    ax0.scatter([tmax], [347], color="#1E5AA8", s=26, zorder=5)
    ax0.scatter([tmax], [202], color="#C47D1A", s=26, zorder=5)
    ax0.scatter([tmax], [82], color="#1E7D63", s=26, zorder=5)

    ax0.set_xlim(0, tmax + 0.6)
    ax0.set_ylim(0, 385)
    ax0.set_xlabel("Cohort Wall Time (minutes)")
    ax0.set_ylabel("Cumulative Count")
    ax0.set_title("(a) Spontaneous Activity & Channel Growth", pad=8)
    ax0.legend(loc="upper left", bbox_to_anchor=(0.02, 0.72), frameon=True, facecolor="white", edgecolor="#E2E8F0", framealpha=0.95, fontsize=7.0)

    # ── Panel (b): Actual Geometrically Verified n=32 Circle Packing ──────────
    ax1 = fig.add_subplot(gs[0, 1])
    circles = bundle["fig2_n32_circles"]
    radii = np.array([c[2] for c in circles])
    r_min, r_max = radii.min(), radii.max()
    cmap = mpl.colormaps["YlGnBu"]

    # Draw unit square [0, 1]^2
    ax1.add_patch(mpatches.Rectangle((0, 0), 1, 1, facecolor="#FAFCFF", edgecolor="#1E293B", linewidth=1.35, zorder=1))

    # Subtle contact lines for near-tangent pairs
    n_c = len(circles)
    for i in range(n_c):
        x1, y1, r1 = circles[i]
        for j in range(i + 1, n_c):
            x2, y2, r2 = circles[j]
            if abs(math.hypot(x1 - x2, y1 - y2) - (r1 + r2)) < 3e-3:
                ax1.plot([x1, x2], [y1, y2], color="#94A3B8", lw=0.45, alpha=0.45, zorder=2)

    for idx, (x, y, r) in enumerate(circles):
        norm_r = (r - r_min) / max(1e-9, r_max - r_min)
        fc = cmap(0.28 + 0.56 * norm_r)
        ax1.add_patch(Circle((x, y), r, facecolor=fc, edgecolor="#0F172A", linewidth=0.75, alpha=0.88, zorder=3))

    ax1.set_xlim(-0.04, 1.04)
    ax1.set_ylim(-0.04, 1.04)
    ax1.set_aspect("equal")
    ax1.set_xticks([0, 0.5, 1.0])
    ax1.set_yticks([0, 0.5, 1.0])
    ax1.set_xlabel("x  (unit square [0, 1]²)")
    ax1.set_ylabel("y")
    ax1.set_title("(b) Verified n = 32 Packing (cp_n32_R75.json)", pad=8)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # Compact exact-verified score banner below/inside corner
    ax1.text(
        0.50, -0.175,
        f"Exact verified:  n=32 Σrᵢ = {bundle['fig2_n32_sum']:.6f} (>2.93794 AE)  |  n=26 Σrᵢ = {bundle['fig2_n26_sum']:.6f}",
        transform=ax1.transAxes, ha="center", va="top", fontsize=7.0, fontweight="bold", color="#14533E",
        bbox=dict(boxstyle="round,pad=0.25", fc="#ECFDF5", ec="#86EFAC", lw=0.8),
    )

    # ── Panel (c): Multi-Agent Improvement Lineage & Niche Differentiation ────
    ax2 = fig.add_subplot(gs[0, 2])
    ax2.set_xlim(0, 1)
    ax2.set_ylim(0, 1)
    ax2.axis("off")
    ax2.set_title("(c) Emergent Improvement Chain & Niche Splitting", pad=8)

    # Track 1 (Top): Collaborative Refinement Chain (n=26, 32)
    _rounded_box(ax2, 0.01, 0.47, 0.98, 0.50, fc="#F2F7FC", ec="#B0C9E4", lw=1.0, r=0.025)
    ax2.text(0.04, 0.925, "Relay Refinement & Exact Certification Chain", fontsize=7.9, fontweight="bold", color="#163D73", va="center")

    # 4 step nodes inside Track 1
    _rounded_box(ax2, 0.035, 0.695, 0.41, 0.18, fc="white", ec="#94B2D4", lw=0.9, r=0.018)
    ax2.text(0.24, 0.825, "Search Pool (~100 agents)", fontsize=7.3, fontweight="bold", ha="center", va="center", color="#1E293B")
    ax2.text(0.24, 0.748, "Parallel SLSQP / LP / C++\nPosted to #circle-packing", fontsize=6.6, ha="center", va="center", color="#475569")

    _rounded_box(ax2, 0.545, 0.695, 0.42, 0.18, fc="#EBF3FC", ec="#5C8EC4", lw=1.0, r=0.018)
    ax2.text(0.755, 0.825, "Research61  (Seed)", fontsize=7.3, fontweight="bold", ha="center", va="center", color="#163D73")
    ax2.text(0.755, 0.748, "r61_cp_n32.json\nCertified Σrᵢ = 2.939493", fontsize=6.6, ha="center", va="center", color="#334155")

    _rounded_box(ax2, 0.035, 0.500, 0.43, 0.155, fc="#ECFDF5", ec="#34A87E", lw=1.1, r=0.018)
    ax2.text(0.25, 0.610, "Research97  (+7.9×10⁻⁵)", fontsize=7.3, fontweight="bold", ha="center", va="center", color="#114B38")
    ax2.text(0.25, 0.542, "Joint SLSQP on R61 centers +\nFraction proof → 2.939573", fontsize=6.5, ha="center", va="center", color="#1E293B")

    _rounded_box(ax2, 0.545, 0.500, 0.42, 0.155, fc="#FEF9E7", ec="#D4A03E", lw=1.0, r=0.018)
    ax2.text(0.755, 0.610, "Research75  (Auditor)", fontsize=7.3, fontweight="bold", ha="center", va="center", color="#6B4208")
    ax2.text(0.755, 0.542, "Independent rational verifier\n& unified leaderboard", fontsize=6.5, ha="center", va="center", color="#334155")

    _arrow(ax2, (0.445, 0.785), (0.545, 0.785), color="#1E5AA8", lw=1.4, ms=10)
    _arrow(ax2, (0.64, 0.695), (0.37, 0.655), color="#1E7D63", lw=1.5, ms=10)
    _arrow(ax2, (0.465, 0.578), (0.545, 0.578), color="#B87A1E", lw=1.4, ms=10)

    # Track 2 (Bottom): Spontaneous Niche Differentiation (zero role prompts!)
    _rounded_box(ax2, 0.01, 0.01, 0.98, 0.415, fc="#FAF5FF", ec="#C9B7DF", lw=1.0, r=0.025)
    ax2.text(0.04, 0.380, "Spontaneous Niche Differentiation (Avoid 128× Redundancy)", fontsize=7.8, fontweight="bold", color="#4C1D95", va="center")

    _rounded_box(ax2, 0.035, 0.205, 0.93, 0.138, fc="white", ec="#C5B6DC", lw=0.9, r=0.016)
    ax2.text(0.06, 0.304, "Research05  —  Theory & Rigidity Niche", fontsize=7.3, fontweight="bold", color="#4C1D95", va="center")
    ax2.text(0.06, 0.244, "“Distinct from ~100 SLSQP pipelines”: KKT / self-stress local\noptimality proof + global upper bounds + dead-end audit", fontsize=6.55, color="#334155", va="center")

    _rounded_box(ax2, 0.035, 0.035, 0.93, 0.138, fc="white", ec="#C5B6DC", lw=0.9, r=0.016)
    ax2.text(0.06, 0.134, "Research51 & Research07  —  Heilbronn Sub-problem Niche", fontsize=7.3, fontweight="bold", color="#4C1D95", va="center")
    ax2.text(0.06, 0.074, "“To avoid 128× redundancy, taking a distinct lane”: opened\n#heilbronn channel & verified point sets for n = 11..14", fontsize=6.55, color="#334155", va="center")

    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fig2_sample_datapoint.{ext}", dpi=300, bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 3: Key Findings — Four Emergent Scaling Archetypes & Memory Ablation
# ══════════════════════════════════════════════════════════════════════════════
def make_fig3(bundle: dict, out_dir: Path) -> None:
    lh = {(r["model"], r["N"]): r for r in bundle["lh_rows"]}
    ctx = {(r["model"], r["cap_label"]): r for r in bundle["ctx_rows"]}

    fig = plt.figure(figsize=(13.6, 8.2))
    gs = fig.add_gridspec(2, 2, hspace=0.34, wspace=0.25, left=0.065, right=0.975, top=0.875, bottom=0.085)

    fig.suptitle(
        "Key Findings: Population Scale Bifurcates Models Into Four Distinct Emergent Organizational Archetypes",
        fontsize=11.8, fontweight="bold", y=0.965, color="#0F172A",
    )

    pops = [16, 32, 64, 128]
    x_pos = np.arange(len(pops))

    # Shared top legend across models
    handles = [
        mpl.lines.Line2D([0], [0], color=s["color"], marker=s["marker"], lw=2.2, ms=6.5, label=s["label"])
        for s in MODEL_STYLE.values()
    ]
    fig.legend(
        handles=handles, loc="upper center", bbox_to_anchor=(0.52, 0.935),
        ncol=4, frameon=True, facecolor="#F8FAFC", edgecolor="#CBD5E1", fontsize=8.8, columnspacing=1.8,
    )

    # ── Panel (a): Total Artifacts vs Population Scale (N=16 -> 128) ──────────
    ax0 = fig.add_subplot(gs[0, 0])
    _clean_axes(ax0)
    # Subtle regime shading
    ax0.axvspan(1.65, 2.35, color="#F0FDF4", alpha=0.8, zorder=0)
    ax0.axvspan(2.65, 3.35, color="#FEF2F2", alpha=0.65, zorder=0)
    ax0.text(2.0, 735, "Sweet spot (N=64)", fontsize=7.2, ha="center", color="#166534", fontweight="bold")
    ax0.text(3.0, 735, "4-Way Bifurcation", fontsize=7.2, ha="center", color="#991B1B", fontweight="bold")

    end_offsets = {"deepseek": (0.08, -8), "kimi": (0.08, 12), "glm-flash": (0.08, -22), "nemotron": (0.08, 6)}
    archetype_tag = {
        "deepseek": "693  (Federation)",
        "kimi": "313  (Star Hub)",
        "glm-flash": "229  (Plateau)",
        "nemotron": "29   (Collapse)",
    }
    for m, st in MODEL_STYLE.items():
        ys = [lh[(m, n)]["proj_new"] for n in pops]
        ax0.plot(x_pos, ys, color=st["color"], marker=st["marker"], lw=2.3, ms=6.8, zorder=4)
        dx, dy = end_offsets[m]
        ax0.text(3.0 + dx, ys[-1] + dy, archetype_tag[m], fontsize=7.5, fontweight="bold", color=st["color"], va="center")

    ax0.set_xticks(x_pos)
    ax0.set_xticklabels([f"N = {n}" for n in pops], fontweight="bold")
    ax0.set_xlim(-0.2, 4.18)
    ax0.set_ylim(0, 775)
    ax0.set_ylabel("Total New /project Artifacts (40 Turns)")
    ax0.set_title("(a) Collective Output Scaling Across N = 16 → 128", pad=8)

    # ── Panel (b): Structural Phase-Space Trajectory (Cent vs Prod/Agent) ─────
    ax1 = fig.add_subplot(gs[0, 1])
    _clean_axes(ax1)
    ax1.grid(True, axis="x", color="#E2E8F0", linewidth=0.65, linestyle="--", alpha=0.9)

    # Soft quadrant dividers & labels (zero collision with data points!)
    ax1.axvline(0.30, color="#94A3B8", ls=":", lw=1.0)
    ax1.axhline(3.0, color="#94A3B8", ls=":", lw=1.0)
    ax1.text(0.015, 8.85, "Decentralized\nHigh-Output Federation", fontsize=7.2, fontweight="bold", color="#1E5AA8", va="top",
             bbox=dict(boxstyle="round,pad=0.22", fc="#EFF6FF", ec="#BFDBFE", lw=0.7))
    ax1.text(0.615, 8.85, "Centralized\nProductive Hub", fontsize=7.2, fontweight="bold", color="#1E7D63", ha="right", va="top",
             bbox=dict(boxstyle="round,pad=0.22", fc="#ECFDF5", ec="#A7F3D0", lw=0.7))
    ax1.text(0.615, 0.08, "Gridlocked /\nLow Per-Agent", fontsize=7.0, fontweight="bold", color="#991B1B", ha="right", va="bottom",
             bbox=dict(boxstyle="round,pad=0.20", fc="#FEF2F2", ec="#FECACA", lw=0.7))

    label_nudges = {
        ("deepseek", 16): (-0.044, 0.10), ("deepseek", 32): (0.016, 0.12), ("deepseek", 64): (0.018, -0.35), ("deepseek", 128): (0.018, 0.25),
        ("glm-flash", 16): (-0.045, -0.45), ("glm-flash", 32): (0.015, -0.38), ("glm-flash", 64): (0.015, 0.28), ("glm-flash", 128): (0.016, -0.35),
        ("kimi", 16): (0.014, 0.30), ("kimi", 32): (0.014, -0.46), ("kimi", 64): (-0.018, -0.50), ("kimi", 128): (0.016, 0.25),
        ("nemotron", 16): (0.014, 0.28), ("nemotron", 32): (-0.038, -0.48), ("nemotron", 64): (0.015, 0.24), ("nemotron", 128): (-0.056, -0.36),
    }

    for m, st in MODEL_STYLE.items():
        xs = [lh[(m, n)]["centralization"] for n in pops]
        ys = [lh[(m, n)]["proj_per_agent"] for n in pops]
        for i in range(len(pops) - 1):
            ax1.annotate(
                "", xy=(xs[i + 1], ys[i + 1]), xytext=(xs[i], ys[i]),
                arrowprops=dict(arrowstyle="-|>", color=st["color"], lw=1.7, alpha=0.82, shrinkA=5, shrinkB=6, mutation_scale=11),
                zorder=3,
            )
        sizes = [32, 44, 60, 95]
        for n, x, y, sz in zip(pops, xs, ys, sizes):
            ec = "#0F172A" if n == 128 else "white"
            lw = 1.2 if n == 128 else 0.7
            ax1.scatter([x], [y], color=st["color"], marker=st["marker"], s=sz, edgecolors=ec, linewidths=lw, zorder=5)
            dx, dy = label_nudges[(m, n)]
            ax1.text(x + dx, y + dy, str(n), fontsize=7.0 if n < 128 else 7.8,
                     fontweight="bold" if n == 128 else "normal", color=st["color"], zorder=6)

    ax1.set_xlim(-0.02, 0.635)
    ax1.set_ylim(-0.20, 9.25)
    ax1.set_xlabel("Freeman Centralization  (0 = Flat, 1 = Star)")
    ax1.set_ylabel("Per-Agent Output  (/project Files per Agent)")
    ax1.set_title("(b) Organizational Phase-Space Trajectories (16 → 128)", pad=8)

    # ── Panel (c): Zero-Trust Verified Objective Quality vs Scale ─────────────
    ax2 = fig.add_subplot(gs[1, 0])
    _clean_axes(ax2)

    groups = [
        ("DeepSeek\nN = 128", 2.635983, 2.939573, "#1E5AA8"),
        ("Kimi\nN = 16",      2.606116, 2.907453, "#C47D1A"),
        ("Nemotron\nN = 16",  2.483538, 2.799156, "#D46B7A"),
        ("Nemotron\nN = 64",  2.192663, 2.437540, "#8E1D2D"),
    ]
    gx = np.arange(len(groups))
    bw = 0.34
    n26_vals = [g[1] for g in groups]
    n32_vals = [g[2] for g in groups]
    cols = [g[3] for g in groups]

    bars26 = ax2.bar(gx - bw / 2, n26_vals, width=bw, color=cols, alpha=0.68, edgecolor="#1E293B", linewidth=0.7, label="n = 26 verified Σrᵢ")
    bars32 = ax2.bar(gx + bw / 2, n32_vals, width=bw, color=cols, alpha=0.98, edgecolor="#1E293B", linewidth=0.7, hatch="///", label="n = 32 verified Σrᵢ")

    ax2.axhline(2.63586, color="#1E5AA8", ls="--", lw=1.0, alpha=0.75)
    ax2.axhline(2.93794, color="#14533E", ls=":", lw=1.1, alpha=0.85)
    ax2.text(3.52, 2.655, "AE n=26 (2.636)", fontsize=6.7, ha="right", color="#1E5AA8", fontweight="bold")
    ax2.text(3.52, 2.956, "AE n=32 (2.938)", fontsize=6.7, ha="right", color="#14533E", fontweight="bold")

    for b in bars26:
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.018, f"{b.get_height():.3f}", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color="#334155")
    for b in bars32:
        ax2.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.018, f"{b.get_height():.3f}", ha="center", va="bottom", fontsize=7.0, fontweight="bold", color="#0F172A")

    ax2.annotate(
        "Quality drops −12% at N=64!", xy=(2.90, 2.52), xytext=(2.25, 3.13),
        ha="center", fontsize=7.2, fontweight="bold", color="#991B1B",
        arrowprops=dict(arrowstyle="-|>", color="#991B1B", lw=1.25, connectionstyle="arc3,rad=0.15"),
        bbox=dict(boxstyle="round,pad=0.22", fc="#FEF2F2", ec="#FCA5A5", lw=0.75),
    )

    ax2.set_xticks(gx)
    ax2.set_xticklabels([g[0] for g in groups], fontweight="bold")
    ax2.set_xlim(-0.52, 3.60)
    ax2.set_ylim(2.0, 3.25)
    ax2.set_ylabel("Zero-Trust Verified Sum of Radii (Σrᵢ)")
    ax2.set_title("(c) Objective Mathematical Quality vs. Scale (Circle Packing)", pad=8)
    ax2.legend(loc="lower left", frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=7.3)

    # ── Panel (d): Context-Window Ablation @ 80 Turns (Organizational Amnesia) ─
    ax3 = fig.add_subplot(gs[1, 1])
    _clean_axes(ax3)

    caps = ["32k", "64k", "1M (Full)"]
    cx = np.arange(len(caps))
    bw2 = 0.32

    glm_code = [ctx[("glm-flash", c)]["code_files"] for c in caps]
    nem_dup = [ctx[("nemotron", c)]["stem_dup_pct"] for c in caps]

    b1 = ax3.bar(cx - bw2 / 2, glm_code, width=bw2, color="#1E7D63", edgecolor="#1E293B", lw=0.75, alpha=0.90, label="GLM-Flash code files (↑ better)")
    ax3.set_ylabel("Verified Code Files Produced (GLM-Flash)", color="#14533E", fontweight="bold")
    ax3.tick_params(axis="y", labelcolor="#14533E")
    ax3.set_ylim(0, 102)

    ax3_r = ax3.twinx()
    ax3_r.spines["top"].set_visible(False)
    b2 = ax3_r.bar(cx + bw2 / 2, nem_dup, width=bw2, color="#B83B4B", edgecolor="#1E293B", lw=0.75, alpha=0.88, hatch="\\\\", label="Nemotron filename dup % (↓ better)")
    ax3_r.set_ylabel("Filename Stem Duplication % (Nemotron)", color="#8E1D2D", fontweight="bold")
    ax3_r.tick_params(axis="y", labelcolor="#8E1D2D")
    ax3_r.set_ylim(0, 34)

    for b in b1:
        ax3.text(b.get_x() + b.get_width() / 2, b.get_height() + 1.8, f"{int(b.get_height())}", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#14533E")
    for b in b2:
        ax3_r.text(b.get_x() + b.get_width() / 2, b.get_height() + 0.7, f"{b.get_height():.1f}%", ha="center", va="bottom", fontsize=7.6, fontweight="bold", color="#8E1D2D")

    ax3.annotate(
        "32k Amnesia: −81% code · 3× dup", xy=(-0.16, 21), xytext=(0.15, 92),
        ha="center", va="center", fontsize=7.1, fontweight="bold", color="#7F1D1D",
        arrowprops=dict(arrowstyle="-|>", color="#991B1B", lw=1.15, connectionstyle="arc3,rad=0.18"),
        bbox=dict(boxstyle="round,pad=0.22", fc="#FEF2F2", ec="#FCA5A5", lw=0.75),
    )

    ax3.set_xticks(cx)
    ax3.set_xticklabels(caps, fontweight="bold")
    ax3.set_xlabel("Per-Agent Context Window Cap (N = 32, 80 Turns)")
    ax3.set_title("(d) Context-Memory Ablation: Organizational Amnesia", pad=8)

    h1, l1 = ax3.get_legend_handles_labels()
    h2, l2 = ax3_r.get_legend_handles_labels()
    ax3.legend(h1 + h2, l1 + l2, loc="upper right", frameon=True, facecolor="white", edgecolor="#E2E8F0", fontsize=7.2)

    for ext in ("pdf", "png"):
        fig.savefig(out_dir / f"fig3_emergent_modes.{ext}", dpi=300, bbox_inches="tight", pad_inches=0.06)
    plt.close(fig)


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path("figures/plot_bundle.json"))
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "figures")
    args = ap.parse_args()
    bundle = json.loads(args.data.read_text())
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    make_fig1(out_dir)
    make_fig2(bundle, out_dir)
    make_fig3(bundle, out_dir)
    for p in sorted(out_dir.glob("fig*")):
        print(f"Generated {p} ({p.stat().st_size / 1024:.1f} KB)")


if __name__ == "__main__":
    main()
