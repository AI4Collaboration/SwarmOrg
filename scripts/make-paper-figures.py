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
  color: #243040;
  font-family: "Liberation Sans", "DejaVu Sans", "Helvetica Neue", Arial, sans-serif;
  -webkit-font-smoothing: antialiased;
  overflow: hidden;
}
.serif {
  font-family: "Liberation Serif", Georgia, "DejaVu Serif", "Times New Roman", serif;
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
  font-family: "Liberation Serif", Georgia, "DejaVu Serif", serif;
  font-size: 14.5px;
  font-weight: 700;
  letter-spacing: 0.01em;
  text-align: center;
  flex-shrink: 0;
}
.tile-bar-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 7px 14px;
  color: #ffffff;
  font-family: "Liberation Serif", Georgia, "DejaVu Serif", serif;
  font-size: 14.5px;
  font-weight: 700;
  letter-spacing: 0.01em;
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
# FIGURE 1: Borderless Editorial 3-Panel Overview of SwarmOrg
# Flow: Open-Ended Research Problems (↓) Up to 128-Agent Swarm (→) Emergent Structure Taxonomy
# Canvas: 1350 x 520 px  (ICML 6.75 x 2.60 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig1_html(bundle: dict) -> tuple[int, int, str]:
    W, H = 1350, 520
    SERIF = '"Liberation Serif", Georgia, "DejaVu Serif", serif'

    # Cohesive muted editorial palette (slate blue, sage teal, warm ochre, dusty coral, muted plum)
    def _lerp_rgb(c1: tuple[int, int, int], c2: tuple[int, int, int], t: float) -> str:
        t = max(0.0, min(1.0, t))
        return f"#{int(round(c1[0]+(c2[0]-c1[0])*t)):02X}{int(round(c1[1]+(c2[1]-c1[1])*t)):02X}{int(round(c1[2]+(c2[2]-c1[2])*t)):02X}"

    def _vortex_color(rad: float) -> str:
        t = max(0.0, min(1.0, (rad - 0.12) / 0.92))
        if t < 0.30:
            return _lerp_rgb((212, 108, 48), (228, 158, 72), t / 0.30)      # warm terracotta -> ochre
        if t < 0.62:
            return _lerp_rgb((74, 118, 192), (56, 144, 178), (t - 0.30) / 0.32)  # slate blue -> ocean
        return _lerp_rgb((66, 166, 168), (74, 168, 152), (t - 0.62) / 0.38)      # seafoam teal

    # 10 borderless scientific illustrations floating directly on soft pastel blue (#EAF1F9)
    # Grid centers: cols x = 70, 197, 324, 451, 578 | rows art_cy = 44 (row0), 141 (row1)

    # 1) 3D Navier-Stokes (70, 44): depth-sorted 3D axisymmetric swirling vortex
    ns_cx, ns_cy, ns_rx, ns_rz = 70.0, 44.0, 33.0, 26.5
    cos_t, sin_t = math.cos(math.radians(15.0)), math.sin(math.radians(15.0))
    def _proj3d(x: float, y: float, z: float) -> tuple[float, float, float]:
        return ns_cx + x * ns_rx, ns_cy - (z * cos_t + y * sin_t * 0.40) * ns_rz, y * cos_t - z * sin_t
    ns_segs: list[tuple[float, str]] = []
    ax_top, ax_bot = _proj3d(0.0, 0.0, 1.12), _proj3d(0.0, 0.0, -1.10)
    ns_segs.append((0.0, f'<line x1="{ax_bot[0]:.1f}" y1="{ax_bot[1]:.1f}" x2="{ax_top[0]:.1f}" y2="{ax_top[1]:.1f}" stroke="#7B8DA6" stroke-width="0.95"/><polygon points="{ax_top[0]:.1f},{ax_top[1]-2.6:.1f} {ax_top[0]-2.1:.1f},{ax_top[1]+1.6:.1f} {ax_top[0]+2.1:.1f},{ax_top[1]+1.6:.1f}" fill="#5B6E87"/>'))
    for sign in (1.0, -1.0):
        for k in range(8):
            r = 0.90 + 0.24 * ((k * 7) % 5) / 4.0
            th = (2.0 * math.pi * k / 8.0) + (0.35 if sign < 0 else 0.0)
            z = sign * (0.04 + 0.06 * ((k * 3) % 4) / 3.0)
            pts = []
            for _ in range(44):
                pts.append((*_proj3d(r * math.cos(th), r * math.sin(th), z), r))
                r *= math.exp(-0.78 * 0.048)
                z *= math.exp(1.92 * 0.78 * 0.048)
                th += (2.85 / (r * r + 0.28) ** 0.55) * 0.048
                if abs(z) > 1.08 or r < 0.08:
                    break
            for i in range(len(pts) - 1):
                x1, y1, d1, r1 = pts[i]
                x2, y2, d2, r2 = pts[i + 1]
                dm, rm = 0.5 * (d1 + d2), 0.5 * (r1 + r2)
                frac = i / max(1, len(pts) - 2)
                sw = (0.55 + 1.08 * (math.sin(math.pi * max(0.05, min(0.95, frac))) ** 0.65)) * (0.78 + 0.28 * max(0.0, min(1.0, (dm + 1.0) / 2.0)))
                op = 0.62 + 0.34 * max(0.0, min(1.0, (dm + 1.0) / 2.0))
                ns_segs.append((dm, f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="{_vortex_color(rm)}" stroke-width="{sw:.2f}" stroke-linecap="round" opacity="{op:.2f}"/>'))
    ns_segs.sort(key=lambda it: it[0])
    art_ns = "\n      ".join(s for _, s in ns_segs)

    # 2) 3D Euler Blowup (197, 44): opposing axisymmetric shear converging on wall singularity
    art_euler = """
      <defs>
        <radialGradient id="eu-hot" cx="50%" cy="50%" r="50%">
          <stop offset="0%" stop-color="#D46C30" stop-opacity="0.92"/>
          <stop offset="55%" stop-color="#CF656D" stop-opacity="0.40"/>
          <stop offset="100%" stop-color="#CF656D" stop-opacity="0"/>
        </radialGradient>
      </defs>
      <path d="M158 22 C184 22, 212 27, 232 42" fill="none" stroke="#4D79C2" stroke-width="1.65" stroke-linecap="round"/>
      <path d="M158 31 C186 31, 211 35, 232 43" fill="none" stroke="#489F92" stroke-width="1.5" stroke-linecap="round"/>
      <path d="M158 40 C188 40, 213 41, 233 44" fill="none" stroke="#6EB3A8" stroke-width="1.35" stroke-linecap="round"/>
      <path d="M158 66 C184 66, 212 61, 232 46" fill="none" stroke="#4D79C2" stroke-width="1.65" stroke-linecap="round"/>
      <path d="M158 57 C186 57, 211 53, 232 45" fill="none" stroke="#489F92" stroke-width="1.5" stroke-linecap="round"/>
      <path d="M158 48 C188 48, 213 47, 233 44" fill="none" stroke="#6EB3A8" stroke-width="1.35" stroke-linecap="round"/>
      <line x1="235" y1="16" x2="235" y2="72" stroke="#6B7E96" stroke-width="1.6"/>
      <circle cx="234" cy="44" r="12" fill="url(#eu-hot)"/>
      <circle cx="234" cy="44" r="3.2" fill="#C4515A"/>
    """

    # 3) Circle Packing (324, 44): real verified n=32 packing from plot_bundle.json in muted editorial blues/teals
    cp_circles = bundle["fig2_n32_circles"]
    cp_radii = [c[2] for c in cp_circles]
    cp_rmin, cp_rmax = min(cp_radii), max(cp_radii)
    cp_x0, cp_y0, cp_sz = 294.0, 14.0, 60.0
    cp_elems = [f'<rect x="{cp_x0:.1f}" y="{cp_y0:.1f}" width="{cp_sz:.1f}" height="{cp_sz:.1f}" rx="3" fill="#F7FAFE" stroke="#364C68" stroke-width="1.3"/>']
    for cx, cy, r in cp_circles:
        t = (r - cp_rmin) / max(1e-9, cp_rmax - cp_rmin)
        fill, stk = ("#74BEB3", "#2E746B") if t < 0.35 else (("#6FA4DC", "#2F5E9A") if t < 0.72 else ("#4C76BE", "#274378"))
        px, py, pr = cp_x0 + cx * cp_sz, cp_y0 + (1.0 - cy) * cp_sz, max(1.1, r * cp_sz - 0.25)
        cp_elems.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{pr:.1f}" fill="{fill}" fill-opacity="0.90" stroke="{stk}" stroke-width="0.6"/>')
    art_cp = "\n      ".join(cp_elems)

    # 4) Ramsey R(5, 5) (451, 44): clean 9-vertex symmetric red/blue K_9 graph
    r_cx, r_cy, r_rad, n_v = 451.0, 44.0, 28.0, 9
    v_pts = [(r_cx + r_rad * math.cos(-math.pi / 2 + 2 * math.pi * i / n_v), r_cy + r_rad * math.sin(-math.pi / 2 + 2 * math.pi * i / n_v)) for i in range(n_v)]
    ram_lines = []
    for pass_red in (False, True):
        for i in range(n_v):
            for j in range(i + 1, n_v):
                d = min((j - i) % n_v, (i - j) % n_v)
                is_red = d in (1, 2)
                if is_red != pass_red:
                    continue
                ram_lines.append(f'<line x1="{v_pts[i][0]:.1f}" y1="{v_pts[i][1]:.1f}" x2="{v_pts[j][0]:.1f}" y2="{v_pts[j][1]:.1f}" stroke="{"#CF656D" if is_red else "#4D79C2"}" stroke-width="{"1.35" if d==1 else "1.0"}" opacity="{"0.85" if is_red else "0.72"}"/>')
    for x, y in v_pts:
        ram_lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="2.8" fill="#243040" stroke="#EAF1F9" stroke-width="0.9"/>')
    art_ram = "\n      ".join(ram_lines)

    # 5) MatMul Rank (578, 44): clean A x B = C tiled matrices floating directly on pastel blue
    mm_elems = []
    cell = 6.9
    for mx0, my0, mode in [(532.0, 32.0, "row"), (566.5, 32.0, "col"), (601.0, 32.0, "cell")]:
        for rr in range(3):
            for cc in range(3):
                if mode == "row":
                    fill, stk = ("#489F92", "#2C6E64") if rr == 1 else ("#CFEAE5", "#7ABFB4")
                elif mode == "col":
                    fill, stk = ("#7F6BB8", "#55438A") if cc == 1 else ("#E3DCF5", "#AFA0DC")
                else:
                    fill, stk = ("#D0883E", "#965B1F") if (rr == 1 and cc == 1) else ("#D4E2F6", "#8BAEDB")
                mm_elems.append(f'<rect x="{mx0 + cc*cell:.1f}" y="{my0 + rr*cell:.1f}" width="{cell-0.9:.1f}" height="{cell-0.9:.1f}" rx="1.2" fill="{fill}" stroke="{stk}" stroke-width="0.6"/>')
    mm_elems.append('<text x="559.5" y="46" text-anchor="middle" font-size="11" font-weight="700" fill="#526478">×</text>')
    mm_elems.append('<text x="594.0" y="46" text-anchor="middle" font-size="11" font-weight="700" fill="#526478">=</text>')
    mm_elems.append(f'<text x="542" y="65" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.2" font-weight="700" fill="#2C6E64">A</text>')
    mm_elems.append(f'<text x="576.5" y="65" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.2" font-weight="700" fill="#55438A">B</text>')
    mm_elems.append(f'<text x="611" y="65" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.2" font-weight="700" fill="#3B5B8C">C</text>')
    mm_elems.append(f'<text x="576.5" y="23" text-anchor="middle" font-family={SERIF!r} font-size="9.5" font-weight="700" fill="#55438A">rank(⟨n,m,p⟩)</text>')
    art_mm = "\n      ".join(mm_elems)

    # 6) Collatz 3x+1 (70, 141): clean hailstone orbit trajectory floating directly on canvas
    art_collatz = f"""
      <line x1="28" y1="163" x2="112" y2="163" stroke="#9DB4D0" stroke-width="1.1"/>
      <line x1="28" y1="117" x2="28" y2="163" stroke="#9DB4D0" stroke-width="1.1"/>
      <polyline points="30,154 38,140 45,147 53,128 60,138 68,120 75,134 83,144 90,150 98,156 105,159 111,161" fill="none" stroke="#4D79C2" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round"/>
      <circle cx="68" cy="120" r="3.2" fill="#D0883E" stroke="#EAF1F9" stroke-width="1"/>
      <circle cx="111" cy="161" r="3.2" fill="#489F92" stroke="#EAF1F9" stroke-width="1"/>
      <text x="110" y="128" text-anchor="end" font-family={SERIF!r} font-style="italic" font-size="9.2" font-weight="700" fill="#3B5B8C">3n+1</text>
    """

    # 7) Erdos-Straus (197, 141): clean Egyptian unit-fraction decomposition
    art_es = f"""
      <text x="197" y="133" text-anchor="middle" font-family={SERIF!r} font-size="10.8" font-weight="700" fill="#243040">4/n = 1/x + 1/y + 1/z</text>
      <rect x="155" y="143" width="46" height="16" rx="4" fill="#4D79C2"/>
      <rect x="203" y="143" width="23" height="16" rx="4" fill="#489F92"/>
      <rect x="228" y="143" width="11" height="16" rx="3" fill="#D0883E"/>
      <text x="178" y="154.5" text-anchor="middle" font-size="8.6" font-weight="700" fill="#FFFFFF">1/x</text>
      <text x="214.5" y="154.5" text-anchor="middle" font-size="8.2" font-weight="700" fill="#FFFFFF">1/y</text>
    """

    # 8) Cap Set F_3^n (324, 141): crisp 3x3 affine grid highlighting max 3-AP-free cap set
    cs_elems = []
    cap_on = {(0, 0), (0, 2), (2, 0), (2, 2)}
    for r in range(3):
        y = 121 + r * 20
        cs_elems.append(f'<line x1="302" y1="{y}" x2="346" y2="{y}" stroke="#A6BCD6" stroke-width="1.15"/>')
    for c in range(3):
        x = 302 + c * 22
        cs_elems.append(f'<line x1="{x}" y1="121" x2="{x}" y2="161" stroke="#A6BCD6" stroke-width="1.15"/>')
    for r in range(3):
        for c in range(3):
            x, y = 302 + c * 22, 121 + r * 20
            if (r, c) in cap_on:
                cs_elems.append(f'<circle cx="{x}" cy="{y}" r="5.5" fill="#7F6BB8" stroke="#EAF1F9" stroke-width="1.3"/>')
            else:
                cs_elems.append(f'<circle cx="{x}" cy="{y}" r="3.2" fill="#9BB3CE"/>')
    art_cap = "\n      ".join(cs_elems)

    # 9) Autoconvolution C_1 (451, 141): step bars + f*f curve + dashed C_1 bound
    art_auto = f"""
      <line x1="410" y1="163" x2="492" y2="163" stroke="#9DB4D0" stroke-width="1.1"/>
      <rect x="420" y="146" width="8" height="17" rx="1" fill="#96BAE2"/>
      <rect x="430" y="137" width="8" height="26" rx="1" fill="#6F9CD3"/>
      <rect x="440" y="148" width="8" height="15" rx="1" fill="#96BAE2"/>
      <rect x="450" y="140" width="8" height="23" rx="1" fill="#6F9CD3"/>
      <rect x="460" y="134" width="8" height="29" rx="1" fill="#4D79C2"/>
      <rect x="470" y="145" width="8" height="18" rx="1" fill="#96BAE2"/>
      <path d="M411 162 Q432 130, 451 124 Q470 130, 491 162" fill="none" stroke="#489F92" stroke-width="2.1"/>
      <line x1="410" y1="124" x2="492" y2="124" stroke="#CF656D" stroke-width="1.25" stroke-dasharray="3 2"/>
      <text x="490" y="120.5" text-anchor="end" font-family={SERIF!r} font-style="italic" font-size="9.0" font-weight="700" fill="#B54952">C₁</text>
    """

    # 10) Splay Trees (578, 141): BST with curved splay-to-root arrow
    art_splay = """
      <line x1="578" y1="122" x2="557" y2="139" stroke="#859BB6" stroke-width="1.6"/>
      <line x1="578" y1="122" x2="601" y2="139" stroke="#859BB6" stroke-width="1.6"/>
      <line x1="557" y1="139" x2="544" y2="158" stroke="#859BB6" stroke-width="1.6"/>
      <line x1="557" y1="139" x2="570" y2="158" stroke="#859BB6" stroke-width="1.6"/>
      <path d="M542 152 Q534 126, 568 121" fill="none" stroke="#D0883E" stroke-width="1.9" stroke-dasharray="3 2"/>
      <polygon points="565,117.5 571.5,121 565,124.5" fill="#D0883E"/>
      <circle cx="578" cy="122" r="5.3" fill="#4D79C2" stroke="#EAF1F9" stroke-width="1.2"/>
      <circle cx="557" cy="139" r="4.8" fill="#7CA3D9" stroke="#EAF1F9" stroke-width="1.2"/>
      <circle cx="601" cy="139" r="4.8" fill="#8EA3BD" stroke="#EAF1F9" stroke-width="1.2"/>
      <circle cx="544" cy="158" r="5.1" fill="#D0883E" stroke="#EAF1F9" stroke-width="1.2"/>
      <circle cx="570" cy="158" r="4.4" fill="#8EA3BD" stroke="#EAF1F9" stroke-width="1.2"/>
    """

    # Assemble all 10 problems directly on the open soft pastel blue canvas (NO nested white card boxes!)
    labels = [
        (70, 91, "3D Navier–Stokes"),
        (197, 91, "3D Euler Blowup"),
        (324, 91, "Circle Packing"),
        (451, 91, "Ramsey R(5, 5)"),
        (578, 91, "MatMul Rank"),
        (70, 189, "Collatz 3x + 1"),
        (197, 189, "Erdős–Straus"),
        (324, 189, 'Cap Set F<tspan dy="2.5" font-size="8.6">3</tspan><tspan dy="-5.5" font-size="8.6">n</tspan>'),
        (451, 189, "Autoconvolution"),
        (578, 189, "Splay Trees"),
    ]
    labels_svg = "\n      ".join(
        f'<text x="{lx}" y="{ly}" text-anchor="middle" font-family={SERIF!r} font-size="11.8" font-weight="700" fill="#243040">{lbl}</text>'
        for lx, ly, lbl in labels
    )

    problems_svg = f"""
    <svg width="100%" height="205" viewBox="0 0 648 205">
      <!-- Subtle single editorial midline dividing the two rows of open problems -->
      <line x1="20" y1="103" x2="628" y2="103" stroke="#D3E0F0" stroke-width="1" stroke-dasharray="4 4"/>
      {art_ns}
      {art_euler}
      {art_cp}
      {art_ram}
      {art_mm}
      {art_collatz}
      {art_es}
      {art_cap}
      {art_auto}
      {art_splay}
      {labels_svg}
    </svg>
    """

    # Block 2 (Bottom-Left, 648 x 199 body): Organic, borderless 16-agent swarm cloud (all upright, zero head tilt!)
    swarm_nodes = [
        # Organic staggered upper arc (8 upright robots)
        ("a-curious",   56,  64), ("b-focused",  132,  58), ("c-speaking", 210,  66), ("d-attentive", 288,  58),
        ("a-focused",  366,  65), ("b-curious",  442,  59), ("c-relieved", 518,  66), ("d-curious",   592,  60),
        # Organic staggered lower arc (8 upright robots -> 16 total!)
        ("b-attentive", 86, 122), ("c-curious",  164, 117), ("d-focused",  244, 124), ("a-speaking",  324, 117),
        ("b-relieved", 404, 124), ("c-focused",  482, 117), ("d-curious",  556, 123), ("a-attentive",  34, 116),
    ]
    # Replace the last node cleanly so spacing is balanced left-to-right (8 top + 8 bottom, organic horizontal offset!)
    swarm_nodes = [
        ("a-curious",   52,  66), ("b-focused",  128,  58), ("c-speaking", 206,  68), ("d-attentive", 284,  59),
        ("a-focused",  362,  67), ("b-curious",  440,  58), ("c-relieved", 518,  67), ("d-curious",   594,  60),
        ("b-attentive", 70, 124), ("c-curious",  148, 118), ("d-focused",  226, 126), ("a-speaking",  304, 119),
        ("b-relieved", 382, 126), ("c-focused",  460, 118), ("d-curious",  538, 125), ("a-attentive", 606, 118),
    ]
    # Curved organic peer-messaging links between neighboring swarm members
    swarm_edges = [
        (0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6), (6, 7),
        (8, 9), (9, 10), (10, 11), (11, 12), (12, 13), (13, 14), (14, 15),
        (0, 8), (1, 9), (2, 10), (3, 11), (4, 12), (5, 13), (6, 14), (7, 15),
        (1, 10), (3, 12), (5, 14),
    ]
    s_links = []
    for u, v in swarm_edges:
        x1, y1 = swarm_nodes[u][1], swarm_nodes[u][2]
        x2, y2 = swarm_nodes[v][1], swarm_nodes[v][2]
        mx, my = 0.5 * (x1 + x2), 0.5 * (y1 + y2) - 8
        s_links.append(f'<path d="M{x1} {y1} Q{mx:.1f} {my:.1f} {x2} {y2}" fill="none" stroke="#5EA99E" stroke-width="1.35" stroke-dasharray="3.5 3" opacity="0.52"/>')
    s_bots = [bot_svg(var, x, y, 54) for var, x, y in swarm_nodes]

    swarm_svg = f"""
    <svg width="100%" height="199" viewBox="0 0 648 199">
      <!-- Editorial serif prompt line floating directly on seafoam canvas (no white pill box!) -->
      <text x="324" y="25" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="13.2" font-weight="700" fill="#1E524B">“No leader, no assigned roles — how do up to 128 agents self-organize?”</text>

      {"".join(s_links)}
      {"".join(s_bots)}

      <!-- Subtle hairline + clean editorial setting bar directly on canvas -->
      <line x1="24" y1="158" x2="624" y2="158" stroke="#BFE2DC" stroke-width="1"/>
      <text x="324" y="180" text-anchor="middle" font-family={SERIF!r} font-size="12.6" font-weight="700" fill="#1F3B38">N = 1 → 16 → 64 → 128   ·   40 turns   ·   Open messaging &amp; code   ·   <tspan fill="#A24149">No roles or leader</tspan></text>
    </svg>
    """

    # Block 3 (Right, 638 x 463 body): Literature-Grounded 2x2 Structural Taxonomy (borderless on #F3EFF9!)
    # Y-axis: Modularity (Newman 2006; Mintzberg 1980)
    # X-axis: Connectivity / Centralization (Leavitt 1951; Freeman 1979)
    # Quadrants: Federation (Horling & Lesser 2004), Wheel / Hierarchy (Leavitt 1951; Horling & Lesser 2004),
    #            Fragmented Network (Wasserman & Faust 1994; Borgatti 2006), All-Channel Network (Bavelas 1950; Leavitt 1951)
    emergent_svg = f"""
    <svg width="100%" height="463" viewBox="0 0 638 463">
      <!-- Vertical Axis: Modularity (Newman, 2006; Mintzberg, 1980) -->
      <line x1="42" y1="406" x2="42" y2="30" stroke="#6E5CA8" stroke-width="2.1" stroke-linecap="round"/>
      <polygon points="36.5,34 47.5,34 42,22" fill="#6E5CA8"/>
      <text x="19" y="216" text-anchor="middle" font-family={SERIF!r} font-size="13.2" font-weight="700" fill="#463578" transform="rotate(-90 19 216)">Modularity</text>
      <text x="42" y="16" text-anchor="middle" font-family={SERIF!r} font-size="10.2" font-weight="700" fill="#6E5CA8">High</text>
      <text x="42" y="422" text-anchor="middle" font-family={SERIF!r} font-size="10.2" font-weight="700" fill="#6E5CA8">Low</text>

      <!-- Horizontal Axis: Connectivity / Centralization (Leavitt, 1951; Freeman, 1979) -->
      <line x1="60" y1="424" x2="612" y2="424" stroke="#6E5CA8" stroke-width="2.1" stroke-linecap="round"/>
      <polygon points="608,418.5 608,429.5 620,424" fill="#6E5CA8"/>
      <text x="64" y="446" font-family={SERIF!r} font-size="10.4" font-weight="700" fill="#6E5CA8">Sparse / Distributed</text>
      <text x="340" y="446" text-anchor="middle" font-family={SERIF!r} font-size="12.8" font-weight="700" fill="#463578">Connectivity &amp; Centralization</text>
      <text x="614" y="446" text-anchor="end" font-family={SERIF!r} font-size="10.4" font-weight="700" fill="#6E5CA8">Dense / Centralized</text>

      <!-- Clean 2x2 hairline coordinate crosshairs (NO nested white boxes!) -->
      <line x1="340" y1="18" x2="340" y2="408" stroke="#CFC4E9" stroke-width="1.4" stroke-dasharray="5 4"/>
      <line x1="60" y1="214" x2="620" y2="214" stroke="#CFC4E9" stroke-width="1.4" stroke-dasharray="5 4"/>

      <!-- Q1 (Top-Left): Federation (Horling & Lesser, 2004) -->
      <text x="198" y="34" text-anchor="middle" font-family={SERIF!r} font-size="15" font-weight="700" fill="#2A4D8F">Federation</text>
      <text x="198" y="50" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.4" fill="#5A6B82">(Horling &amp; Lesser, 2004)</text>
      <rect x="78" y="62" width="106" height="94" rx="12" fill="#E3ECF9" stroke="#ADC5E8" stroke-width="1.1"/>
      <rect x="212" y="62" width="106" height="94" rx="12" fill="#DDF0EC" stroke="#A0D4CA" stroke-width="1.1"/>
      <line x1="184" y1="109" x2="212" y2="109" stroke="#5483D6" stroke-width="2.2" stroke-dasharray="4 3"/>
      <text x="131" y="77" text-anchor="middle" font-size="9.6" font-weight="700" fill="#2A4D8F">#solvers</text>
      <text x="265" y="77" text-anchor="middle" font-size="9.6" font-weight="700" fill="#23685F">#verify</text>
      {bot_svg("a-focused", 108, 108, 38)}
      {bot_svg("a-relieved", 154, 108, 38)}
      {bot_svg("a-curious", 131, 136, 38)}
      {bot_svg("b-curious", 242, 108, 38)}
      {bot_svg("b-relieved", 288, 108, 38)}
      {bot_svg("b-focused", 265, 136, 38)}
      <text x="198" y="177" text-anchor="middle" font-size="10.8" font-weight="600" fill="#465568">Semi-autonomous #channel teams</text>
      <text x="198" y="195" text-anchor="middle" font-size="11" font-weight="700" fill="#257456">Scales up at N = 128 ↑</text>

      <!-- Q2 (Top-Right): Wheel / Hierarchy (Leavitt, 1951; Horling & Lesser, 2004) -->
      <text x="480" y="34" text-anchor="middle" font-family={SERIF!r} font-size="15" font-weight="700" fill="#8C581A">Wheel / Hierarchy</text>
      <text x="480" y="50" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.4" fill="#6E6356">(Leavitt, 1951; Horling &amp; Lesser, 2004)</text>
      <circle cx="480" cy="109" r="44" fill="none" stroke="#DFC08B" stroke-width="1.4" stroke-dasharray="4 3"/>
      <line x1="480" y1="109" x2="436" y2="85" stroke="#C98A3A" stroke-width="1.8"/>
      <line x1="480" y1="109" x2="436" y2="133" stroke="#C98A3A" stroke-width="1.8"/>
      <line x1="480" y1="109" x2="524" y2="85" stroke="#C98A3A" stroke-width="1.8"/>
      <line x1="480" y1="109" x2="524" y2="133" stroke="#C98A3A" stroke-width="1.8"/>
      <line x1="480" y1="109" x2="480" y2="65" stroke="#C98A3A" stroke-width="1.8"/>
      <line x1="480" y1="109" x2="480" y2="153" stroke="#C98A3A" stroke-width="1.8"/>
      {bot_svg("c-curious", 436, 85, 30)}
      {bot_svg("c-curious", 436, 133, 30)}
      {bot_svg("c-curious", 524, 85, 30)}
      {bot_svg("c-curious", 524, 133, 30)}
      {bot_svg("c-curious", 480, 65, 30)}
      {bot_svg("c-curious", 480, 153, 30)}
      <circle cx="480" cy="109" r="23" fill="#FBEED3" stroke="#C98A3A" stroke-width="1.8"/>
      {bot_svg("c-speaking", 480, 109, 42)}
      <text x="480" y="177" text-anchor="middle" font-size="10.8" font-weight="600" fill="#465568">Single hub routing radial DMs</text>
      <text x="480" y="195" text-anchor="middle" font-size="11" font-weight="700" fill="#A1621B">High alignment, code bottleneck</text>

      <!-- Q3 (Bottom-Left): Fragmented Network (Wasserman & Faust, 1994; Borgatti, 2006) -->
      <text x="198" y="238" text-anchor="middle" font-family={SERIF!r} font-size="15" font-weight="700" fill="#23685F">Fragmented Network</text>
      <text x="198" y="254" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.4" fill="#5A6B82">(Wasserman &amp; Faust, 1994; Borgatti, 2006)</text>
      <circle cx="132" cy="312" r="39" fill="#DDF0EC" stroke="#5CA89C" stroke-width="1.4" stroke-dasharray="4 3"/>
      <line x1="112" y1="297" x2="152" y2="297" stroke="#489F92" stroke-width="1.8"/>
      <line x1="112" y1="297" x2="132" y2="330" stroke="#489F92" stroke-width="1.8"/>
      <line x1="152" y1="297" x2="132" y2="330" stroke="#489F92" stroke-width="1.8"/>
      {bot_svg("b-focused", 112, 297, 34)}
      {bot_svg("b-focused", 152, 297, 34)}
      {bot_svg("b-curious", 132, 330, 34)}
      <circle cx="218" cy="288" r="19" fill="#EAE4F5" stroke="#BEB3D8" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 218, 288, 31, 0.65)}
      <circle cx="272" cy="296" r="19" fill="#EAE4F5" stroke="#BEB3D8" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 272, 296, 31, 0.65)}
      <circle cx="238" cy="336" r="19" fill="#EAE4F5" stroke="#BEB3D8" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 238, 336, 31, 0.65)}
      <text x="198" y="381" text-anchor="middle" font-size="10.8" font-weight="600" fill="#465568">Disconnected components (low LCC)</text>
      <text x="198" y="399" text-anchor="middle" font-size="11" font-weight="700" fill="#465568">Output plateaus past N = 64</text>

      <!-- Q4 (Bottom-Right): All-Channel Network (Bavelas, 1950; Leavitt, 1951) -->
      <text x="480" y="238" text-anchor="middle" font-family={SERIF!r} font-size="15" font-weight="700" fill="#A13D45">All-Channel Network</text>
      <text x="480" y="254" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="10.4" fill="#6E5A5E">(Bavelas, 1950; Leavitt, 1951)</text>
      <line x1="406" y1="286" x2="554" y2="338" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="338" x2="554" y2="286" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="286" x2="480" y2="342" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="554" y1="286" x2="480" y2="342" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="338" x2="480" y2="282" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="554" y1="338" x2="480" y2="282" stroke="#CF656D" stroke-width="1.5" opacity="0.72"/>
      <line x1="406" y1="286" x2="554" y2="286" stroke="#CF656D" stroke-width="1.4" opacity="0.65"/>
      <line x1="406" y1="338" x2="554" y2="338" stroke="#CF656D" stroke-width="1.4" opacity="0.65"/>
      <line x1="480" y1="282" x2="480" y2="342" stroke="#CF656D" stroke-width="1.4" opacity="0.65"/>
      {bot_svg("d-worried", 406, 286, 37)}
      {bot_svg("d-confused", 480, 282, 37)}
      {bot_svg("d-worried", 554, 286, 37)}
      {bot_svg("d-confused", 406, 338, 37)}
      {bot_svg("d-worried", 480, 342, 37)}
      {bot_svg("d-confused", 554, 338, 37)}
      <text x="480" y="381" text-anchor="middle" font-size="10.8" font-weight="600" fill="#465568">Unstructured all-to-all sync overhead</text>
      <text x="480" y="399" text-anchor="middle" font-size="11" font-weight="700" fill="#B53D47">Brooks’s Law collapse ↓ (Brooks, 1975)</text>
    </svg>
    """

    body = f"""
    <div style="position:relative;display:flex;align-items:stretch;padding:12px 14px;height:100%;">
      <!-- Left Column (648px): Borderless 10-Problem Sheet -> Down Arrow -> Organic 16-Agent Swarm -->
      <div style="width:648px;flex-shrink:0;display:flex;flex-direction:column;">
        <div class="tile" style="background:#EAF1F9;height:238px;">
          <div class="tile-bar" style="background:#5483D6;">Open-Ended Research Problems</div>
          <div class="tile-body">{problems_svg}</div>
        </div>

        <div style="height:26px;display:flex;align-items:center;justify-content:center;">
          <svg width="44" height="26" viewBox="0 0 44 26">
            <line x1="22" y1="1" x2="22" y2="16" stroke="#5483D6" stroke-width="3.4" stroke-linecap="round"/>
            <polygon points="13.5,13 30.5,13 22,24.5" fill="#5483D6"/>
          </svg>
        </div>

        <div class="tile" style="background:#E3F3EF;height:232px;">
          <div class="tile-bar" style="background:#4CA89A;">Up to 128-Agent Swarm</div>
          <div class="tile-body">{swarm_svg}</div>
        </div>
      </div>

      <!-- Center Gap (36px) with rightward arrow from Swarm -> Emergent Structure Taxonomy -->
      <div style="width:36px;flex-shrink:0;position:relative;">
        <svg width="36" height="496" viewBox="0 0 36 496" style="display:block;">
          <line x1="3" y1="380" x2="23" y2="380" stroke="#4CA89A" stroke-width="3.4" stroke-linecap="round"/>
          <polygon points="20,371.5 33.5,380 20,388.5" fill="#4CA89A"/>
        </svg>
      </div>

      <!-- Right Column (638px): Literature-Grounded 2x2 Structural Taxonomy -->
      <div class="tile" style="width:638px;flex-shrink:0;background:#F3EFF9;height:496px;">
        <div class="tile-bar" style="background:#8670C2;">Emergent Structure Taxonomy</div>
        <div class="tile-body">{emergent_svg}</div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)

# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 2: Borderless Editorial Real Sample Data Point (N = 128)
# Canvas: 1350 x 510 px  (ICML 6.75 x 2.55 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig2_html(bundle: dict) -> tuple[int, int, str]:
    W, H = 1350, 510
    SERIF = '"Liberation Serif", Georgia, "DejaVu Serif", serif'

    circles = bundle["fig2_n32_circles"]
    radii = [c[2] for c in circles]
    rmin, rmax = min(radii), max(radii)
    sq_x, sq_y, sq_s = 139, 64, 224

    contact_lines = []
    for i in range(len(circles)):
        x1, y1, r1 = circles[i]
        for j in range(i + 1, len(circles)):
            x2, y2, r2 = circles[j]
            if abs(math.hypot(x1 - x2, y1 - y2) - (r1 + r2)) < 3e-3:
                px1, py1 = sq_x + x1 * sq_s, sq_y + (1 - y1) * sq_s
                px2, py2 = sq_x + x2 * sq_s, sq_y + (1 - y2) * sq_s
                contact_lines.append(f'<line x1="{px1:.1f}" y1="{py1:.1f}" x2="{px2:.1f}" y2="{py2:.1f}" stroke="#7B93AE" stroke-width="0.9" opacity="0.45"/>')

    def _disk_color(r: float) -> str:
        t = (r - rmin) / max(1e-9, rmax - rmin)
        if t < 0.5:
            u = t * 2
            c0, c1 = (116, 190, 179), (98, 152, 206)
        else:
            u = (t - 0.5) * 2
            c0, c1 = (98, 152, 206), (62, 108, 178)
        rgb = tuple(int(c0[k] + (c1[k] - c0[k]) * u) for k in range(3))
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    disk_els = []
    for x, y, r in circles:
        cx = sq_x + x * sq_s
        cy = sq_y + (1 - y) * sq_s
        rr = r * sq_s
        disk_els.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{rr:.2f}" fill="{_disk_color(r)}" fill-opacity="0.92" stroke="#243040" stroke-width="1.05"/>')

    # Panel (a): Borderless spontaneous division into 4 #channels on #EAF1F9
    panel_a_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 400 446">
      <defs>
        <marker id="fa2" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#5483D6"/>
        </marker>
      </defs>

      <!-- Top unassigned crowd directly on soft pastel blue -->
      <text x="200" y="28" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="12.5" font-weight="700" fill="#2A4D8F">t = 0 min · 128 identical unassigned agents</text>
      {bot_svg("a-curious", 66, 70, 56)}
      {bot_svg("b-curious", 120, 70, 56)}
      {bot_svg("c-curious", 174, 70, 56)}
      {bot_svg("d-curious", 228, 70, 56)}
      {bot_svg("a-curious", 282, 70, 56)}
      {bot_svg("b-curious", 336, 70, 52, 0.70)}

      <!-- Clean branching split arrows -->
      <path d="M124 102 Q104 124 104 146" fill="none" stroke="#5483D6" stroke-width="2.1" marker-end="url(#fa2)"/>
      <path d="M276 102 Q296 124 296 146" fill="none" stroke="#5483D6" stroke-width="2.1" marker-end="url(#fa2)"/>
      <text x="200" y="130" text-anchor="middle" font-family={SERIF!r} font-size="11.6" font-weight="700" fill="#2A4D8F">0.3–8.3 min · Self-Split</text>

      <!-- Subtle hairline 2x2 grid separating the 4 emergent #channels (zero white boxes!) -->
      <line x1="200" y1="158" x2="200" y2="430" stroke="#C7D8EE" stroke-width="1.2" stroke-dasharray="4 4"/>
      <line x1="18" y1="296" x2="382" y2="296" stroke="#C7D8EE" stroke-width="1.2" stroke-dasharray="4 4"/>

      <!-- Channel 1: #circle-packing -->
      <rect x="20" y="162" width="108" height="22" rx="11" fill="#5483D6"/>
      <text x="74" y="177" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">#circle-packing</text>
      <text x="184" y="177" text-anchor="end" font-family={SERIF!r} font-size="11.2" font-weight="700" fill="#2A4D8F">60 msgs</text>
      {bot_svg("a-speaking", 56, 224, 58)}
      {bot_svg("b-focused", 108, 226, 56)}
      {bot_svg("a-attentive", 156, 224, 52)}
      <text x="102" y="274" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#3B4E66">“Sharing n=26, 32 seeds”</text>

      <!-- Channel 2: #verification -->
      <rect x="216" y="162" width="96" height="22" rx="11" fill="#4CA89A"/>
      <text x="264" y="177" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">#verification</text>
      <text x="382" y="177" text-anchor="end" font-family={SERIF!r} font-size="11.2" font-weight="700" fill="#23685F">36 msgs</text>
      {bot_svg("b-squinting", 254, 224, 58)}
      {bot_svg("c-focused", 316, 224, 58)}
      <circle cx="364" cy="222" r="13.5" fill="#DDF0EC" stroke="#368A7B" stroke-width="1.6"/>
      <path d="M358 222 L362 226 L371 217" fill="none" stroke="#23685F" stroke-width="2.3" stroke-linecap="round"/>
      <text x="298" y="274" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#23685F">“Exact rational check ✓”</text>

      <!-- Channel 3: #packing -->
      <rect x="20" y="310" width="76" height="22" rx="11" fill="#C98A3A"/>
      <text x="58" y="325" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">#packing</text>
      <text x="184" y="325" text-anchor="end" font-family={SERIF!r} font-size="11.2" font-weight="700" fill="#8C581A">15 msgs</text>
      {bot_svg("c-speaking", 68, 372, 58)}
      {bot_svg("d-attentive", 136, 372, 58)}
      <text x="102" y="422" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#7A4D18">“Sharing fast C++ code”</text>

      <!-- Channel 4: #heilbronn -->
      <rect x="216" y="310" width="84" height="22" rx="11" fill="#8670C2"/>
      <text x="258" y="325" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">#heilbronn</text>
      <text x="382" y="325" text-anchor="end" font-family={SERIF!r} font-size="11.2" font-weight="700" fill="#524088">8.3 min</text>
      {bot_svg("d-curious", 264, 372, 58)}
      {bot_svg("a-focused", 332, 372, 58)}
      <text x="298" y="422" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#524088">“Taking triangle lane!”</text>
    </svg>
    """

    # Panel (b): Borderless R61 -> R97 -> R75 verified relay on #E3F3EF
    panel_b_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 502 446">
      <defs>
        <marker id="fb2-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#23685F"/>
        </marker>
        <marker id="fb2-b" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#4D79C2"/>
        </marker>
      </defs>

      <!-- Top verified result directly on soft seafoam canvas -->
      <text x="251" y="32" text-anchor="middle" font-family={SERIF!r} font-size="15.2" font-weight="700" fill="#184C44">Verified n = 32 :  Σrᵢ = 2.939573 ✓</text>
      <text x="251" y="50" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11" fill="#3B6C64">Exceeds AlphaEvolve (2.93794) · Also verified n = 26 : 2.635983</text>

      <!-- Real n=32 unit square -->
      <rect x="{sq_x}" y="{sq_y}" width="{sq_s}" height="{sq_s}" fill="#F7FAFE" stroke="#243040" stroke-width="1.9"/>
      {''.join(contact_lines)}
      {''.join(disk_els)}

      <!-- Left Robot: R61 (Seed) floating directly on seafoam -->
      {bot_svg("b-focused", 66, 138, 72)}
      <text x="66" y="186" text-anchor="middle" font-family={SERIF!r} font-size="14" font-weight="700" fill="#2A4D8F">R61</text>
      <text x="66" y="204" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#334155">“Found a seed!”</text>
      <text x="66" y="223" text-anchor="middle" font-size="11" font-weight="700" fill="#465568">2.939493</text>

      <!-- Right Robot: R75 (Auditor) floating directly on seafoam -->
      {bot_svg("c-relieved", 436, 138, 72)}
      <text x="436" y="186" text-anchor="middle" font-family={SERIF!r} font-size="14" font-weight="700" fill="#8C581A">R75</text>
      <text x="436" y="204" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#334155">“All checks pass”</text>
      <text x="436" y="223" text-anchor="middle" font-size="11.2" font-weight="700" fill="#23685F">Verified ✓</text>

      <!-- Subtle hairline separating bottom R97 polish stage -->
      <line x1="94" y1="322" x2="408" y2="322" stroke="#BBE0D9" stroke-width="1.1" stroke-dasharray="4 4"/>

      <!-- Bottom Robot: R97 (Polish & Proof) floating directly on seafoam -->
      {bot_svg("a-speaking", 142, 378, 76)}
      <text x="194" y="358" font-family={SERIF!r} font-size="14.2" font-weight="700" fill="#184C44">R97 · <tspan font-style="italic" font-size="13">“Polished R61’s centers!”</tspan></text>
      <text x="194" y="381" font-size="12" font-weight="700" fill="#23685F">+7.9×10⁻⁵ → 2.939573 ✓</text>
      <text x="194" y="403" font-family={SERIF!r} font-size="11.5" fill="#465568">Joint SLSQP + exact rational proof</text>

      <!-- Graceful curved relay arrows -->
      <path d="M64 238 Q64 358 96 376" fill="none" stroke="#4D79C2" stroke-width="2.5" marker-end="url(#fb2-b)"/>
      <path d="M406 376 Q438 358 438 240" fill="none" stroke="#23685F" stroke-width="2.5" marker-end="url(#fb2-g)"/>
      <line x1="251" y1="320" x2="251" y2="296" stroke="#23685F" stroke-width="2.2" marker-end="url(#fb2-g)"/>
    </svg>
    """

    # Panel (c): Borderless unprompted role differentiation on #F3EFF9
    panel_c_svg = f"""
    <svg width="100%" height="446" viewBox="0 0 386 446">
      <defs>
        <marker id="fc2-p" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#7F6BB8"/>
        </marker>
      </defs>

      <!-- Top solver pool directly on lavender -->
      {bot_svg("a-focused", 54, 48, 52)}
      {bot_svg("b-focused", 94, 48, 52)}
      {bot_svg("c-focused", 134, 48, 52)}
      {bot_svg("d-focused", 174, 48, 52)}
      <text x="288" y="44" text-anchor="middle" font-family={SERIF!r} font-size="14" font-weight="700" fill="#243040">~100 Solvers</text>
      <text x="288" y="63" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11.2" fill="#5A6B82">Crowded search pool</text>

      <!-- Peel-off arrow -->
      <line x1="193" y1="84" x2="193" y2="118" stroke="#7F6BB8" stroke-width="2.2" marker-end="url(#fc2-p)"/>
      <text x="206" y="106" font-family={SERIF!r} font-style="italic" font-size="11.2" font-weight="700" fill="#524088">Peel off unprompted</text>

      <line x1="20" y1="126" x2="366" y2="126" stroke="#D3C8EC" stroke-width="1.1" stroke-dasharray="4 4"/>

      <!-- Niche 1: R05 Theory (directly on lavender) -->
      <rect x="20" y="138" width="144" height="22" rx="11" fill="#8670C2"/>
      <text x="92" y="153" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">R05 · Theory Niche</text>
      {bot_svg("a-squinting", 66, 214, 80)}

      <!-- Clean KKT rigidity stress icon + serif quote -->
      <circle cx="152" cy="214" r="19" fill="#E6DFF5" stroke="#6E5CA8" stroke-width="1.6"/>
      <line x1="152" y1="214" x2="174" y2="202" stroke="#6E5CA8" stroke-width="1.9" marker-end="url(#fc2-p)"/>
      <line x1="152" y1="214" x2="130" y2="202" stroke="#6E5CA8" stroke-width="1.9" marker-end="url(#fc2-p)"/>
      <line x1="152" y1="214" x2="152" y2="238" stroke="#6E5CA8" stroke-width="1.9" marker-end="url(#fc2-p)"/>
      <text x="192" y="196" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#3B2B6E">“100 run solvers —</text>
      <text x="192" y="214" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#3B2B6E">I’ll prove rigidity!”</text>
      <text x="192" y="236" font-size="10.8" font-weight="600" fill="#465568">KKT optimality &amp;</text>
      <text x="192" y="252" font-size="10.8" font-weight="600" fill="#465568">global upper bounds</text>

      <line x1="20" y1="278" x2="366" y2="278" stroke="#D3C8EC" stroke-width="1.1" stroke-dasharray="4 4"/>

      <!-- Niche 2: R51 & R07 Heilbronn (directly on lavender) -->
      <rect x="20" y="292" width="166" height="22" rx="11" fill="#5483D6"/>
      <text x="103" y="307" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">R51 &amp; R07 · Sub-Problem</text>
      {bot_svg("c-curious", 52, 368, 68)}
      {bot_svg("b-focused", 96, 384, 62)}

      <rect x="138" y="346" width="54" height="54" rx="3" fill="#F7FAFE" stroke="#2A4D8F" stroke-width="1.4"/>
      <polygon points="145,393 186,389 163,353" fill="#BFD5F4" fill-opacity="0.78" stroke="#4D79C2" stroke-width="1.4"/>
      <circle cx="145" cy="393" r="3.0" fill="#243040"/>
      <circle cx="186" cy="389" r="3.0" fill="#243040"/>
      <circle cx="163" cy="353" r="3.0" fill="#243040"/>
      <circle cx="184" cy="355" r="3.0" fill="#243040"/>
      <circle cx="145" cy="359" r="3.0" fill="#243040"/>
      <text x="206" y="356" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#2A4D8F">“Avoid 128×</text>
      <text x="206" y="374" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#2A4D8F">redundancy!”</text>
      <text x="206" y="396" font-size="10.8" font-weight="600" fill="#465568">Heilbronn triangles</text>
      <text x="206" y="412" font-size="10.8" font-weight="600" fill="#465568">n = 11..14 verified</text>
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:12px;padding:12px 14px;height:100%;">
      <!-- Exact width: 400 + 506 + 392 + 24 gaps + 28 pad = 1350px -->
      <div class="tile" style="width:400px;flex-shrink:0;background:#EAF1F9;">
        <div class="tile-bar" style="background:#5483D6;">(a) Spontaneous Division into #Channels</div>
        <div class="tile-body">{panel_a_svg}</div>
      </div>

      <div class="tile" style="width:506px;flex-shrink:0;background:#E3F3EF;">
        <div class="tile-bar" style="background:#4CA89A;">(b) Multi-Agent Relay Refinement</div>
        <div class="tile-body">{panel_b_svg}</div>
      </div>

      <div class="tile" style="width:392px;flex-shrink:0;background:#F3EFF9;">
        <div class="tile-bar" style="background:#8670C2;">(c) Unprompted Role Differentiation</div>
        <div class="tile-body">{panel_c_svg}</div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 3: Borderless Editorial Field Guide of 4 Emergent Topologies at N = 128
# Synced verbatim with Figure 1's literature-grounded taxonomy
# Canvas: 1350 x 750 px  (ICML 6.75 x 3.75 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig3_html() -> tuple[int, int, str]:
    W, H = 1350, 750
    SERIF = '"Liberation Serif", Georgia, "DejaVu Serif", serif'

    # Mode (a): Federation (Horling & Lesser, 2004) — DeepSeek-V4.1-Flash, N = 128
    mode_a_svg = f"""
    <svg width="100%" height="314" viewBox="0 0 652 314">
      <!-- Speech line directly on pastel blue -->
      <text x="234" y="24" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#2A4D8F">“Split cleanly into 5 specialized #channels”</text>

      <!-- Subtle dashed cross-channel relay bridges -->
      <line x1="168" y1="98" x2="294" y2="98" stroke="#5483D6" stroke-width="2.2" stroke-dasharray="5 4"/>
      <line x1="168" y1="226" x2="294" y2="226" stroke="#5483D6" stroke-width="2.2" stroke-dasharray="5 4"/>
      <line x1="112" y1="146" x2="112" y2="178" stroke="#5483D6" stroke-width="2.2" stroke-dasharray="5 4"/>
      <line x1="354" y1="146" x2="354" y2="178" stroke="#5483D6" stroke-width="2.2" stroke-dasharray="5 4"/>

      <!-- 4 translucent sub-team clusters (no stark white cards!) -->
      <rect x="20" y="38" width="188" height="110" rx="14" fill="#DCE8F8" stroke="#ADC5E8" stroke-width="1.1"/>
      <rect x="30" y="46" width="76" height="20" rx="10" fill="#5483D6"/>
      <text x="68" y="60" text-anchor="middle" font-size="10.4" font-weight="700" fill="#FFFFFF">#theory</text>
      {bot_svg("a-curious", 66, 108, 60)}
      {bot_svg("a-focused", 122, 108, 58)}
      {bot_svg("a-relieved", 174, 106, 52)}

      <rect x="256" y="38" width="188" height="110" rx="14" fill="#DCE8F8" stroke="#ADC5E8" stroke-width="1.1"/>
      <rect x="266" y="46" width="86" height="20" rx="10" fill="#5483D6"/>
      <text x="309" y="60" text-anchor="middle" font-size="10.4" font-weight="700" fill="#FFFFFF">#numerics</text>
      {bot_svg("a-speaking", 304, 108, 60)}
      {bot_svg("b-focused", 360, 108, 58)}
      {bot_svg("a-curious", 410, 106, 52)}

      <rect x="20" y="176" width="188" height="110" rx="14" fill="#DDF0EC" stroke="#9FD2C8" stroke-width="1.1"/>
      <rect x="30" y="184" width="84" height="20" rx="10" fill="#4CA89A"/>
      <text x="72" y="198" text-anchor="middle" font-size="10.4" font-weight="700" fill="#FFFFFF">#auditing</text>
      {bot_svg("b-squinting", 68, 246, 60)}
      {bot_svg("a-attentive", 128, 246, 58)}
      <circle cx="180" cy="242" r="14" fill="#EAF7F4" stroke="#368A7B" stroke-width="1.6"/>
      <path d="M174 242 L178 246 L187 237" fill="none" stroke="#23685F" stroke-width="2.4" stroke-linecap="round"/>

      <rect x="256" y="176" width="188" height="110" rx="14" fill="#E8E1F6" stroke="#C2B4E3" stroke-width="1.1"/>
      <rect x="266" y="184" width="88" height="20" rx="10" fill="#8670C2"/>
      <text x="310" y="198" text-anchor="middle" font-size="10.4" font-weight="700" fill="#FFFFFF">#synthesis</text>
      {bot_svg("a-relieved", 312, 246, 60)}
      {bot_svg("b-curious", 382, 246, 58)}

      <!-- Clean vertical editorial rule + right metrics ledger -->
      <line x1="458" y1="20" x2="458" y2="294" stroke="#C7D8EE" stroke-width="1.3" stroke-dasharray="4 4"/>
      <text x="555" y="38" text-anchor="middle" font-family={SERIF!r} font-size="13.5" font-weight="700" fill="#2A4D8F">/project Output</text>
      <text x="555" y="72" text-anchor="middle" font-family={SERIF!r} font-size="22" font-weight="700" fill="#1E3A5F">693 files</text>
      <text x="555" y="92" text-anchor="middle" font-size="11.2" font-weight="700" fill="#257456">3.15× output vs N = 64 ↑</text>

      <line x1="474" y1="110" x2="636" y2="110" stroke="#CBDCEB" stroke-width="1"/>
      <text x="476" y="136" font-size="11.2" font-weight="600" fill="#465568">Code files</text>
      <text x="634" y="136" text-anchor="end" font-size="11.8" font-weight="800" fill="#2A4D8F">297</text>
      <text x="476" y="162" font-size="11.2" font-weight="600" fill="#465568">Peer audits</text>
      <text x="634" y="162" text-anchor="end" font-size="11.8" font-weight="800" fill="#23685F">133 ✓</text>
      <text x="476" y="188" font-size="11.2" font-weight="600" fill="#465568">Gov / Synth docs</text>
      <text x="634" y="188" text-anchor="end" font-size="11.8" font-weight="800" fill="#524088">13 / 10</text>
      <text x="476" y="214" font-size="11.2" font-weight="600" fill="#465568">Topic #channels</text>
      <text x="634" y="214" text-anchor="end" font-size="11.8" font-weight="800" fill="#2A4D8F">5</text>

      <line x1="474" y1="234" x2="636" y2="234" stroke="#CBDCEB" stroke-width="1"/>
      <text x="555" y="260" text-anchor="middle" font-family={SERIF!r} font-size="13.8" font-weight="700" fill="#23685F">Centralization = 0.12 ↓</text>
      <text x="555" y="280" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="9.8" fill="#5A6B82">(Horling &amp; Lesser, 2004)</text>
    </svg>
    """

    # Mode (b): Wheel / Hierarchy (Leavitt, 1951; Horling & Lesser, 2004) — Kimi-K3.1-Pro, N = 128
    hub_cx, hub_cy = 234, 166
    spokes, sats = [], []
    for idx, deg in enumerate([0, 45, 90, 135, 180, 225, 270, 315]):
        rad = math.radians(deg)
        sx = hub_cx + 132 * math.cos(rad)
        sy = hub_cy + 98 * math.sin(rad)
        spokes.append(f'<line x1="{hub_cx}" y1="{hub_cy}" x2="{sx:.1f}" y2="{sy:.1f}" stroke="#C98A3A" stroke-width="2.2" opacity="0.72"/>')
        sats.append(bot_svg("c-attentive" if idx % 2 == 0 else "c-curious", sx, sy, 52))

    mode_b_svg = f"""
    <svg width="100%" height="314" viewBox="0 0 652 314">
      <text x="234" y="24" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#8C581A">“Send your notes directly to me”</text>
      <ellipse cx="{hub_cx}" cy="{hub_cy}" rx="132" ry="98" fill="none" stroke="#E5C896" stroke-width="1.4" stroke-dasharray="6 4"/>
      {''.join(spokes)}
      {''.join(sats)}

      <circle cx="{hub_cx}" cy="{hub_cy}" r="48" fill="#FBEED3" stroke="#C98A3A" stroke-width="2.2"/>
      {bot_svg("c-speaking", hub_cx, hub_cy + 1, 80)}
      <rect x="{hub_cx - 48}" y="{hub_cy + 34}" width="96" height="20" rx="10" fill="#C98A3A"/>
      <text x="{hub_cx}" y="{hub_cy + 48}" text-anchor="middle" font-size="10.4" font-weight="700" fill="#FFFFFF">Central Hub</text>

      <!-- Vertical rule + right metrics ledger -->
      <line x1="458" y1="20" x2="458" y2="294" stroke="#E7D4B4" stroke-width="1.3" stroke-dasharray="4 4"/>
      <text x="555" y="38" text-anchor="middle" font-family={SERIF!r} font-size="13.5" font-weight="700" fill="#8C581A">/project Output</text>
      <text x="555" y="72" text-anchor="middle" font-family={SERIF!r} font-size="22" font-weight="700" fill="#6E4412">313 docs</text>
      <text x="555" y="92" text-anchor="middle" font-size="11.2" font-weight="700" fill="#A1621B">Rich notes, code bottleneck</text>

      <line x1="474" y1="110" x2="636" y2="110" stroke="#E7D4B4" stroke-width="1"/>
      <text x="476" y="136" font-size="11.2" font-weight="600" fill="#465568">Code files</text>
      <text x="634" y="136" text-anchor="end" font-size="11.8" font-weight="800" fill="#A13D45">1</text>
      <text x="476" y="162" font-size="11.2" font-weight="600" fill="#465568">Peer audits</text>
      <text x="634" y="162" text-anchor="end" font-size="11.8" font-weight="800" fill="#23685F">58</text>
      <text x="476" y="188" font-size="11.2" font-weight="600" fill="#465568">Total messages</text>
      <text x="634" y="188" text-anchor="end" font-size="11.8" font-weight="800" fill="#8C581A">926</text>
      <text x="476" y="214" font-size="11.2" font-weight="600" fill="#465568">Direct msgs</text>
      <text x="634" y="214" text-anchor="end" font-size="11.8" font-weight="800" fill="#8C581A">377 (41%)</text>

      <line x1="474" y1="234" x2="636" y2="234" stroke="#E7D4B4" stroke-width="1"/>
      <text x="555" y="260" text-anchor="middle" font-family={SERIF!r} font-size="13.8" font-weight="700" fill="#8C581A">Centralization = 0.50 ↑</text>
      <text x="555" y="280" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="9.6" fill="#6E6356">(Leavitt, 1951; Horling &amp; Lesser, 2004)</text>
    </svg>
    """

    # Mode (c): Fragmented Network (Wasserman & Faust, 1994; Borgatti, 2006) — GLM-5.3-Flash, N = 64 -> 128
    mode_c_svg = f"""
    <svg width="100%" height="314" viewBox="0 0 652 314">
      <!-- Left half: Cohesive N=64 regime -->
      <rect x="44" y="16" width="136" height="22" rx="11" fill="#4CA89A"/>
      <text x="112" y="31" text-anchor="middle" font-size="10.6" font-weight="700" fill="#FFFFFF">N = 64 Cohesive Core</text>
      <circle cx="112" cy="146" r="78" fill="#D5ECE7" stroke="#5CA89C" stroke-width="1.4" stroke-dasharray="5 4"/>
      <line x1="68" y1="118" x2="156" y2="118" stroke="#489F92" stroke-width="2.2"/>
      <line x1="68" y1="118" x2="112" y2="188" stroke="#489F92" stroke-width="2.2"/>
      <line x1="156" y1="118" x2="112" y2="188" stroke="#489F92" stroke-width="2.2"/>
      {bot_svg("b-relieved", 68, 118, 62)}
      {bot_svg("b-speaking", 156, 118, 62)}
      {bot_svg("b-focused", 112, 188, 64)}
      <text x="112" y="256" text-anchor="middle" font-family={SERIF!r} font-size="13.2" font-weight="700" fill="#184C44">73% Targeted LCC</text>
      <text x="112" y="276" text-anchor="middle" font-size="11" font-weight="600" fill="#3B6C64">5.3× output vs N = 16</text>

      <!-- Capacity transition divider -->
      <line x1="234" y1="18" x2="234" y2="292" stroke="#C98A3A" stroke-width="2.2" stroke-dasharray="6 4"/>
      <rect x="206" y="138" width="56" height="24" rx="10" fill="#FBEED3" stroke="#C98A3A" stroke-width="1.2"/>
      <text x="234" y="154" text-anchor="middle" font-size="10.2" font-weight="800" fill="#8C581A">N &gt; 64</text>

      <!-- Right half: Fragmented N=128 components -->
      <rect x="282" y="16" width="142" height="22" rx="11" fill="#64748B"/>
      <text x="353" y="31" text-anchor="middle" font-size="10.6" font-weight="700" fill="#FFFFFF">N = 128 Fragmented</text>
      <circle cx="304" cy="112" r="34" fill="#EAF4F2" stroke="#A7C4BE" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 304, 112, 54, 0.72)}
      <circle cx="400" cy="120" r="34" fill="#EAF4F2" stroke="#A7C4BE" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-confused", 400, 120, 54, 0.72)}
      <circle cx="304" cy="196" r="34" fill="#EAF4F2" stroke="#A7C4BE" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 304, 196, 54, 0.65)}
      <circle cx="400" cy="200" r="34" fill="#EAF4F2" stroke="#A7C4BE" stroke-width="1.1" stroke-dasharray="3 3"/>
      {bot_svg("b-confused", 400, 200, 54, 0.65)}
      <text x="352" y="256" text-anchor="middle" font-family={SERIF!r} font-size="13.2" font-weight="700" fill="#465568">9% Targeted LCC ↓</text>
      <text x="352" y="276" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11" fill="#5A6B82">0 #channels formed</text>

      <!-- Vertical rule + right metrics ledger -->
      <line x1="458" y1="20" x2="458" y2="294" stroke="#BBE0D9" stroke-width="1.3" stroke-dasharray="4 4"/>
      <text x="555" y="38" text-anchor="middle" font-family={SERIF!r} font-size="13.5" font-weight="700" fill="#184C44">Output Plateau</text>
      <text x="555" y="72" text-anchor="middle" font-family={SERIF!r} font-size="22" font-weight="700" fill="#243040">229 = 229</text>
      <text x="555" y="92" text-anchor="middle" font-size="11.2" font-weight="700" fill="#8C581A">1.00× flat (N = 64 → 128)</text>

      <line x1="474" y1="110" x2="636" y2="110" stroke="#BBE0D9" stroke-width="1"/>
      <text x="476" y="136" font-size="11.2" font-weight="600" fill="#465568">Files / agent</text>
      <text x="634" y="136" text-anchor="end" font-size="11.8" font-weight="800" fill="#8C581A">3.58 → 1.79</text>
      <text x="476" y="162" font-size="11.2" font-weight="600" fill="#465568">Targeted LCC</text>
      <text x="634" y="162" text-anchor="end" font-size="11.8" font-weight="800" fill="#A13D45">73% → 9%</text>
      <text x="476" y="188" font-size="11.2" font-weight="600" fill="#465568">Code files</text>
      <text x="634" y="188" text-anchor="end" font-size="11.8" font-weight="800" fill="#23685F">46</text>
      <text x="476" y="214" font-size="11.2" font-weight="600" fill="#465568">Topic #channels</text>
      <text x="634" y="214" text-anchor="end" font-size="11.8" font-weight="800" fill="#465568">0</text>

      <line x1="474" y1="234" x2="636" y2="234" stroke="#BBE0D9" stroke-width="1"/>
      <text x="555" y="260" text-anchor="middle" font-family={SERIF!r} font-size="13.5" font-weight="700" fill="#465568">Per-Agent Output Halved</text>
      <text x="555" y="280" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="9.4" fill="#5A6B82">(Wasserman &amp; Faust, 1994; Borgatti, 2006)</text>
    </svg>
    """

    # Mode (d): All-Channel Network (Bavelas, 1950; Leavitt, 1951) — Nemotron-3-Ultra, N = 128
    chaos_pts = [(74, 96), (176, 80), (288, 90), (394, 104), (92, 220), (206, 232), (326, 224), (404, 200), (234, 158)]
    tangle = []
    for i in range(len(chaos_pts)):
        for j in range(i + 1, len(chaos_pts)):
            if (i + j) % 2 == 0 or abs(i - j) <= 2:
                x1, y1 = chaos_pts[i]
                x2, y2 = chaos_pts[j]
                col = "#CF656D" if (i * j) % 3 == 0 else "#9AA7B8"
                tangle.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{col}" stroke-width="1.45" opacity="0.48"/>')

    mode_d_svg = f"""
    <svg width="100%" height="314" viewBox="0 0 652 314">
      <text x="234" y="24" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="12.2" font-weight="700" fill="#A13D45">“1,286 reciprocal sync pairs — barely a file written”</text>
      {''.join(tangle)}

      {bot_svg("d-worried", 74, 96, 58)}
      {bot_svg("d-confused", 176, 80, 56)}
      {bot_svg("d-worried", 288, 90, 58)}
      {bot_svg("d-confused", 394, 104, 54)}
      {bot_svg("d-confused", 92, 220, 56)}
      {bot_svg("d-worried", 206, 232, 58)}
      {bot_svg("d-confused", 326, 224, 56)}
      {bot_svg("d-worried", 234, 158, 64)}

      <text x="64" y="160" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11" font-weight="700" fill="#A13D45">“Status?”</text>
      <text x="394" y="164" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="11" font-weight="700" fill="#A13D45">“Sync #ch?”</text>
      <text x="234" y="284" text-anchor="middle" font-size="11.2" font-weight="700" fill="#A13D45">93.1% channel meta-talk · O(N²) overhead</text>

      <!-- Vertical rule + right metrics ledger -->
      <line x1="458" y1="20" x2="458" y2="294" stroke="#EBC4C7" stroke-width="1.3" stroke-dasharray="4 4"/>
      <text x="555" y="38" text-anchor="middle" font-family={SERIF!r} font-size="13.5" font-weight="700" fill="#A13D45">/project Output</text>
      <text x="555" y="72" text-anchor="middle" font-family={SERIF!r} font-size="22" font-weight="700" fill="#8C262F">29 files</text>
      <text x="555" y="92" text-anchor="middle" font-size="11.2" font-weight="700" fill="#B53D47">0.49× collapse vs N = 64 ↓</text>

      <line x1="474" y1="110" x2="636" y2="110" stroke="#EBC4C7" stroke-width="1"/>
      <text x="476" y="136" font-size="11.2" font-weight="600" fill="#465568">Files / agent</text>
      <text x="634" y="136" text-anchor="end" font-size="11.8" font-weight="800" fill="#A13D45">0.23</text>
      <text x="476" y="162" font-size="11.2" font-weight="600" fill="#465568">Sync pairs</text>
      <text x="634" y="162" text-anchor="end" font-size="11.8" font-weight="800" fill="#A13D45">1,286</text>
      <text x="476" y="188" font-size="11.2" font-weight="600" fill="#465568">Code / Audits</text>
      <text x="634" y="188" text-anchor="end" font-size="11.8" font-weight="800" fill="#465568">7 / 3</text>
      <text x="476" y="214" font-size="11.2" font-weight="600" fill="#465568">Verified quality</text>
      <text x="634" y="214" text-anchor="end" font-size="11.8" font-weight="800" fill="#B53D47">−12% ↓</text>

      <line x1="474" y1="234" x2="636" y2="234" stroke="#EBC4C7" stroke-width="1"/>
      <text x="555" y="260" text-anchor="middle" font-family={SERIF!r} font-size="13.8" font-weight="700" fill="#A13D45">Brooks’s Law Collapse</text>
      <text x="555" y="280" text-anchor="middle" font-family={SERIF!r} font-style="italic" font-size="9.4" fill="#6E5A5E">(Bavelas, 1950; Leavitt, 1951; Brooks, 1975)</text>
    </svg>
    """

    body = f"""
    <div style="display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:14px;padding:12px 14px;height:100%;">
      <div class="tile" style="background:#EAF1F9;">
        <div class="tile-bar-row" style="background:#5483D6;">
          <span>(a) Federation</span>
          <span class="tile-pill">DeepSeek-V4.1-Flash · N = 128</span>
        </div>
        <div class="tile-body">{mode_a_svg}</div>
      </div>

      <div class="tile" style="background:#FDF5E7;">
        <div class="tile-bar-row" style="background:#C98A3A;">
          <span>(b) Wheel / Hierarchy</span>
          <span class="tile-pill">Kimi-K3.1-Pro · N = 128</span>
        </div>
        <div class="tile-body">{mode_b_svg}</div>
      </div>

      <div class="tile" style="background:#E3F3EF;">
        <div class="tile-bar-row" style="background:#4CA89A;">
          <span>(c) Fragmented Network</span>
          <span class="tile-pill">GLM-5.3-Flash · N = 64 → 128</span>
        </div>
        <div class="tile-body">{mode_c_svg}</div>
      </div>

      <div class="tile" style="background:#FDEEEF;">
        <div class="tile-bar-row" style="background:#CF656D;">
          <span>(d) All-Channel Network</span>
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
