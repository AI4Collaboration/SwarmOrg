#!/usr/bin/env python3
"""Generate pure-visual ICML two-column figures (exact 6.75 in vector PDF + 3x PNG) in borderless pastel-mosaic style."""

import argparse
import json
import math
from pathlib import Path
import subprocess
import time

BASE_CSS = """
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  background: #ffffff;
  color: #1e293b;
  font-family: "Liberation Sans", "DejaVu Sans", "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
  overflow: hidden;
}
.canvas {
  position: relative;
  background: #ffffff;
  overflow: hidden;
}
/* Borderless soft pastel tile with solid colored header strip */
.tile {
  position: relative;
  border-radius: 13px;
  overflow: hidden;
  display: flex;
  flex-direction: column;
}
.tile-bar {
  padding: 7px 12px;
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: -0.01em;
  text-align: center;
  flex-shrink: 0;
}
.tile-bar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 14px;
  color: #ffffff;
  font-size: 13.5px;
  font-weight: 700;
  letter-spacing: -0.01em;
  flex-shrink: 0;
}
.tile-pill {
  background: rgba(255,255,255,0.22);
  border: 1px solid rgba(255,255,255,0.45);
  color: #ffffff;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 700;
}
.tile-body {
  flex: 1;
  position: relative;
}
"""


def bot_svg(variant: str, cx: float, cy: float, w: float, opacity: float = 1.0) -> str:
    h = w * (150.0 / 210.0)
    x = cx - w / 2.0
    y = cy - h / 2.0
    op = f' opacity="{opacity:.2f}"' if opacity < 0.99 else ""
    return f'<image href="assets/finding-agents.svg#{variant}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"{op} />'


def _html_doc(width_px: int, height_px: int, body_html: str) -> str:
    w_in = 6.75
    h_in = round(6.75 * (height_px / width_px), 4)
    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8" />
<style>
@page {{ size: {w_in}in {h_in}in; margin: 0; }}
{BASE_CSS}
html, body {{ width: {width_px}px; height: {height_px}px; }}
.canvas {{ width: {width_px}px; height: {height_px}px; }}
@media print {{
  html, body {{ zoom: {6.75 * 96 / width_px:.6f}; }}
}}
</style>
</head>
<body>
<div class="canvas">
{body_html}
</div>
</body>
</html>
"""


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 1: Minimal 3-Block Overview of SwarmOrg
# Flow: Open-Ended Research Problems (↓) Up to 128-Agent Swarm (→) Emergent Structure
# Canvas: 1350 x 520 px  (ICML 6.75 x 2.60 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig1_html(bundle: dict) -> tuple[int, int, str]:
    W, H = 1350, 520

    # --- Gorgeous, instantly intuitive bespoke SVG art for 4 open-ended research problems ---
    # 1) 3D Navier-Stokes: true depth-sorted 3D axisymmetric swirling vortex
    #    (incompressible flow: dr/dt = -a*r, dz/dt = +2*a*z, dtheta/dt = omega(r))
    #    Teal/cyan equatorial inward spiral -> cobalt mid-swirl -> glowing amber/orange axial jet!
    def _lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
        t = max(0.0, min(1.0, t))
        r = int(round(c1[0] + (c2[0] - c1[0]) * t))
        g = int(round(c1[1] + (c2[1] - c1[1]) * t))
        b = int(round(c1[2] + (c2[2] - c1[2]) * t))
        return f"#{r:02X}{g:02X}{b:02X}"

    def _vortex_color(rad: float) -> str:
        # rad in [0.10, 1.15]: small radius (fast axial core) = warm orange/amber; large radius = cyan/teal
        t = max(0.0, min(1.0, (rad - 0.12) / 0.92))
        if t < 0.30:
            return _lerp_rgb((234, 88, 12), (245, 158, 11), t / 0.30)      # orange -> warm amber
        if t < 0.62:
            return _lerp_rgb((59, 130, 246), (2, 132, 199), (t - 0.30) / 0.32)  # cobalt -> ocean blue
        return _lerp_rgb((6, 182, 212), (20, 184, 166), (t - 0.62) / 0.38)      # cyan -> bright teal

    ns_cx, ns_cy = 86.5, 65.0
    ns_rx, ns_rz = 48.0, 38.5
    tilt = math.radians(15.0)
    cos_t, sin_t = math.cos(tilt), math.sin(tilt)

    def _proj3d(x: float, y: float, z: float) -> tuple[float, float, float]:
        px = ns_cx + x * ns_rx
        py = ns_cy - (z * cos_t + y * sin_t * 0.40) * ns_rz
        depth = y * cos_t - z * sin_t
        return px, py, depth

    ns_segs: list[tuple[float, str]] = []
    ax_top = _proj3d(0.0, 0.0, 1.12)
    ax_bot = _proj3d(0.0, 0.0, -1.10)
    ns_segs.append((
        0.0,
        f'<line x1="{ax_bot[0]:.1f}" y1="{ax_bot[1]:.1f}" x2="{ax_top[0]:.1f}" y2="{ax_top[1]:.1f}" stroke="#94A3B8" stroke-width="1.05" opacity="0.85"/>'
        f'<polygon points="{ax_top[0]:.1f},{ax_top[1]-3.5:.1f} {ax_top[0]-2.8:.1f},{ax_top[1]+2.2:.1f} {ax_top[0]+2.8:.1f},{ax_top[1]+2.2:.1f}" fill="#64748B"/>',
    ))

    # Integrate 20 graceful streamlines (10 upper, 10 lower) showing clean inward spiral + axial stretching
    for sign in (1.0, -1.0):
        for k in range(10):
            r = 0.92 + 0.24 * ((k * 7) % 5) / 4.0
            th = (2.0 * math.pi * k / 10.0) + (0.31 if sign < 0 else 0.0)
            z = sign * (0.04 + 0.06 * ((k * 3) % 4) / 3.0)
            pts = []
            steps = 52
            dt = 0.042
            for _ in range(steps):
                x, y = r * math.cos(th), r * math.sin(th)
                px, py, dp = _proj3d(x, y, z)
                pts.append((px, py, dp, r))
                a = 0.78
                omega = 2.85 / (r * r + 0.28) ** 0.55
                r *= math.exp(-a * dt)
                z *= math.exp(1.92 * a * dt)
                th += omega * dt
                if abs(z) > 1.08 or r < 0.08:
                    break
            for i in range(len(pts) - 1):
                x1, y1, d1, r1 = pts[i]
                x2, y2, d2, r2 = pts[i + 1]
                dm = 0.5 * (d1 + d2)
                rm = 0.5 * (r1 + r2)
                col = _vortex_color(rm)
                frac = i / max(1, len(pts) - 2)
                taper = math.sin(math.pi * max(0.05, min(0.95, frac))) ** 0.65
                sw = (0.70 + 1.35 * taper) * (0.76 + 0.32 * max(0.0, min(1.0, (dm + 1.0) / 2.0)))
                op = 0.58 + 0.38 * max(0.0, min(1.0, (dm + 1.0) / 2.0))
                ns_segs.append((
                    dm,
                    f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{col}" stroke-width="{sw:.2f}" stroke-linecap="round" opacity="{op:.2f}"/>',
                ))
    ns_segs.sort(key=lambda item: item[0])
    ns_art = (
        '<rect x="24" y="16" width="125" height="98" rx="10" fill="#F8FAFC"/>\n      '
        + "\n      ".join(s for _, s in ns_segs)
    )

    # 2) Circle Packing: genuine verified n=32 packing from plot_bundle.json with subtle 3D disk specular highlights
    cp_circles = bundle["fig2_n32_circles"]
    cp_radii = [c[2] for c in cp_circles]
    cp_rmin, cp_rmax = min(cp_radii), max(cp_radii)
    cp_x0, cp_y0, cp_sz = 199.5, 21.0, 88.0
    cp_elems = [f'<rect x="{cp_x0:.1f}" y="{cp_y0:.1f}" width="{cp_sz:.1f}" height="{cp_sz:.1f}" rx="4" fill="#F4F9FC" stroke="#1E3A5F" stroke-width="1.6"/>']
    for cx, cy, r in cp_circles:
        t = (r - cp_rmin) / max(1e-9, cp_rmax - cp_rmin)
        if t < 0.35:
            fill, stk = "#2DD4BF", "#0F766E"
        elif t < 0.72:
            fill, stk = "#38BDF8", "#0369A1"
        else:
            fill, stk = "#2563EB", "#1E3A8A"
        px = cp_x0 + cx * cp_sz
        py = cp_y0 + (1.0 - cy) * cp_sz
        pr = max(1.4, r * cp_sz - 0.35)
        cp_elems.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{pr:.1f}" fill="{fill}" fill-opacity="0.90" stroke="{stk}" stroke-width="0.75"/>')
        cp_elems.append(f'<circle cx="{px - pr*0.28:.1f}" cy="{py - pr*0.28:.1f}" r="{max(0.8, pr*0.22):.1f}" fill="#FFFFFF" opacity="0.45"/>')
    cp_art = "\n      ".join(cp_elems)

    # 3) Ramsey R(5,5): ultra-crisp 9-vertex symmetric red/blue 2-colored K_9 graph (instantly readable!)
    r_cx, r_cy, r_rad, n_v = 400.5, 65.0, 39.5, 9
    v_pts = [
        (r_cx + r_rad * math.cos(-math.pi / 2 + 2 * math.pi * i / n_v),
         r_cy + r_rad * math.sin(-math.pi / 2 + 2 * math.pi * i / n_v))
        for i in range(n_v)
    ]
    ram_lines = [f'<circle cx="{r_cx:.1f}" cy="{r_cy:.1f}" r="{r_rad + 6:.1f}" fill="#FAFBFD" stroke="#E2E8F0" stroke-width="1"/>']
    # Draw blue inner chords first, then crisp red outer chords so both colors stay crystal clear
    for pass_color in ("blue", "red"):
        for i in range(n_v):
            for j in range(i + 1, n_v):
                d = min((j - i) % n_v, (i - j) % n_v)
                is_red = d in (1, 2)
                if (pass_color == "red") != is_red:
                    continue
                x1, y1 = v_pts[i]
                x2, y2 = v_pts[j]
                col = "#E11D48" if is_red else "#2563EB"
                sw = "1.65" if d == 1 else "1.3"
                op = "0.86" if is_red else "0.72"
                ram_lines.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{col}" stroke-width="{sw}" opacity="{op}"/>')
    for x, y in v_pts:
        ram_lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.0" fill="#0F172A" stroke="#FFFFFF" stroke-width="1.3"/>')
    ram_art = "\n      ".join(ram_lines)

    # 4) MatMul Rank: crystal-clear, instantly intuitive tiled A x B = C matrix multiplication visual!
    mm_elems = ['<rect x="495" y="16" width="129" height="98" rx="10" fill="#FAF8FF"/>']
    cell = 8.4
    # Matrix A (3x3, left, x=503..528, y=50..75) with highlighted row 1
    ax0, ay0 = 502.0, 52.0
    for rr in range(3):
        for cc in range(3):
            hi = (rr == 1)
            fill = "#0D9488" if hi else "#CCFBF1"
            stk = "#115E59" if hi else "#5EEAD4"
            mm_elems.append(f'<rect x="{ax0 + cc*cell:.1f}" y="{ay0 + rr*cell:.1f}" width="{cell-1.1:.1f}" height="{cell-1.1:.1f}" rx="1.6" fill="{fill}" stroke="{stk}" stroke-width="0.7"/>')
    mm_elems.append(f'<text x="{ax0 + 1.5*cell:.1f}" y="{ay0 + 3*cell + 14:.1f}" text-anchor="middle" font-size="10.2" font-weight="800" fill="#0F766E">A</text>')

    # Multiplication symbol x
    mm_elems.append('<text x="536.0" y="69.5" text-anchor="middle" font-size="13" font-weight="800" fill="#64748B">×</text>')

    # Matrix B (3x3, middle, x=545..570, y=50..75) with highlighted col 1
    bx0, by0 = 545.0, 52.0
    for rr in range(3):
        for cc in range(3):
            hi = (cc == 1)
            fill = "#7C3AED" if hi else "#EDE9FE"
            stk = "#5B21B6" if hi else "#C4B5FD"
            mm_elems.append(f'<rect x="{bx0 + cc*cell:.1f}" y="{by0 + rr*cell:.1f}" width="{cell-1.1:.1f}" height="{cell-1.1:.1f}" rx="1.6" fill="{fill}" stroke="{stk}" stroke-width="0.7"/>')
    mm_elems.append(f'<text x="{bx0 + 1.5*cell:.1f}" y="{by0 + 3*cell + 14:.1f}" text-anchor="middle" font-size="10.2" font-weight="800" fill="#6D28D9">B</text>')

    # Equals symbol =
    mm_elems.append('<text x="579.0" y="69.5" text-anchor="middle" font-size="13" font-weight="800" fill="#64748B">=</text>')

    # Matrix C (3x3, right, x=588..613, y=50..75) with highlighted (1,1) output entry
    cx0, cy0 = 588.0, 52.0
    for rr in range(3):
        for cc in range(3):
            hi = (rr == 1 and cc == 1)
            fill = "#F59E0B" if hi else "#E0E7FF"
            stk = "#B45309" if hi else "#A5B4FC"
            mm_elems.append(f'<rect x="{cx0 + cc*cell:.1f}" y="{cy0 + rr*cell:.1f}" width="{cell-1.1:.1f}" height="{cell-1.1:.1f}" rx="1.6" fill="{fill}" stroke="{stk}" stroke-width="0.7"/>')
    mm_elems.append(f'<text x="{cx0 + 1.5*cell:.1f}" y="{cy0 + 3*cell + 14:.1f}" text-anchor="middle" font-size="10.2" font-weight="800" fill="#3730A3">C</text>')

    # Crisp mini rank-decomposition badge above A x B = C
    mm_elems.append('<rect x="515" y="23" width="89" height="20" rx="10" fill="#EDE9FE"/>')
    mm_elems.append('<text x="559.5" y="36.5" text-anchor="middle" font-size="10.2" font-weight="800" fill="#5B21B6">Σ uₜ ⊗ vₜ ⊗ wₜ</text>')
    tensor_art = "\n      ".join(mm_elems)

    # Block 1 (Top-Left, 648 x 205 body): 4-column visual gallery with crisp names only!
    problems_svg = f"""
    <svg width="100%" height="205" viewBox="0 0 648 205">
      <!-- 4 spacious visual gallery frames (145px wide each, 12px gaps) -->
      <rect x="14" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {ns_art}
      <text x="86.5" y="146" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">3D Navier–Stokes</text>

      <rect x="171" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {cp_art}
      <text x="243.5" y="146" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">Circle Packing</text>

      <rect x="328" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {ram_art}
      <text x="400.5" y="146" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">Ramsey R(5, 5)</text>

      <rect x="485" y="10" width="149" height="154" rx="12" fill="#FFFFFF"/>
      {tensor_art}
      <text x="559.5" y="146" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">MatMul Rank</text>

      <!-- Clean footer naming remaining 6 open problems -->
      <text x="324" y="187" text-anchor="middle" font-size="11.2" font-weight="700" fill="#32558B">+ 6 more: 3D Euler · Collatz · Erdős–Straus · Cap Set · Autoconvolution · Splay Trees</text>
    </svg>
    """

    # Block 2 (Bottom-Left, 648 x 199 body): 16 upright expressive robots (2 rows x 8, zero head tilt)
    row1_specs = [
        "a-curious", "b-focused", "c-speaking", "d-attentive",
        "a-focused", "b-curious", "c-relieved", "d-curious",
    ]
    row2_specs = [
        "b-attentive", "c-curious", "d-focused", "a-speaking",
        "b-relieved", "c-focused", "d-curious", "a-attentive",
    ]
    bots16 = []
    # Soft organic peer-messaging links threading through the 16-agent swarm
    link_pairs = [
        (58, 68, 134, 122), (134, 68, 210, 68), (210, 68, 286, 122), (286, 68, 362, 68),
        (362, 68, 438, 122), (438, 68, 514, 68), (514, 68, 590, 122), (134, 122, 210, 122),
        (286, 122, 362, 122), (438, 122, 514, 122), (58, 122, 134, 68), (362, 122, 438, 68),
    ]
    links_svg = "\n      ".join(
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#4CA89A" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.55"/>'
        for x1, y1, x2, y2 in link_pairs
    )
    for idx, var in enumerate(row1_specs):
        bots16.append(bot_svg(var, 58 + idx * 76, 68, 58))
    for idx, var in enumerate(row2_specs):
        bots16.append(bot_svg(var, 58 + idx * 76, 122, 58))
    bots16_svg = "\n      ".join(bots16)

    swarm_svg = f"""
    <svg width="100%" height="199" viewBox="0 0 648 199">
      <!-- Crisp single playful speech bubble -->
      <rect x="86" y="7" width="476" height="30" rx="14" fill="#FFFFFF"/>
      <polygon points="318,37 330,37 324,45" fill="#FFFFFF"/>
      <text x="324" y="26" text-anchor="middle" font-size="12" font-weight="700" fill="#134E4A">“No leader, no assigned roles — how do we organize at scale?”</text>

      <!-- 16 upright autonomous agents (2 x 8) with light peer messaging arcs -->
      {links_svg}
      {bots16_svg}

      <!-- Clean bottom setting bar -->
      <rect x="18" y="160" width="612" height="30" rx="15" fill="#FFFFFF"/>
      <text x="324" y="179" text-anchor="middle" font-size="11.8" font-weight="800" fill="#0F172A">N = 1 → 16 → 64 → 128  ·  <tspan fill="#1F6E65">40 turns · Open Chat &amp; Code</tspan>  ·  <tspan fill="#991B1B">⊘ No Roles / Leader</tspan></text>
    </svg>
    """

    # Block 3 (Right, 638 x 463 body): Formal 2x2 Structural Taxonomy
    # Y-axis: Division of Labor (Low -> High) | X-axis: Communication Coupling (Sparse/Local -> Dense/Hub)
    emergent_svg = f"""
    <svg width="100%" height="463" viewBox="0 0 638 463">
      <!-- Vertical Taxonomy Axis: Division of Labor (Low -> High) -->
      <line x1="34" y1="406" x2="34" y2="30" stroke="#6D5CAE" stroke-width="2.2" stroke-linecap="round"/>
      <polygon points="28.5,34 39.5,34 34,22" fill="#6D5CAE"/>
      <text x="16" y="218" text-anchor="middle" font-size="12.2" font-weight="800" fill="#4C1D95" transform="rotate(-90 16 218)">Division of Labor</text>
      <text x="34" y="16" text-anchor="middle" font-size="9.8" font-weight="800" fill="#6D5CAE">High</text>
      <text x="34" y="422" text-anchor="middle" font-size="9.8" font-weight="800" fill="#6D5CAE">Low</text>

      <!-- Horizontal Taxonomy Axis: Communication Coupling (Sparse -> Dense/Hub) -->
      <line x1="56" y1="424" x2="614" y2="424" stroke="#6D5CAE" stroke-width="2.2" stroke-linecap="round"/>
      <polygon points="610,418.5 610,429.5 622,424" fill="#6D5CAE"/>
      <text x="64" y="446" font-size="10.2" font-weight="700" fill="#6D5CAE">Sparse / Local</text>
      <text x="339" y="446" text-anchor="middle" font-size="12.2" font-weight="800" fill="#4C1D95">Communication Coupling</text>
      <text x="614" y="446" text-anchor="end" font-size="10.2" font-weight="700" fill="#6D5CAE">Dense / Hub</text>

      <!-- Subtle dashed 2x2 quadrant crosshair -->
      <line x1="339" y1="16" x2="339" y2="410" stroke="#C4B5FD" stroke-width="1.4" stroke-dasharray="5 4"/>
      <line x1="56" y1="212" x2="622" y2="212" stroke="#C4B5FD" stroke-width="1.4" stroke-dasharray="5 4"/>

      <!-- Q1 (Top-Left): High Division of Labor + Sparse/Modular Coupling -> Modular Federation -->
      <rect x="56" y="14" width="277" height="192" rx="12" fill="#FFFFFF"/>
      <text x="194.5" y="36" text-anchor="middle" font-size="13.8" font-weight="800" fill="#1E40AF">Modular Federation</text>
      <rect x="74" y="48" width="106" height="96" rx="10" fill="#EAF1FB"/>
      <rect x="208" y="48" width="106" height="96" rx="10" fill="#E5F5F2"/>
      <line x1="180" y1="96" x2="208" y2="96" stroke="#5483D6" stroke-width="2.4" stroke-dasharray="5 3"/>
      <text x="127" y="64" text-anchor="middle" font-size="10" font-weight="800" fill="#2B5AA8">#solvers</text>
      <text x="261" y="64" text-anchor="middle" font-size="10" font-weight="800" fill="#1F6E65">#verify</text>
      {bot_svg("a-focused", 104, 96, 40)}
      {bot_svg("a-relieved", 150, 96, 40)}
      {bot_svg("a-curious", 127, 126, 40)}
      {bot_svg("b-curious", 238, 96, 40)}
      {bot_svg("b-relieved", 284, 96, 40)}
      {bot_svg("b-focused", 261, 126, 40)}
      <text x="194.5" y="166" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">Topic #channels &amp; peer relays</text>
      <text x="194.5" y="186" text-anchor="middle" font-size="11.2" font-weight="800" fill="#15803D">Scales up cleanly ↑</text>

      <!-- Q2 (Top-Right): High Division of Labor + Centralized/Dense Coupling -> Centralized Star Hub -->
      <rect x="345" y="14" width="277" height="192" rx="12" fill="#FFFFFF"/>
      <text x="483.5" y="36" text-anchor="middle" font-size="13.8" font-weight="800" fill="#92400E">Centralized Star Hub</text>
      <circle cx="483.5" cy="98" r="44" fill="none" stroke="#F0D09A" stroke-width="1.5" stroke-dasharray="4 3"/>
      <line x1="483.5" y1="98" x2="439" y2="74" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="483.5" y1="98" x2="439" y2="122" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="483.5" y1="98" x2="528" y2="74" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="483.5" y1="98" x2="528" y2="122" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="483.5" y1="98" x2="483.5" y2="54" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="483.5" y1="98" x2="483.5" y2="142" stroke="#D6983A" stroke-width="1.9"/>
      {bot_svg("c-curious", 439, 74, 30)}
      {bot_svg("c-curious", 439, 122, 30)}
      {bot_svg("c-curious", 528, 74, 30)}
      {bot_svg("c-curious", 528, 122, 30)}
      {bot_svg("c-curious", 483.5, 54, 30)}
      {bot_svg("c-curious", 483.5, 142, 30)}
      <circle cx="483.5" cy="98" r="24" fill="#FEF3C7" stroke="#D6983A" stroke-width="2"/>
      {bot_svg("c-speaking", 483.5, 98, 44)}
      <text x="483.5" y="166" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">Single hub routing radial DMs</text>
      <text x="483.5" y="186" text-anchor="middle" font-size="11.2" font-weight="800" fill="#B45309">High notes, code bottleneck</text>

      <!-- Q3 (Bottom-Left): Low Division of Labor + Sparse Coupling -> Fragmented Silos -->
      <rect x="56" y="218" width="277" height="192" rx="12" fill="#FFFFFF"/>
      <text x="194.5" y="240" text-anchor="middle" font-size="13.8" font-weight="800" fill="#1F6E65">Fragmented Silos</text>
      <circle cx="128" cy="300" r="40" fill="#E5F5F2" stroke="#4CA89A" stroke-width="1.5" stroke-dasharray="4 3"/>
      <line x1="108" y1="285" x2="148" y2="285" stroke="#4CA89A" stroke-width="1.9"/>
      <line x1="108" y1="285" x2="128" y2="318" stroke="#4CA89A" stroke-width="1.9"/>
      <line x1="148" y1="285" x2="128" y2="318" stroke="#4CA89A" stroke-width="1.9"/>
      {bot_svg("b-focused", 108, 285, 34)}
      {bot_svg("b-focused", 148, 285, 34)}
      {bot_svg("b-curious", 128, 318, 34)}
      <circle cx="216" cy="276" r="20" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 216, 276, 32)}
      <circle cx="272" cy="284" r="20" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 272, 284, 32)}
      <circle cx="236" cy="326" r="20" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 236, 326, 32)}
      <text x="194.5" y="370" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">Disconnected islands, 0 #channels</text>
      <text x="194.5" y="390" text-anchor="middle" font-size="11.2" font-weight="800" fill="#475569">Output plateaus past N = 64</text>

      <!-- Q4 (Bottom-Right): Low Division of Labor + Dense Coupling -> Unstructured Chatter Mesh -->
      <rect x="345" y="218" width="277" height="192" rx="12" fill="#FFFFFF"/>
      <text x="483.5" y="240" text-anchor="middle" font-size="13.8" font-weight="800" fill="#991B1B">Chatter Mesh</text>
      <line x1="406" y1="274" x2="561" y2="328" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="328" x2="561" y2="274" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="274" x2="483.5" y2="332" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="561" y1="274" x2="483.5" y2="332" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="328" x2="483.5" y2="270" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="561" y1="328" x2="483.5" y2="270" stroke="#DF747B" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="274" x2="561" y2="274" stroke="#DF747B" stroke-width="1.4" opacity="0.65"/>
      <line x1="406" y1="328" x2="561" y2="328" stroke="#DF747B" stroke-width="1.4" opacity="0.65"/>
      <line x1="483.5" y1="270" x2="483.5" y2="332" stroke="#DF747B" stroke-width="1.4" opacity="0.65"/>
      {bot_svg("d-worried", 406, 274, 38)}
      {bot_svg("d-confused", 483.5, 270, 38)}
      {bot_svg("d-worried", 561, 274, 38)}
      {bot_svg("d-confused", 406, 328, 38)}
      {bot_svg("d-worried", 483.5, 332, 38)}
      {bot_svg("d-confused", 561, 328, 38)}
      <text x="483.5" y="370" text-anchor="middle" font-size="11" font-weight="600" fill="#475569">All-to-all sync talk, no role split</text>
      <text x="483.5" y="390" text-anchor="middle" font-size="11.2" font-weight="800" fill="#DC2626">Brooks’s Law collapse ↓</text>
    </svg>
    """

    body = f"""
    <div style="position:relative;display:flex;align-items:stretch;padding:12px 14px;height:100%;">
      <!-- Left Column (648px): Visual Open Problems Gallery -> Down Arrow -> 16-Robot Swarm -->
      <div style="width:648px;flex-shrink:0;display:flex;flex-direction:column;">
        <div class="tile" style="background:#EAF1FB;height:238px;">
          <div class="tile-bar" style="background:#5483D6;font-size:14px;">Open-Ended Research Problems</div>
          <div class="tile-body">{problems_svg}</div>
        </div>

        <div style="height:26px;display:flex;align-items:center;justify-content:center;">
          <svg width="44" height="26" viewBox="0 0 44 26">
            <line x1="22" y1="1" x2="22" y2="16" stroke="#4A74C4" stroke-width="3.6" stroke-linecap="round"/>
            <polygon points="13,13 31,13 22,25" fill="#4A74C4"/>
          </svg>
        </div>

        <div class="tile" style="background:#E5F5F2;height:232px;">
          <div class="tile-bar" style="background:#4CA89A;font-size:14px;">Up to 128-Agent Swarm</div>
          <div class="tile-body">{swarm_svg}</div>
        </div>
      </div>

      <!-- Center Gap (36px) with rightward arrow from Swarm -> Emergent Structure Taxonomy -->
      <div style="width:36px;flex-shrink:0;position:relative;">
        <svg width="36" height="496" viewBox="0 0 36 496" style="display:block;">
          <line x1="3" y1="380" x2="23" y2="380" stroke="#4CA89A" stroke-width="3.6" stroke-linecap="round"/>
          <polygon points="20,371 34,380 20,389" fill="#4CA89A"/>
        </svg>
      </div>

      <!-- Right Column (638px): 2x2 Structural Taxonomy -->
      <div class="tile" style="width:638px;flex-shrink:0;background:#F3EFFB;height:496px;">
        <div class="tile-bar" style="background:#8B72C7;font-size:14px;">Emergent Structure Taxonomy</div>
        <div class="tile-body">{emergent_svg}</div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 2: RQ-Driven Real Sample Data Point (N=128)
# Canvas: 1350 x 510 px  (ICML 6.75 x 2.55 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig2_html(bundle: dict) -> tuple[int, int, str]:
    W, H = 1350, 510

    circles = bundle["fig2_n32_circles"]
    radii = [c[2] for c in circles]
    rmin, rmax = min(radii), max(radii)
    sq_x, sq_y, sq_s = 138, 60, 226

    contact_lines = []
    for i in range(len(circles)):
        x1, y1, r1 = circles[i]
        for j in range(i + 1, len(circles)):
            x2, y2, r2 = circles[j]
            if abs(math.hypot(x1 - x2, y1 - y2) - (r1 + r2)) < 3e-3:
                px1, py1 = sq_x + x1 * sq_s, sq_y + (1 - y1) * sq_s
                px2, py2 = sq_x + x2 * sq_s, sq_y + (1 - y2) * sq_s
                contact_lines.append(f'<line x1="{px1:.1f}" y1="{py1:.1f}" x2="{px2:.1f}" y2="{py2:.1f}" stroke="#94A3B8" stroke-width="0.9" opacity="0.5"/>')

    def _disk_color(r: float) -> str:
        t = (r - rmin) / max(1e-9, rmax - rmin)
        if t < 0.5:
            u = t * 2
            c0, c1 = (143, 211, 193), (68, 138, 196)
        else:
            u = (t - 0.5) * 2
            c0, c1 = (68, 138, 196), (34, 82, 152)
        rgb = tuple(int(c0[k] + (c1[k] - c0[k]) * u) for k in range(3))
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    disk_els = []
    for x, y, r in circles:
        cx = sq_x + x * sq_s
        cy = sq_y + (1 - y) * sq_s
        rr = r * sq_s
        disk_els.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{rr:.2f}" fill="{_disk_color(r)}" fill-opacity="0.92" stroke="#1E293B" stroke-width="1.1"/>')

    panel_a_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 400 446">
      <defs>
        <marker id="fa2" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#5483D6"/>
        </marker>
      </defs>

      <!-- Top unassigned crowd -->
      <rect x="12" y="10" width="376" height="104" rx="12" fill="#FFFFFF"/>
      <text x="200" y="30" text-anchor="middle" font-size="11.8" font-weight="700" fill="#475569">t = 0 min · 128 Identical Unassigned Agents</text>
      {bot_svg("a-curious", 68, 74, 58)}
      {bot_svg("b-curious", 124, 76, 58)}
      {bot_svg("c-curious", 180, 72, 58)}
      {bot_svg("d-curious", 236, 76, 58)}
      {bot_svg("a-curious", 292, 74, 58)}
      {bot_svg("b-curious", 344, 76, 52)}

      <!-- Split arrows -->
      <path d="M120 116 Q102 136 102 154" fill="none" stroke="#5483D6" stroke-width="2.2" marker-end="url(#fa2)"/>
      <path d="M280 116 Q298 136 298 154" fill="none" stroke="#5483D6" stroke-width="2.2" marker-end="url(#fa2)"/>
      <rect x="134" y="124" width="132" height="24" rx="12" fill="#FFFFFF"/>
      <text x="200" y="140" text-anchor="middle" font-size="11" font-weight="700" fill="#1E40AF">0.3–8.3 min · Self-Split</text>

      <!-- 4 Emergent #Channel Islands -->
      <rect x="12" y="160" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="22" y="169" width="110" height="22" rx="11" fill="#5483D6"/>
      <text x="77" y="184" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#circle-packing</text>
      <text x="184" y="184" text-anchor="end" font-size="10.5" font-weight="700" fill="#5483D6">60</text>
      {bot_svg("a-speaking", 60, 228, 62)}
      {bot_svg("b-focused", 114, 234, 58)}
      {bot_svg("a-attentive", 158, 226, 52)}
      <text x="103" y="278" text-anchor="middle" font-size="10.4" font-weight="600" fill="#334155">“Sharing n=26, 32 seeds”</text>

      <rect x="206" y="160" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="216" y="169" width="96" height="22" rx="11" fill="#4CA89A"/>
      <text x="264" y="184" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#verification</text>
      <text x="378" y="184" text-anchor="end" font-size="10.5" font-weight="700" fill="#1F5F5B">36</text>
      {bot_svg("b-squinting", 256, 228, 62)}
      {bot_svg("c-focused", 318, 232, 60)}
      <circle cx="362" cy="222" r="14" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.6"/>
      <path d="M356 222 L360 226 L369 217" fill="none" stroke="#15803D" stroke-width="2.4" stroke-linecap="round"/>
      <text x="297" y="278" text-anchor="middle" font-size="10.4" font-weight="600" fill="#1F5F5B">“Exact rational check ✓”</text>

      <rect x="12" y="302" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="22" y="311" width="76" height="22" rx="11" fill="#D6983A"/>
      <text x="60" y="326" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#packing</text>
      <text x="184" y="326" text-anchor="end" font-size="10.5" font-weight="700" fill="#92400E">15</text>
      {bot_svg("c-speaking", 68, 372, 60)}
      {bot_svg("d-attentive", 136, 374, 58)}
      <text x="103" y="420" text-anchor="middle" font-size="10.4" font-weight="600" fill="#784B0D">“Sharing fast C++ code”</text>

      <rect x="206" y="302" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="216" y="311" width="84" height="22" rx="11" fill="#8B72C7"/>
      <text x="258" y="326" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#heilbronn</text>
      <text x="378" y="326" text-anchor="end" font-size="10.5" font-weight="700" fill="#5B21B6">8.3m</text>
      {bot_svg("d-curious", 262, 372, 60)}
      {bot_svg("a-focused", 330, 374, 58)}
      <text x="297" y="420" text-anchor="middle" font-size="10.4" font-weight="600" fill="#5B21B6">“Taking triangle lane!”</text>
    </svg>
    """

    panel_b_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 502 446">
      <defs>
        <marker id="fb2-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#15803D"/>
        </marker>
        <marker id="fb2-b" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#3B71CA"/>
        </marker>
      </defs>

      <!-- Top verified stamp -->
      <rect x="96" y="10" width="310" height="36" rx="18" fill="#FFFFFF"/>
      <text x="251" y="33" text-anchor="middle" font-size="13.5" font-weight="800" fill="#14533E">Verified n = 32 : Σrᵢ = 2.939573 ✓</text>

      <!-- Real n=32 unit square -->
      <rect x="{sq_x-8}" y="{sq_y-8}" width="{sq_s+16}" height="{sq_s+16}" rx="11" fill="#FFFFFF"/>
      <rect x="{sq_x}" y="{sq_y}" width="{sq_s}" height="{sq_s}" fill="#F8FBFE" stroke="#0F172A" stroke-width="2"/>
      {''.join(contact_lines)}
      {''.join(disk_els)}

      <!-- Left Robot: R61 (Seed) -->
      <rect x="8" y="96" width="108" height="156" rx="13" fill="#FFFFFF"/>
      {bot_svg("b-focused", 62, 142, 74)}
      <text x="62" y="192" text-anchor="middle" font-size="13" font-weight="800" fill="#1E40AF">R61</text>
      <text x="62" y="211" text-anchor="middle" font-size="10.8" font-weight="700" fill="#334155">“Found a seed!”</text>
      <text x="62" y="232" text-anchor="middle" font-size="11" font-weight="700" fill="#475569">2.939493</text>

      <!-- Right Robot: R75 (Auditor) -->
      <rect x="386" y="96" width="108" height="156" rx="13" fill="#FFFFFF"/>
      {bot_svg("c-relieved", 440, 142, 74)}
      <text x="440" y="192" text-anchor="middle" font-size="13" font-weight="800" fill="#92400E">R75</text>
      <text x="440" y="211" text-anchor="middle" font-size="10.8" font-weight="700" fill="#334155">“All checks pass”</text>
      <text x="440" y="232" text-anchor="middle" font-size="11" font-weight="800" fill="#15803D">Verified ✓</text>

      <!-- Bottom Robot: R97 (Polish & Proof) -->
      <rect x="86" y="330" width="330" height="102" rx="14" fill="#FFFFFF"/>
      {bot_svg("a-speaking", 142, 381, 80)}
      <text x="194" y="362" font-size="13.2" font-weight="800" fill="#14533E">R97 · “Polished R61’s centers!”</text>
      <text x="194" y="384" font-size="11.5" font-weight="800" fill="#15803D">+7.9×10⁻⁵ → 2.939573 ✓</text>
      <text x="194" y="406" font-size="10.8" font-weight="600" fill="#475569">Exact proof · Also n=26: 2.635983</text>

      <!-- Relay arrows -->
      <path d="M60 254 Q60 348 84 368" fill="none" stroke="#3B71CA" stroke-width="2.8" marker-end="url(#fb2-b)"/>
      <path d="M418 368 Q442 348 442 256" fill="none" stroke="#15803D" stroke-width="2.8" marker-end="url(#fb2-g)"/>
      <line x1="251" y1="328" x2="251" y2="300" stroke="#15803D" stroke-width="2.4" marker-end="url(#fb2-g)"/>
    </svg>
    """

    panel_c_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 386 446">
      <defs>
        <marker id="fc2-p" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#7C3AED"/>
        </marker>
      </defs>

      <!-- Top crowd -->
      <rect x="12" y="10" width="362" height="84" rx="12" fill="#FFFFFF"/>
      {bot_svg("a-focused", 56, 52, 54)}
      {bot_svg("b-focused", 96, 54, 54)}
      {bot_svg("c-focused", 136, 52, 54)}
      {bot_svg("d-focused", 176, 54, 54)}
      <text x="286" y="48" text-anchor="middle" font-size="13" font-weight="800" fill="#1E293B">~100 Solvers</text>
      <text x="286" y="67" text-anchor="middle" font-size="11" font-weight="600" fill="#64748B">Crowded search pool</text>

      <!-- Peel-off arrow -->
      <line x1="193" y1="96" x2="193" y2="126" stroke="#7C3AED" stroke-width="2.4" marker-end="url(#fc2-p)"/>
      <rect x="210" y="100" width="146" height="22" rx="11" fill="#FFFFFF"/>
      <text x="283" y="115" text-anchor="middle" font-size="10.5" font-weight="700" fill="#5B21B6">Peel off unprompted</text>

      <!-- Niche 1: R05 Theory -->
      <rect x="12" y="132" width="362" height="144" rx="13" fill="#FFFFFF"/>
      <rect x="24" y="142" width="144" height="22" rx="11" fill="#8B72C7"/>
      <text x="96" y="157" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">R05 · Theory Niche</text>
      {bot_svg("a-squinting", 70, 214, 86)}
      <rect x="130" y="172" width="232" height="92" rx="10" fill="#F8F5FF"/>
      <circle cx="166" cy="218" r="18" fill="#EDE9FE" stroke="#6D28D9" stroke-width="1.8"/>
      <line x1="166" y1="218" x2="188" y2="206" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc2-p)"/>
      <line x1="166" y1="218" x2="144" y2="206" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc2-p)"/>
      <line x1="166" y1="218" x2="166" y2="242" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc2-p)"/>
      <text x="204" y="196" font-size="11.5" font-weight="800" fill="#3B1D6E">“100 run solvers —</text>
      <text x="204" y="214" font-size="11.5" font-weight="800" fill="#3B1D6E">I’ll prove rigidity!”</text>
      <text x="204" y="237" font-size="10.5" font-weight="600" fill="#475569">KKT optimality &amp;</text>
      <text x="204" y="253" font-size="10.5" font-weight="600" fill="#475569">global upper bounds</text>

      <!-- Niche 2: R51 & R07 Heilbronn -->
      <rect x="12" y="288" width="362" height="144" rx="13" fill="#FFFFFF"/>
      <rect x="24" y="298" width="166" height="22" rx="11" fill="#5483D6"/>
      <text x="107" y="313" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">R51 &amp; R07 · Sub-Problem</text>
      {bot_svg("c-curious", 56, 370, 74)}
      {bot_svg("b-focused", 100, 386, 64)}
      <rect x="140" y="328" width="222" height="92" rx="10" fill="#F2F7FD"/>
      <rect x="152" y="348" width="52" height="52" fill="#FFFFFF" stroke="#1E3A5F" stroke-width="1.5"/>
      <polygon points="158,394 198,390 176,354" fill="#BFDBFE" fill-opacity="0.75" stroke="#285F97" stroke-width="1.5"/>
      <circle cx="158" cy="394" r="3.2" fill="#0F172A"/>
      <circle cx="198" cy="390" r="3.2" fill="#0F172A"/>
      <circle cx="176" cy="354" r="3.2" fill="#0F172A"/>
      <circle cx="196" cy="356" r="3.2" fill="#0F172A"/>
      <circle cx="158" cy="360" r="3.2" fill="#0F172A"/>
      <text x="216" y="354" font-size="11.5" font-weight="800" fill="#163D73">“Avoid 128×</text>
      <text x="216" y="372" font-size="11.5" font-weight="800" fill="#163D73">redundancy!”</text>
      <text x="216" y="394" font-size="10.5" font-weight="600" fill="#475569">Heilbronn triangles</text>
      <text x="216" y="410" font-size="10.5" font-weight="600" fill="#475569">n = 11..14 verified</text>
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:12px;padding:12px 14px;height:100%;">
      <!-- Exact width: 400 + 506 + 392 + 24 gaps + 28 pad = 1350px -->
      <div class="tile" style="width:400px;flex-shrink:0;background:#EAF1FB;">
        <div class="tile-bar" style="background:#5483D6;">(a) How do 128 agents divide the work?</div>
        <div class="tile-body">{panel_a_svg}</div>
      </div>

      <div class="tile" style="width:506px;flex-shrink:0;background:#E5F5F2;">
        <div class="tile-bar" style="background:#4CA89A;">(b) Can peers relay-refine a real solution?</div>
        <div class="tile-body">{panel_b_svg}</div>
      </div>

      <div class="tile" style="width:392px;flex-shrink:0;background:#F3EFFB;">
        <div class="tile-bar" style="background:#8B72C7;">(c) Do distinct roles emerge unprompted?</div>
        <div class="tile-body">{panel_c_svg}</div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 3: 2x2 Field Guide of Four Emergent Organizational Modes at N=128
# Canvas: 1350 x 770 px  (ICML 6.75 x 3.85 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig3_html() -> tuple[int, int, str]:
    W, H = 1350, 770

    # Mode (a): Decentralized Federation (DeepSeek)
    mode_a_svg = f"""
    <svg width="100%" height="320" viewBox="0 0 652 320">
      <line x1="166" y1="98" x2="296" y2="98" stroke="#5483D6" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="166" y1="224" x2="296" y2="224" stroke="#5483D6" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="112" y1="146" x2="112" y2="176" stroke="#5483D6" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="354" y1="146" x2="354" y2="176" stroke="#5483D6" stroke-width="2.5" stroke-dasharray="5 4"/>

      <!-- 4 Autonomous #channel Sub-Teams -->
      <rect x="16" y="34" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="26" y="42" width="76" height="20" rx="10" fill="#5483D6"/>
      <text x="64" y="56" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#theory</text>
      {bot_svg("a-curious", 66, 106, 64)}
      {bot_svg("a-focused", 124, 108, 60)}
      {bot_svg("a-relieved", 174, 100, 54)}

      <rect x="256" y="34" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="266" y="42" width="88" height="20" rx="10" fill="#5483D6"/>
      <text x="310" y="56" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#numerics</text>
      {bot_svg("a-speaking", 308, 106, 64)}
      {bot_svg("b-focused", 366, 108, 60)}
      {bot_svg("a-curious", 414, 100, 54)}

      <rect x="16" y="174" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="26" y="182" width="86" height="20" rx="10" fill="#4CA89A"/>
      <text x="69" y="196" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#auditing</text>
      {bot_svg("b-squinting", 68, 246, 64)}
      {bot_svg("a-attentive", 128, 248, 60)}
      <circle cx="180" cy="240" r="15" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.7"/>
      <path d="M174 240 L178 244 L187 235" fill="none" stroke="#15803D" stroke-width="2.5" stroke-linecap="round"/>

      <rect x="256" y="174" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="266" y="182" width="90" height="20" rx="10" fill="#8B72C7"/>
      <text x="311" y="196" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#synthesis</text>
      {bot_svg("a-relieved", 314, 246, 64)}
      {bot_svg("b-curious", 384, 246, 60)}

      <!-- Speech caption -->
      <rect x="132" y="6" width="204" height="22" rx="11" fill="#FFFFFF"/>
      <text x="234" y="21" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1E40AF">“Split cleanly into 5 #channels!”</text>

      <!-- Right Output Tower -->
      <rect x="466" y="20" width="170" height="282" rx="14" fill="#FFFFFF"/>
      <text x="551" y="46" text-anchor="middle" font-size="12.5" font-weight="800" fill="#1E3A5F">/project Output</text>
      <rect x="484" y="62" width="134" height="30" rx="7" fill="#DBEAFE"/>
      <text x="551" y="81" text-anchor="middle" font-size="11.2" font-weight="700" fill="#1E3A5F">297 Code Files</text>
      <rect x="484" y="99" width="134" height="30" rx="7" fill="#DCFCE7"/>
      <text x="551" y="118" text-anchor="middle" font-size="11.2" font-weight="700" fill="#14533E">133 Audits ✓</text>
      <rect x="484" y="136" width="134" height="30" rx="7" fill="#EDE9FE"/>
      <text x="551" y="155" text-anchor="middle" font-size="11.2" font-weight="700" fill="#4C1D95">13 Gov · 10 Syn</text>
      <rect x="484" y="173" width="134" height="30" rx="7" fill="#EFF6FF"/>
      <text x="551" y="192" text-anchor="middle" font-size="11.2" font-weight="800" fill="#1E5AA8">693 Total Files</text>

      <rect x="480" y="220" width="142" height="66" rx="10" fill="#E5F5F2"/>
      <text x="551" y="246" text-anchor="middle" font-size="12.5" font-weight="800" fill="#14533E">Cent = 0.12 ↓</text>
      <text x="551" y="268" text-anchor="middle" font-size="11" font-weight="700" fill="#1F5F5B">3.15× output @128</text>
    </svg>
    """

    # Mode (b): Centralized Star Hub (Kimi)
    hub_cx, hub_cy = 232, 166
    spokes, sats = [], []
    for idx, deg in enumerate([0, 45, 90, 135, 180, 225, 270, 315]):
        rad = math.radians(deg)
        sx = hub_cx + 130 * math.cos(rad)
        sy = hub_cy + 102 * math.sin(rad)
        spokes.append(f'<line x1="{hub_cx}" y1="{hub_cy}" x2="{sx:.1f}" y2="{sy:.1f}" stroke="#D6983A" stroke-width="2.4" opacity="0.72"/>')
        sats.append(bot_svg("c-attentive" if idx % 2 == 0 else "c-curious", sx, sy, 54))

    mode_b_svg = f"""
    <svg width="100%" height="320" viewBox="0 0 652 320">
      <rect x="16" y="20" width="434" height="282" rx="14" fill="#FFFFFF"/>
      <ellipse cx="{hub_cx}" cy="{hub_cy}" rx="130" ry="102" fill="none" stroke="#F3D49B" stroke-width="1.5" stroke-dasharray="6 4"/>
      {''.join(spokes)}
      {''.join(sats)}

      <circle cx="{hub_cx}" cy="{hub_cy}" r="50" fill="#FEF3C7" stroke="#D97706" stroke-width="2.4"/>
      {bot_svg("c-speaking", hub_cx, hub_cy + 2, 84)}
      <rect x="{hub_cx - 52}" y="{hub_cy + 36}" width="104" height="22" rx="11" fill="#D6983A"/>
      <text x="{hub_cx}" y="{hub_cy + 51}" text-anchor="middle" font-size="11" font-weight="800" fill="#FFFFFF">Central Hub</text>

      <rect x="28" y="30" width="150" height="24" rx="12" fill="#FDF6E8"/>
      <text x="103" y="46" text-anchor="middle" font-size="10.8" font-weight="700" fill="#92400E">“DM your notes to me!”</text>

      <!-- Right Output Card -->
      <rect x="466" y="20" width="170" height="282" rx="14" fill="#FFFFFF"/>
      <text x="551" y="46" text-anchor="middle" font-size="12.5" font-weight="800" fill="#784B0D">/project Output</text>
      <rect x="484" y="66" width="134" height="36" rx="7" fill="#FEF3C7"/>
      <text x="551" y="88" text-anchor="middle" font-size="11.2" font-weight="700" fill="#784B0D">313 Docs / Notes</text>
      <rect x="484" y="112" width="134" height="32" rx="7" fill="#DCFCE7"/>
      <text x="551" y="132" text-anchor="middle" font-size="11.2" font-weight="700" fill="#14533E">58 Audits</text>
      <rect x="484" y="154" width="134" height="32" rx="7" fill="#F1F5F9"/>
      <text x="551" y="174" text-anchor="middle" font-size="11.2" font-weight="600" fill="#475569">1 Code File</text>

      <rect x="480" y="220" width="142" height="66" rx="10" fill="#FDF6E8"/>
      <text x="551" y="246" text-anchor="middle" font-size="12.5" font-weight="800" fill="#92400E">Cent = 0.50 ↑</text>
      <text x="551" y="268" text-anchor="middle" font-size="11" font-weight="700" fill="#B45309">926 Msgs (377 DM)</text>
    </svg>
    """

    # Mode (c): Capacity Plateau (GLM-Flash)
    mode_c_svg = f"""
    <svg width="100%" height="320" viewBox="0 0 652 320">
      <!-- Left: Thriving N=64 Core -->
      <rect x="16" y="20" width="206" height="282" rx="14" fill="#FFFFFF"/>
      <rect x="30" y="32" width="138" height="24" rx="12" fill="#4CA89A"/>
      <text x="99" y="48" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">N = 64 Sweet Spot</text>
      <line x1="72" y1="122" x2="160" y2="122" stroke="#4CA89A" stroke-width="2.4"/>
      <line x1="72" y1="122" x2="116" y2="196" stroke="#4CA89A" stroke-width="2.4"/>
      <line x1="160" y1="122" x2="116" y2="196" stroke="#4CA89A" stroke-width="2.4"/>
      {bot_svg("b-relieved", 72, 122, 66)}
      {bot_svg("b-speaking", 160, 122, 66)}
      {bot_svg("b-focused", 116, 196, 68)}
      <text x="119" y="262" text-anchor="middle" font-size="12" font-weight="800" fill="#14533E">73% Connected</text>
      <text x="119" y="282" text-anchor="middle" font-size="10.8" font-weight="600" fill="#1F5F5B">5× output jump</text>

      <!-- Capacity Wall -->
      <line x1="238" y1="20" x2="238" y2="302" stroke="#D97706" stroke-width="3.2" stroke-dasharray="7 5"/>
      <rect x="208" y="146" width="60" height="28" rx="10" fill="#FEF3C7" stroke="#D97706" stroke-width="1.3"/>
      <text x="238" y="164" text-anchor="middle" font-size="11" font-weight="800" fill="#92400E">CAP</text>

      <!-- Right: Disconnected N=128 Spillover -->
      <rect x="254" y="20" width="196" height="282" rx="14" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.3" stroke-dasharray="4 3"/>
      <rect x="268" y="32" width="144" height="24" rx="12" fill="#64748B"/>
      <text x="340" y="48" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">N = 128 Spillover</text>
      {bot_svg("b-squinting", 304, 118, 58)}
      {bot_svg("b-confused", 398, 126, 58)}
      {bot_svg("b-squinting", 304, 204, 58)}
      {bot_svg("b-confused", 398, 206, 58)}
      <text x="352" y="262" text-anchor="middle" font-size="12" font-weight="800" fill="#475569">9% Connected ↓</text>
      <text x="352" y="282" text-anchor="middle" font-size="10.8" font-weight="600" fill="#64748B">“Too crowded past 64”</text>

      <!-- Output Card: Flat 229 = 229 -->
      <rect x="466" y="20" width="170" height="282" rx="14" fill="#FFFFFF"/>
      <text x="551" y="46" text-anchor="middle" font-size="12.5" font-weight="800" fill="#14533E">Flat Ceiling</text>
      <rect x="484" y="74" width="134" height="48" rx="8" fill="#E5F5F2"/>
      <text x="551" y="95" text-anchor="middle" font-size="11" font-weight="700" fill="#14533E">N = 64</text>
      <text x="551" y="114" text-anchor="middle" font-size="12.5" font-weight="800" fill="#0F172A">229 Files</text>
      <text x="551" y="144" text-anchor="middle" font-size="18" font-weight="800" fill="#64748B">=</text>
      <rect x="484" y="154" width="134" height="48" rx="8" fill="#F1F5F9"/>
      <text x="551" y="175" text-anchor="middle" font-size="11" font-weight="700" fill="#475569">N = 128</text>
      <text x="551" y="194" text-anchor="middle" font-size="12.5" font-weight="800" fill="#334155">229 Files</text>

      <rect x="480" y="224" width="142" height="62" rx="10" fill="#FDF6E8"/>
      <text x="551" y="250" text-anchor="middle" font-size="12.2" font-weight="800" fill="#92400E">1.00× Flat</text>
      <text x="551" y="270" text-anchor="middle" font-size="10.8" font-weight="600" fill="#784B0D">Per-agent halved</text>
    </svg>
    """

    # Mode (d): Bureaucratic Collapse (Nemotron)
    chaos_pts = [(80, 102), (180, 88), (288, 96), (390, 110), (96, 224), (208, 236), (324, 228), (402, 206), (234, 162)]
    tangle = []
    for i in range(len(chaos_pts)):
        for j in range(i + 1, len(chaos_pts)):
            if (i + j) % 2 == 0 or abs(i - j) <= 2:
                x1, y1 = chaos_pts[i]
                x2, y2 = chaos_pts[j]
                col = "#DF5A63" if (i * j) % 3 == 0 else "#94A3B8"
                tangle.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{col}" stroke-width="1.5" opacity="0.48"/>')

    mode_d_svg = f"""
    <svg width="100%" height="320" viewBox="0 0 652 320">
      <rect x="16" y="20" width="434" height="282" rx="14" fill="#FFFFFF"/>
      {''.join(tangle)}

      {bot_svg("d-worried", 80, 102, 62)}
      {bot_svg("d-confused", 180, 88, 60)}
      {bot_svg("d-worried", 288, 96, 62)}
      {bot_svg("d-confused", 390, 110, 58)}
      {bot_svg("d-confused", 96, 224, 60)}
      {bot_svg("d-worried", 208, 236, 62)}
      {bot_svg("d-confused", 328, 228, 60)}
      {bot_svg("d-worried", 234, 162, 68)}

      <rect x="176" y="30" width="118" height="24" rx="12" fill="#FEE2E2"/>
      <text x="235" y="46" text-anchor="middle" font-size="11" font-weight="800" fill="#991B1B">1,286 sync pairs</text>
      <rect x="28" y="152" width="84" height="24" rx="10" fill="#FEF2F2" stroke="#F87171" stroke-width="1.1"/>
      <text x="70" y="168" text-anchor="middle" font-size="10.8" font-weight="700" fill="#991B1B">“Status?”</text>
      <rect x="334" y="154" width="104" height="24" rx="10" fill="#FEF2F2" stroke="#F87171" stroke-width="1.1"/>
      <text x="386" y="170" text-anchor="middle" font-size="10.8" font-weight="700" fill="#991B1B">“Sync #ch7!”</text>

      <rect x="108" y="268" width="250" height="24" rx="12" fill="#FEE2E2"/>
      <text x="233" y="284" text-anchor="middle" font-size="11" font-weight="800" fill="#991B1B">“So many messages, no code!”</text>

      <!-- Almost Empty Output Tray -->
      <rect x="466" y="20" width="170" height="282" rx="14" fill="#FFFFFF"/>
      <text x="551" y="46" text-anchor="middle" font-size="12.5" font-weight="800" fill="#881337">/project Output</text>

      <rect x="484" y="68" width="134" height="128" rx="10" fill="#FAFAFA" stroke="#CBD5E1" stroke-width="1.3" stroke-dasharray="4 3"/>
      <text x="551" y="114" text-anchor="middle" font-size="11.5" font-weight="600" fill="#94A3B8">(mostly empty)</text>
      <rect x="496" y="156" width="110" height="28" rx="6" fill="#FFE4E6"/>
      <text x="551" y="174" text-anchor="middle" font-size="11" font-weight="800" fill="#9F1239">29 Files (0.23/ag)</text>

      <rect x="480" y="216" width="142" height="68" rx="10" fill="#FDEEEF"/>
      <text x="551" y="244" text-anchor="middle" font-size="12.5" font-weight="800" fill="#991B1B">0.49× Collapse</text>
      <text x="551" y="266" text-anchor="middle" font-size="11" font-weight="700" fill="#B91C1C">Quality −12% ↓</text>
    </svg>
    """

    body = f"""
    <div style="display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:14px;padding:12px 14px;height:100%;">
      <div class="tile" style="background:#EAF1FB;">
        <div class="tile-bar-row" style="background:#5483D6;">
          <span>(a) Decentralized Federation</span>
          <span class="tile-pill">DeepSeek-V4.1-Flash · N = 128</span>
        </div>
        <div class="tile-body">{mode_a_svg}</div>
      </div>

      <div class="tile" style="background:#FDF6E8;">
        <div class="tile-bar-row" style="background:#D6983A;">
          <span>(b) Centralized Star Hub</span>
          <span class="tile-pill">Kimi-K3.1-Pro · N = 128</span>
        </div>
        <div class="tile-body">{mode_b_svg}</div>
      </div>

      <div class="tile" style="background:#E5F5F2;">
        <div class="tile-bar-row" style="background:#4CA89A;">
          <span>(c) Capacity Plateau</span>
          <span class="tile-pill">GLM-5.3-Flash · N = 64 → 128</span>
        </div>
        <div class="tile-body">{mode_c_svg}</div>
      </div>

      <div class="tile" style="background:#FDEEEF;">
        <div class="tile-bar-row" style="background:#DF747B;">
          <span>(d) Bureaucratic Collapse (Brooks’s Law)</span>
          <span class="tile-pill">Nemotron-3-Ultra · N = 128</span>
        </div>
        <div class="tile-body">{mode_d_svg}</div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


def _render_chrome(html_path: Path, png_path: Path, pdf_path: Path, width: int, height: int) -> None:
    common = [
        "google-chrome", "--headless", "--no-sandbox", "--disable-gpu",
        "--disable-dev-shm-usage", "--disable-software-rasterizer",
        "--disable-background-networking", "--disable-sync", "--no-first-run",
        "--disable-extensions", "--run-all-compositor-stages-before-draw",
    ]
    url = html_path.resolve().as_uri()
    for out_file, extra in [
        (png_path, [f"--window-size={width},{height}", "--force-device-scale-factor=3", f"--screenshot={png_path}"]),
        (pdf_path, ["--no-pdf-header-footer", f"--print-to-pdf={pdf_path}"]),
    ]:
        if out_file.exists():
            out_file.unlink()
        proc = subprocess.Popen(common + extra + [url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 20.0
        try:
            while time.monotonic() < deadline:
                if out_file.is_file() and out_file.stat().st_size > 5000:
                    time.sleep(0.3)
                    break
                if proc.poll() is not None:
                    break
                time.sleep(0.15)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
        if not out_file.is_file() or out_file.stat().st_size == 0:
            raise RuntimeError(f"Chrome failed to render {out_file}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data", type=Path, default=Path(__file__).resolve().parents[1] / "figures/plot_bundle.json")
    ap.add_argument("--out", type=Path, default=Path(__file__).resolve().parents[1] / "figures")
    args = ap.parse_args()

    bundle = json.loads(args.data.read_text())
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not (out_dir / "assets/finding-agents.svg").is_file():
        raise FileNotFoundError(f"Missing agent sprite sheet at {out_dir / 'assets/finding-agents.svg'}")

    specs = [
        ("fig1_framework", build_fig1_html(bundle)),
        ("fig2_sample_datapoint", build_fig2_html(bundle)),
        ("fig3_emergent_modes", build_fig3_html()),
    ]
    for stem, (w, h, html) in specs:
        html_path = out_dir / f".{stem}.html"
        html_path.write_text(html, encoding="utf-8")
        try:
            png_path = out_dir / f"{stem}.png"
            pdf_path = out_dir / f"{stem}.pdf"
            _render_chrome(html_path, png_path, pdf_path, w, h)
            print(f"Rendered {stem}: PNG={png_path.stat().st_size/1024:.1f}KB | PDF={pdf_path.stat().st_size/1024:.1f}KB")
        finally:
            html_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
