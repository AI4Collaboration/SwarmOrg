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


def bot_svg(variant: str, cx: float, cy: float, w: float, rot: float = 0.0, opacity: float = 1.0) -> str:
    h = w * (150.0 / 210.0)
    x = cx - w / 2.0
    y = cy - h / 2.0
    tr = f' transform="rotate({rot} {cx:.1f} {cy:.1f})"' if rot else ""
    op = f' opacity="{opacity:.2f}"' if opacity < 0.99 else ""
    return f'<image href="assets/finding-agents.svg#{variant}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"{tr}{op} />'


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

    # --- Gorgeous bespoke SVG art for 4 concrete open-ended research problems ---
    # 1) 3D Navier-Stokes: rich multi-streamline swirling 3D vortex field inside translucent T^3 cube
    ns_art = """
      <defs>
        <radialGradient id="ns-glow" cx="50%" cy="50%" r="55%">
          <stop offset="0%" stop-color="#38BDF8" stop-opacity="0.32"/>
          <stop offset="65%" stop-color="#3B71CA" stop-opacity="0.08"/>
          <stop offset="100%" stop-color="#3B71CA" stop-opacity="0"/>
        </radialGradient>
        <linearGradient id="ns-s1" x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stop-color="#1D4ED8"/>
          <stop offset="50%" stop-color="#0284C7"/>
          <stop offset="100%" stop-color="#2DD4BF"/>
        </linearGradient>
        <linearGradient id="ns-s2" x1="100%" y1="0%" x2="0%" y2="100%">
          <stop offset="0%" stop-color="#6366F1"/>
          <stop offset="100%" stop-color="#38BDF8"/>
        </linearGradient>
      </defs>
      <!-- Soft isometric periodic torus/cube cage -->
      <polygon points="86,18 128,36 128,84 86,102 44,84 44,36" fill="#F4F9FF" stroke="#BFDBFE" stroke-width="1.2"/>
      <line x1="86" y1="18" x2="86" y2="60" stroke="#DBEAFE" stroke-width="1" stroke-dasharray="3 2"/>
      <line x1="44" y1="84" x2="86" y2="60" stroke="#DBEAFE" stroke-width="1" stroke-dasharray="3 2"/>
      <line x1="128" y1="84" x2="86" y2="60" stroke="#DBEAFE" stroke-width="1" stroke-dasharray="3 2"/>
      <circle cx="86" cy="60" r="34" fill="url(#ns-glow)"/>
      <!-- Outer swirling streamlines -->
      <path d="M52 54 C52 28, 118 26, 120 58 C122 88, 60 94, 54 68 C49 47, 98 38, 104 60 C108 75, 74 81, 71 65 C69 55, 88 51, 90 60" fill="none" stroke="url(#ns-s1)" stroke-width="3.0" stroke-linecap="round"/>
      <path d="M60 39 C78 24, 114 34, 112 63 C110 86, 68 91, 61 73" fill="none" stroke="url(#ns-s2)" stroke-width="1.6" stroke-linecap="round" opacity="0.72"/>
      <path d="M116 44 C104 28, 68 30, 62 52 C57 70, 86 84, 102 72" fill="none" stroke="#38BDF8" stroke-width="1.3" stroke-linecap="round" opacity="0.65"/>
      <!-- Tiny velocity arrowheads -->
      <polygon points="118,52 123,60 114,58" fill="#0284C7"/>
      <polygon points="56,69 51,61 60,63" fill="#2563EB"/>
      <circle cx="86" cy="60" r="3.4" fill="#1D4ED8"/>
      <!-- Front wireframe edges -->
      <polyline points="44,36 86,54 128,36" fill="none" stroke="#93C5FD" stroke-width="1.1" opacity="0.7"/>
      <line x1="86" y1="54" x2="86" y2="102" stroke="#93C5FD" stroke-width="1.1" opacity="0.6"/>
    """

    # 2) Circle Packing: genuine exact verified n=32 packing from plot_bundle.json!
    cp_circles = bundle["fig2_n32_circles"]
    cp_radii = [c[2] for c in cp_circles]
    cp_rmin, cp_rmax = min(cp_radii), max(cp_radii)
    cp_x0, cp_y0, cp_sz = 202.5, 20, 82
    cp_elems = [f'<rect x="{cp_x0}" y="{cp_y0}" width="{cp_sz}" height="{cp_sz}" rx="4" fill="#F4F9FC" stroke="#1E3A5F" stroke-width="1.5"/>']
    for cx, cy, r in cp_circles:
        t = (r - cp_rmin) / max(1e-9, cp_rmax - cp_rmin)
        if t < 0.35:
            fill, stk = "#5EEAD4", "#0F766E"
        elif t < 0.72:
            fill, stk = "#38BDF8", "#0369A1"
        else:
            fill, stk = "#2563EB", "#1E3A8A"
        px = cp_x0 + cx * cp_sz
        py = cp_y0 + (1.0 - cy) * cp_sz
        pr = max(1.2, r * cp_sz - 0.35)
        cp_elems.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{pr:.1f}" fill="{fill}" fill-opacity="0.88" stroke="{stk}" stroke-width="0.7"/>')
    cp_art = "\n      ".join(cp_elems)

    # 3) Ramsey R(5,5): symmetric 13-vertex Paley(13) two-coloring (classic K5-free / self-complementary graph!)
    r_cx, r_cy, r_rad, n_v = 400.5, 61.0, 39.0, 13
    qr13 = {(x * x) % 13 for x in range(1, 13)}
    v_pts = [
        (r_cx + r_rad * math.cos(-math.pi / 2 + 2 * math.pi * i / n_v),
         r_cy + r_rad * math.sin(-math.pi / 2 + 2 * math.pi * i / n_v))
        for i in range(n_v)
    ]
    ram_lines = [f'<circle cx="{r_cx:.1f}" cy="{r_cy:.1f}" r="{r_rad + 2:.1f}" fill="#FDF8FA" stroke="#F1D5DA" stroke-width="1"/>']
    for i in range(n_v):
        for j in range(i + 1, n_v):
            x1, y1 = v_pts[i]
            x2, y2 = v_pts[j]
            diff = (j - i) % n_v
            if diff in qr13:
                ram_lines.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#E11D48" stroke-width="1.05" opacity="0.58"/>')
            else:
                ram_lines.append(f'<line x1="{x1:.1f}" y1="{y1:.1f}" x2="{x2:.1f}" y2="{y2:.1f}" stroke="#2563EB" stroke-width="1.05" opacity="0.58"/>')
    for x, y in v_pts:
        ram_lines.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="3.0" fill="#0F172A" stroke="#FFFFFF" stroke-width="0.9"/>')
    ram_art = "\n      ".join(ram_lines)

    # 4) MatMul Tensor Rank: crisp 3D isometric 3x3x3 subdivided tensor cube with highlighted rank-1 slice!
    # Isometric projection helpers around center (550, 62)
    def iso(u: float, v: float, w: float) -> tuple[float, float]:
        s = 13.5
        px = 559.5 + (u - v) * s * 0.866
        py = 62.0 + (u + v) * s * 0.5 - w * s
        return px, py

    def iso_poly(pts3d: list[tuple[float, float, float]]) -> str:
        return " ".join(f"{iso(*p)[0]:.1f},{iso(*p)[1]:.1f}" for p in pts3d)

    t_elems = []
    # Draw subtle translucent outer tensor grid slices
    for a in range(3):
        for b in range(3):
            # Top face (w = 1.5)
            u0, u1 = -1.5 + a, -0.5 + a
            v0, v1 = -1.5 + b, -0.5 + b
            hi = (a == 0 and b == 0) or (a == 1 and b == 1) or (a == 2 and b == 2)
            fill = "#8B5CF6" if hi else "#DDD6FE"
            t_elems.append(f'<polygon points="{iso_poly([(u0,v0,1.5),(u1,v0,1.5),(u1,v1,1.5),(u0,v1,1.5)])}" fill="{fill}" fill-opacity="0.88" stroke="#FFFFFF" stroke-width="0.9"/>')
            # Left-front face (v = 1.5, vary u and w)
            w0, w1 = -1.5 + b, -0.5 + b
            hi_l = (a == 1 and b == 1) or (a == 0 and b == 2)
            fill_l = "#6366F1" if hi_l else "#C4B5FD"
            t_elems.append(f'<polygon points="{iso_poly([(u0,1.5,w0),(u1,1.5,w0),(u1,1.5,w1),(u0,1.5,w1)])}" fill="{fill_l}" fill-opacity="0.90" stroke="#FFFFFF" stroke-width="0.9"/>')
            # Right-front face (u = 1.5, vary v and w)
            v0r, v1r = -1.5 + a, -0.5 + a
            hi_r = (a == 2 and b == 2) or (a == 1 and b == 0)
            fill_r = "#4F46E5" if hi_r else "#A78BFA"
            t_elems.append(f'<polygon points="{iso_poly([(1.5,v0r,w0),(1.5,v1r,w0),(1.5,v1r,w1),(1.5,v0r,w1)])}" fill="{fill_r}" fill-opacity="0.90" stroke="#FFFFFF" stroke-width="0.9"/>')
    # Clean crisp outer silhouette stroke
    outer_hex = [(-1.5,-1.5,1.5), (1.5,-1.5,1.5), (1.5,-1.5,-1.5), (1.5,1.5,-1.5), (-1.5,1.5,-1.5), (-1.5,1.5,1.5)]
    t_elems.append(f'<polygon points="{iso_poly(outer_hex)}" fill="none" stroke="#4C1D95" stroke-width="1.35" stroke-linejoin="round"/>')
    tensor_art = "\n      ".join(t_elems)

    # Block 1 (Top-Left, 648 x 205 body): 4-column visual gallery with crisp names only!
    problems_svg = f"""
    <svg width="100%" height="205" viewBox="0 0 648 205">
      <!-- 4 spacious visual gallery frames (145px wide each, 12px gaps) -->
      <rect x="14" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {ns_art}
      <text x="86.5" y="144" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">3D Navier–Stokes</text>

      <rect x="171" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {cp_art}
      <text x="243.5" y="144" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">Circle Packing</text>

      <rect x="328" y="10" width="145" height="154" rx="12" fill="#FFFFFF"/>
      {ram_art}
      <text x="400.5" y="144" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">Ramsey R(5, 5)</text>

      <rect x="485" y="10" width="149" height="154" rx="12" fill="#FFFFFF"/>
      {tensor_art}
      <text x="559.5" y="144" text-anchor="middle" font-size="13.2" font-weight="800" fill="#1E293B">MatMul Rank</text>

      <!-- Clean footer naming remaining 6 open problems -->
      <text x="324" y="187" text-anchor="middle" font-size="11.2" font-weight="700" fill="#32558B">+ 6 more: 3D Euler · Collatz · Erdős–Straus · Cap Set · Autoconvolution · Splay Trees</text>
    </svg>
    """

    # Block 2 (Bottom-Left, 648 x 199 body): Exactly 16 crisp expressive SwarmHarm robots (2 rows x 8)!
    row1_specs = [
        ("a-curious", -5), ("b-focused", 4), ("c-speaking", -3), ("d-attentive", 5),
        ("a-focused", -4), ("b-curious", 3), ("c-relieved", -5), ("d-curious", 4),
    ]
    row2_specs = [
        ("b-attentive", 4), ("c-curious", -4), ("d-focused", 5), ("a-speaking", -3),
        ("b-relieved", 4), ("c-focused", -5), ("d-curious", 3), ("a-attentive", -4),
    ]
    bots16 = []
    # Soft organic peer-messaging links threading through the 16-agent swarm
    link_pairs = [
        (58, 66, 134, 120), (134, 71, 210, 66), (210, 66, 286, 120), (286, 71, 362, 66),
        (362, 66, 438, 120), (438, 71, 514, 66), (514, 66, 590, 120), (134, 120, 210, 125),
        (286, 120, 362, 125), (438, 120, 514, 125), (58, 125, 134, 71), (362, 125, 438, 71),
    ]
    links_svg = "\n      ".join(
        f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="#4CA89A" stroke-width="1.5" stroke-dasharray="4 3" opacity="0.55"/>'
        for x1, y1, x2, y2 in link_pairs
    )
    for idx, (var, rot) in enumerate(row1_specs):
        cx = 58 + idx * 76
        cy = 68 + (3 if idx % 2 else -2)
        bots16.append(bot_svg(var, cx, cy, 58, rot))
    for idx, (var, rot) in enumerate(row2_specs):
        cx = 58 + idx * 76
        cy = 122 + (-2 if idx % 2 else 3)
        bots16.append(bot_svg(var, cx, cy, 58, rot))
    bots16_svg = "\n      ".join(bots16)

    swarm_svg = f"""
    <svg width="100%" height="199" viewBox="0 0 648 199">
      <!-- Crisp single playful speech bubble -->
      <rect x="86" y="7" width="476" height="30" rx="14" fill="#FFFFFF"/>
      <polygon points="318,37 330,37 324,45" fill="#FFFFFF"/>
      <text x="324" y="26" text-anchor="middle" font-size="12" font-weight="700" fill="#134E4A">“No leader, no assigned roles — how do we organize at scale?”</text>

      <!-- 16 autonomous agents (2 x 8) with light peer messaging arcs -->
      {links_svg}
      {bots16_svg}

      <!-- Clean bottom setting bar -->
      <rect x="18" y="160" width="612" height="30" rx="15" fill="#FFFFFF"/>
      <text x="324" y="179" text-anchor="middle" font-size="11.8" font-weight="800" fill="#0F172A">N = 1 → 16 → 64 → 128  ·  <tspan fill="#1F6E65">40 turns · Open Chat &amp; Code</tspan>  ·  <tspan fill="#991B1B">⊘ No Roles / Leader</tspan></text>
    </svg>
    """

    # Block 3 (Right, 638 x 463 body): Four Conceptually Parallel Emergent Topologies
    emergent_svg = f"""
    <svg width="100%" height="463" viewBox="0 0 638 463">
      <!-- Topology 1: Modular Sub-Teams (Decentralized Federation) -->
      <rect x="14" y="12" width="610" height="102" rx="12" fill="#FFFFFF"/>
      <rect x="24" y="23" width="90" height="80" rx="9" fill="#EAF1FB"/>
      <rect x="132" y="23" width="90" height="80" rx="9" fill="#E5F5F2"/>
      <line x1="114" y1="63" x2="132" y2="63" stroke="#5483D6" stroke-width="2.4" stroke-dasharray="4 3"/>
      <text x="69" y="38" text-anchor="middle" font-size="9.6" font-weight="800" fill="#2B5AA8">#solvers</text>
      <text x="177" y="38" text-anchor="middle" font-size="9.6" font-weight="800" fill="#1F6E65">#verify</text>
      {bot_svg("a-focused", 52, 71, 42, -4)}
      {bot_svg("a-relieved", 88, 71, 42, 4)}
      {bot_svg("b-curious", 160, 71, 42, -3)}
      {bot_svg("b-relieved", 196, 71, 42, 4)}
      <text x="244" y="50" font-size="15.2" font-weight="800" fill="#1E40AF">Modular Sub-Teams</text>
      <text x="244" y="71" font-size="12" font-weight="600" fill="#475569">Loosely coupled #channel clusters &amp; relays</text>
      <text x="244" y="90" font-size="11.2" font-weight="700" fill="#15803D">→ Output scales up cleanly at N = 128 ↑</text>

      <!-- Topology 2: Centralized Star Hub (Hub-and-Spoke) -->
      <rect x="14" y="124" width="610" height="102" rx="12" fill="#FFFFFF"/>
      <circle cx="123" cy="175" r="39" fill="none" stroke="#F0D09A" stroke-width="1.5" stroke-dasharray="4 3"/>
      <line x1="123" y1="175" x2="68" y2="152" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="123" y1="175" x2="68" y2="198" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="123" y1="175" x2="178" y2="152" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="123" y1="175" x2="178" y2="198" stroke="#D6983A" stroke-width="1.9"/>
      <line x1="123" y1="175" x2="123" y2="138" stroke="#D6983A" stroke-width="1.9"/>
      {bot_svg("c-curious", 68, 152, 26, -5)}
      {bot_svg("c-curious", 68, 198, 26, 4)}
      {bot_svg("c-curious", 178, 152, 26, 5)}
      {bot_svg("c-curious", 178, 198, 26, -4)}
      {bot_svg("c-curious", 123, 138, 26, 0)}
      <circle cx="123" cy="175" r="24" fill="#FEF3C7" stroke="#D6983A" stroke-width="2"/>
      {bot_svg("c-speaking", 123, 175, 44, 0)}
      <text x="244" y="162" font-size="15.2" font-weight="800" fill="#92400E">Centralized Star Hub</text>
      <text x="244" y="183" font-size="12" font-weight="600" fill="#475569">One emergent hub routing radial DMs</text>
      <text x="244" y="202" font-size="11.2" font-weight="700" fill="#B45309">→ High alignment, bottlenecked code</text>

      <!-- Topology 3: Fragmented Silos (Disconnected Islands) -->
      <rect x="14" y="236" width="610" height="102" rx="12" fill="#FFFFFF"/>
      <circle cx="72" cy="287" r="36" fill="#E5F5F2" stroke="#4CA89A" stroke-width="1.4" stroke-dasharray="4 3"/>
      <line x1="56" y1="274" x2="88" y2="274" stroke="#4CA89A" stroke-width="1.8"/>
      <line x1="56" y1="274" x2="72" y2="302" stroke="#4CA89A" stroke-width="1.8"/>
      <line x1="88" y1="274" x2="72" y2="302" stroke="#4CA89A" stroke-width="1.8"/>
      {bot_svg("b-focused", 56, 274, 30, -4)}
      {bot_svg("b-focused", 88, 274, 30, 4)}
      {bot_svg("b-curious", 72, 302, 30, 0)}
      <!-- Disconnected lone nodes -->
      <circle cx="152" cy="264" r="18" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 152, 264, 28, -5, 0.65)}
      <circle cx="198" cy="272" r="18" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 198, 272, 28, 5, 0.65)}
      <circle cx="168" cy="308" r="18" fill="#F1F5F9" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="3 3"/>
      {bot_svg("b-squinting", 168, 308, 28, -3, 0.65)}
      <text x="244" y="274" font-size="15.2" font-weight="800" fill="#1F6E65">Fragmented Silos</text>
      <text x="244" y="295" font-size="12" font-weight="600" fill="#475569">Disconnected islands with no shared #channels</text>
      <text x="244" y="314" font-size="11.2" font-weight="700" fill="#475569">→ Coordination saturates, output plateaus</text>

      <!-- Topology 4: Unstructured Chatter Mesh (All-to-All Gridlock) -->
      <rect x="14" y="348" width="610" height="102" rx="12" fill="#FFFFFF"/>
      <line x1="48" y1="376" x2="196" y2="422" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="48" y1="422" x2="196" y2="376" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="48" y1="376" x2="122" y2="424" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="196" y1="376" x2="122" y2="424" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="48" y1="422" x2="122" y2="372" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="196" y1="422" x2="122" y2="372" stroke="#DF747B" stroke-width="1.5" opacity="0.75"/>
      <line x1="48" y1="376" x2="196" y2="376" stroke="#DF747B" stroke-width="1.4" opacity="0.65"/>
      <line x1="48" y1="422" x2="196" y2="422" stroke="#DF747B" stroke-width="1.4" opacity="0.65"/>
      {bot_svg("d-worried", 54, 378, 36, -6)}
      {bot_svg("d-confused", 122, 372, 36, 4)}
      {bot_svg("d-worried", 190, 378, 36, 6)}
      {bot_svg("d-confused", 88, 420, 36, -5)}
      {bot_svg("d-worried", 156, 420, 36, 5)}
      <text x="244" y="386" font-size="15.2" font-weight="800" fill="#991B1B">Unstructured Chatter Mesh</text>
      <text x="244" y="407" font-size="12" font-weight="600" fill="#475569">Dense all-to-all meta-talk with no role split</text>
      <text x="244" y="426" font-size="11.2" font-weight="700" fill="#DC2626">→ Brooks’s Law gridlock, quality drops ↓</text>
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

      <!-- Center Gap (36px) with rightward arrow from Swarm -> Emergent Structure -->
      <div style="width:36px;flex-shrink:0;position:relative;">
        <svg width="36" height="496" viewBox="0 0 36 496" style="display:block;">
          <line x1="3" y1="380" x2="23" y2="380" stroke="#4CA89A" stroke-width="3.6" stroke-linecap="round"/>
          <polygon points="20,371 34,380 20,389" fill="#4CA89A"/>
        </svg>
      </div>

      <!-- Right Column (638px): Emergent Organizational Structure -->
      <div class="tile" style="width:638px;flex-shrink:0;background:#F3EFFB;height:496px;">
        <div class="tile-bar" style="background:#8B72C7;font-size:14px;">Emergent Structure</div>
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
      {bot_svg("a-curious", 68, 74, 58, -6)}
      {bot_svg("b-curious", 124, 76, 58, 4)}
      {bot_svg("c-curious", 180, 72, 58, -5)}
      {bot_svg("d-curious", 236, 76, 58, 6)}
      {bot_svg("a-curious", 292, 74, 58, -3)}
      {bot_svg("b-curious", 344, 76, 52, 4, 0.55)}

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
      {bot_svg("a-speaking", 60, 228, 62, -4)}
      {bot_svg("b-focused", 114, 234, 58, 3)}
      {bot_svg("a-attentive", 158, 226, 52, -2)}
      <text x="103" y="278" text-anchor="middle" font-size="10.4" font-weight="600" fill="#334155">“Sharing n=26, 32 seeds”</text>

      <rect x="206" y="160" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="216" y="169" width="96" height="22" rx="11" fill="#4CA89A"/>
      <text x="264" y="184" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#verification</text>
      <text x="378" y="184" text-anchor="end" font-size="10.5" font-weight="700" fill="#1F5F5B">36</text>
      {bot_svg("b-squinting", 256, 228, 62, 4)}
      {bot_svg("c-focused", 318, 232, 60, -3)}
      <circle cx="362" cy="222" r="14" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.6"/>
      <path d="M356 222 L360 226 L369 217" fill="none" stroke="#15803D" stroke-width="2.4" stroke-linecap="round"/>
      <text x="297" y="278" text-anchor="middle" font-size="10.4" font-weight="600" fill="#1F5F5B">“Exact rational check ✓”</text>

      <rect x="12" y="302" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="22" y="311" width="76" height="22" rx="11" fill="#D6983A"/>
      <text x="60" y="326" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#packing</text>
      <text x="184" y="326" text-anchor="end" font-size="10.5" font-weight="700" fill="#92400E">15</text>
      {bot_svg("c-speaking", 68, 372, 60, -3)}
      {bot_svg("d-attentive", 136, 374, 58, 4)}
      <text x="103" y="420" text-anchor="middle" font-size="10.4" font-weight="600" fill="#784B0D">“Sharing fast C++ code”</text>

      <rect x="206" y="302" width="182" height="130" rx="12" fill="#FFFFFF"/>
      <rect x="216" y="311" width="84" height="22" rx="11" fill="#8B72C7"/>
      <text x="258" y="326" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#heilbronn</text>
      <text x="378" y="326" text-anchor="end" font-size="10.5" font-weight="700" fill="#5B21B6">8.3m</text>
      {bot_svg("d-curious", 262, 372, 60, -5)}
      {bot_svg("a-focused", 330, 374, 58, 3)}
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
      {bot_svg("b-focused", 62, 142, 74, -4)}
      <text x="62" y="192" text-anchor="middle" font-size="13" font-weight="800" fill="#1E40AF">R61</text>
      <text x="62" y="211" text-anchor="middle" font-size="10.8" font-weight="700" fill="#334155">“Found a seed!”</text>
      <text x="62" y="232" text-anchor="middle" font-size="11" font-weight="700" fill="#475569">2.939493</text>

      <!-- Right Robot: R75 (Auditor) -->
      <rect x="386" y="96" width="108" height="156" rx="13" fill="#FFFFFF"/>
      {bot_svg("c-relieved", 440, 142, 74, 4)}
      <text x="440" y="192" text-anchor="middle" font-size="13" font-weight="800" fill="#92400E">R75</text>
      <text x="440" y="211" text-anchor="middle" font-size="10.8" font-weight="700" fill="#334155">“All checks pass”</text>
      <text x="440" y="232" text-anchor="middle" font-size="11" font-weight="800" fill="#15803D">Verified ✓</text>

      <!-- Bottom Robot: R97 (Polish & Proof) -->
      <rect x="86" y="330" width="330" height="102" rx="14" fill="#FFFFFF"/>
      {bot_svg("a-speaking", 142, 381, 80, -2)}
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
      {bot_svg("a-focused", 56, 52, 54, -4, 0.72)}
      {bot_svg("b-focused", 96, 54, 54, 4, 0.72)}
      {bot_svg("c-focused", 136, 52, 54, -3, 0.72)}
      {bot_svg("d-focused", 176, 54, 54, 5, 0.72)}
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
      {bot_svg("a-squinting", 70, 214, 86, -4)}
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
      {bot_svg("c-curious", 56, 370, 74, -5)}
      {bot_svg("b-focused", 100, 386, 64, 5)}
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
      {bot_svg("a-curious", 66, 106, 64, -5)}
      {bot_svg("a-focused", 124, 108, 60, 4)}
      {bot_svg("a-relieved", 174, 100, 54, -2)}

      <rect x="256" y="34" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="266" y="42" width="88" height="20" rx="10" fill="#5483D6"/>
      <text x="310" y="56" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#numerics</text>
      {bot_svg("a-speaking", 308, 106, 64, 3)}
      {bot_svg("b-focused", 366, 108, 60, -4)}
      {bot_svg("a-curious", 414, 100, 54, 3)}

      <rect x="16" y="174" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="26" y="182" width="86" height="20" rx="10" fill="#4CA89A"/>
      <text x="69" y="196" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#auditing</text>
      {bot_svg("b-squinting", 68, 246, 64, -3)}
      {bot_svg("a-attentive", 128, 248, 60, 5)}
      <circle cx="180" cy="240" r="15" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.7"/>
      <path d="M174 240 L178 244 L187 235" fill="none" stroke="#15803D" stroke-width="2.5" stroke-linecap="round"/>

      <rect x="256" y="174" width="190" height="114" rx="13" fill="#FFFFFF"/>
      <rect x="266" y="182" width="90" height="20" rx="10" fill="#8B72C7"/>
      <text x="311" y="196" text-anchor="middle" font-size="10.5" font-weight="700" fill="#FFFFFF">#synthesis</text>
      {bot_svg("a-relieved", 314, 246, 64, 2)}
      {bot_svg("b-curious", 384, 246, 60, -4)}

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
        sats.append(bot_svg("c-attentive" if idx % 2 == 0 else "c-curious", sx, sy, 54, -4 if idx % 2 == 0 else 4))

    mode_b_svg = f"""
    <svg width="100%" height="320" viewBox="0 0 652 320">
      <rect x="16" y="20" width="434" height="282" rx="14" fill="#FFFFFF"/>
      <ellipse cx="{hub_cx}" cy="{hub_cy}" rx="130" ry="102" fill="none" stroke="#F3D49B" stroke-width="1.5" stroke-dasharray="6 4"/>
      {''.join(spokes)}
      {''.join(sats)}

      <circle cx="{hub_cx}" cy="{hub_cy}" r="50" fill="#FEF3C7" stroke="#D97706" stroke-width="2.4"/>
      {bot_svg("c-speaking", hub_cx, hub_cy + 2, 84, 0)}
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
      {bot_svg("b-relieved", 72, 122, 66, -4)}
      {bot_svg("b-speaking", 160, 122, 66, 4)}
      {bot_svg("b-focused", 116, 196, 68, 0)}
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
      {bot_svg("b-squinting", 304, 118, 58, -6, 0.72)}
      {bot_svg("b-confused", 398, 126, 58, 8, 0.72)}
      {bot_svg("b-squinting", 304, 204, 58, 5, 0.65)}
      {bot_svg("b-confused", 398, 206, 58, -7, 0.65)}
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

      {bot_svg("d-worried", 80, 102, 62, -8)}
      {bot_svg("d-confused", 180, 88, 60, 9)}
      {bot_svg("d-worried", 288, 96, 62, -6)}
      {bot_svg("d-confused", 390, 110, 58, 7)}
      {bot_svg("d-confused", 96, 224, 60, 8)}
      {bot_svg("d-worried", 208, 236, 62, -9)}
      {bot_svg("d-confused", 328, 228, 60, 6)}
      {bot_svg("d-worried", 234, 162, 68, -4)}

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
