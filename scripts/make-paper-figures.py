#!/usr/bin/env python3
"""Generate pure-visual ICML two-column figures (exact 6.75 in vector PDF + 3x retina PNG) with SwarmHarm robot heads."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import subprocess
import time

# ── Shared CSS & Robot Helper ─────────────────────────────────────────────────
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
.card {
  position: relative;
  border-radius: 14px;
  border: 1.5px solid #cbd5e1;
}
.badge-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 50%;
  color: #ffffff;
  font-size: 13px;
  font-weight: 700;
  flex-shrink: 0;
}
.panel-hdr {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 15px;
  font-weight: 700;
  letter-spacing: -0.015em;
}
.sub-lbl {
  font-size: 11.5px;
  color: #475569;
  font-weight: 500;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  border-radius: 999px;
  font-size: 11.5px;
  font-weight: 700;
  white-space: nowrap;
}
.bubble {
  background: #ffffff;
  border: 1.3px solid #cbd5e1;
  border-radius: 10px;
  padding: 3px 8px;
  font-size: 11px;
  font-weight: 600;
  color: #1e293b;
  white-space: nowrap;
  box-shadow: 0 1px 3px rgba(15,23,42,0.06);
}
.bot {
  display: block;
  object-fit: contain;
  pointer-events: none;
  filter: drop-shadow(0 1px 1.5px rgba(15,23,42,0.14));
}
"""


def bot_img(variant: str, w: int, style: str = "") -> str:
    return f'<img class="bot" src="assets/finding-agents.svg#{variant}" style="width:{w}px;height:auto;{style}" />'


def bot_svg(variant: str, cx: float, cy: float, w: float, rot: float = 0.0, opacity: float = 1.0) -> str:
    h = w * (150.0 / 210.0)
    x = cx - w / 2.0
    y = cy - h / 2.0
    tr = f' transform="rotate({rot} {cx:.1f} {cy:.1f})"' if rot else ""
    op = f' opacity="{opacity:.2f}"' if opacity < 0.99 else ""
    return f'<image href="assets/finding-agents.svg#{variant}" x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}"{tr}{op} />'


def _html_doc(width_px: int, height_px: int, body_html: str) -> str:
    # Exact ICML full two-column width = 6.75 in -> scale DPI = width_px / 6.75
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
# FIGURE 1: SwarmOrg Main Framework (Visual-First, SwarmHarm Robot Heads)
# Canvas: 1350 x 510 px  (ICML 6.75 x 2.55 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig1_html() -> tuple[int, int, str]:
    W, H = 1350, 510

    # Mini math-glyph icons inside Panel 1
    problem_icons = """
    <svg width="262" height="196" viewBox="0 0 262 196">
      <!-- 4 visual open-problem tiles (2x2) -->
      <!-- Tile 1: PDE Swirl -->
      <rect x="4" y="4" width="122" height="86" rx="10" fill="#ffffff" stroke="#DEC9A2" stroke-width="1.3"/>
      <path d="M40 42 C40 24, 68 20, 74 36 C80 52, 54 62, 48 48 C43 38, 60 32, 64 42" fill="none" stroke="#285F97" stroke-width="2.6" stroke-linecap="round"/>
      <path d="M84 26 C96 34, 96 54, 82 60" fill="none" stroke="#60A5FA" stroke-width="2" stroke-linecap="round" stroke-dasharray="3 3"/>
      <text x="65" y="79" text-anchor="middle" font-size="11.5" font-weight="700" fill="#334155">PDE &amp; Analysis</text>

      <!-- Tile 2: Circle Packing -->
      <rect x="136" y="4" width="122" height="86" rx="10" fill="#ffffff" stroke="#DEC9A2" stroke-width="1.3"/>
      <rect x="176" y="13" width="44" height="44" rx="2" fill="#F2F7FB" stroke="#334155" stroke-width="1.4"/>
      <circle cx="187" cy="24" r="9.5" fill="#216B56" fill-opacity="0.78" stroke="#14533E" stroke-width="1"/>
      <circle cx="207" cy="25" r="10.5" fill="#285F97" fill-opacity="0.78" stroke="#163D73" stroke-width="1"/>
      <circle cx="188" cy="44" r="10.2" fill="#285F97" fill-opacity="0.65" stroke="#163D73" stroke-width="1"/>
      <circle cx="208" cy="45" r="9.2" fill="#38BDF8" fill-opacity="0.75" stroke="#1E5AA8" stroke-width="1"/>
      <text x="197" y="79" text-anchor="middle" font-size="11.5" font-weight="700" fill="#334155">Geometry ★</text>

      <!-- Tile 3: Ramsey / Cap Set Graph -->
      <rect x="4" y="102" width="122" height="86" rx="10" fill="#ffffff" stroke="#DEC9A2" stroke-width="1.3"/>
      <line x1="42" y1="128" x2="88" y2="128" stroke="#A0374C" stroke-width="2"/>
      <line x1="42" y1="128" x2="52" y2="156" stroke="#285F97" stroke-width="2"/>
      <line x1="88" y1="128" x2="78" y2="156" stroke="#285F97" stroke-width="2"/>
      <line x1="52" y1="156" x2="78" y2="156" stroke="#A0374C" stroke-width="2"/>
      <line x1="42" y1="128" x2="78" y2="156" stroke="#A0374C" stroke-width="1.5" stroke-dasharray="3 2"/>
      <line x1="88" y1="128" x2="52" y2="156" stroke="#285F97" stroke-width="1.5" stroke-dasharray="3 2"/>
      <line x1="65" y1="114" x2="42" y2="128" stroke="#285F97" stroke-width="1.8"/>
      <line x1="65" y1="114" x2="88" y2="128" stroke="#A0374C" stroke-width="1.8"/>
      <circle cx="65" cy="114" r="4.2" fill="#1E293B"/>
      <circle cx="42" cy="128" r="4.2" fill="#1E293B"/>
      <circle cx="88" cy="128" r="4.2" fill="#1E293B"/>
      <circle cx="52" cy="156" r="4.2" fill="#1E293B"/>
      <circle cx="78" cy="156" r="4.2" fill="#1E293B"/>
      <text x="65" y="177" text-anchor="middle" font-size="11.5" font-weight="700" fill="#334155">Combinatorics ★</text>

      <!-- Tile 4: Tensor / Number Theory -->
      <rect x="136" y="102" width="122" height="86" rx="10" fill="#ffffff" stroke="#DEC9A2" stroke-width="1.3"/>
      <polygon points="181,128 197,118 213,128 197,138" fill="#DBEAFE" stroke="#285F97" stroke-width="1.4"/>
      <polygon points="181,128 197,138 197,156 181,146" fill="#BFDBFE" stroke="#285F97" stroke-width="1.4"/>
      <polygon points="213,128 197,138 197,156 213,146" fill="#93C5FD" stroke="#285F97" stroke-width="1.4"/>
      <text x="197" y="177" text-anchor="middle" font-size="11.5" font-weight="700" fill="#334155">Algebra &amp; NT ★</text>
    </svg>
    """

    # Center scene SVG: Swarm of SwarmHarm robot heads + private /workspace + shared /project + MessageBus
    center_svg = f"""
    <svg width="612" height="418" viewBox="0 0 612 418">
      <defs>
        <marker id="arr-b" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#285F97"/>
        </marker>
        <marker id="arr-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#216B56"/>
        </marker>
        <marker id="arr-o" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#B47B2B"/>
        </marker>
      </defs>

      <!-- Top Zone: N Concurrent Isolated Agents -->
      <rect x="6" y="4" width="600" height="162" rx="14" fill="#FFFFFF" stroke="#BDD1E8" stroke-width="1.4"/>
      <text x="20" y="25" font-size="12.5" font-weight="700" fill="#1E3A5F">N Concurrent Agents</text>
      <rect x="372" y="10" width="222" height="22" rx="11" fill="#EFF6FF" stroke="#BFDBFE" stroke-width="1"/>
      <text x="483" y="25" text-anchor="middle" font-size="11" font-weight="700" fill="#1E5AA8">Isolated /workspace · /proc hidepid=2</text>

      <!-- 4 Foreground Robot Pods (each with private /workspace lock) -->
      <!-- Pod 1 -->
      <rect x="20" y="46" width="116" height="108" rx="11" fill="#F5F9FE" stroke="#8FB4DC" stroke-width="1.3"/>
      {bot_svg("a-curious", 78, 86, 76, -3)}
      <rect x="32" y="124" width="92" height="22" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1"/>
      <text x="78" y="139" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E3A5F">R01 · 🔒 ws</text>

      <!-- Pod 2 -->
      <rect x="150" y="46" width="116" height="108" rx="11" fill="#F2FBF7" stroke="#89C4AD" stroke-width="1.3"/>
      {bot_svg("b-focused", 208, 86, 76, 2)}
      <rect x="162" y="124" width="92" height="22" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1"/>
      <text x="208" y="139" text-anchor="middle" font-size="10.5" font-weight="700" fill="#14533E">R02 · 🔒 ws</text>

      <!-- Pod 3 -->
      <rect x="280" y="46" width="116" height="108" rx="11" fill="#FEFBF3" stroke="#D9B675" stroke-width="1.3"/>
      {bot_svg("c-speaking", 338, 86, 76, -2)}
      <rect x="292" y="124" width="92" height="22" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1"/>
      <text x="338" y="139" text-anchor="middle" font-size="10.5" font-weight="700" fill="#784B0D">R03 · 🔒 ws</text>

      <!-- Ellipsis indicator -->
      <circle cx="420" cy="96" r="4" fill="#64748B"/>
      <circle cx="436" cy="96" r="4" fill="#64748B"/>
      <circle cx="452" cy="96" r="4" fill="#64748B"/>
      <text x="436" y="121" text-anchor="middle" font-size="11" font-weight="700" fill="#475569">up to 128</text>

      <!-- Pod N -->
      <rect x="476" y="46" width="116" height="108" rx="11" fill="#F8F9FB" stroke="#94A3B8" stroke-width="1.3"/>
      {bot_svg("d-attentive", 534, 86, 76, 3)}
      <rect x="488" y="124" width="92" height="22" rx="6" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1"/>
      <text x="534" y="139" text-anchor="middle" font-size="10.5" font-weight="700" fill="#334155">RN · 🔒 ws</text>

      <!-- Bidirectional Tool Bridges -->
      <line x1="154" y1="168" x2="154" y2="218" stroke="#216B56" stroke-width="2.4" marker-start="url(#arr-g)" marker-end="url(#arr-g)"/>
      <rect x="164" y="181" width="54" height="22" rx="11" fill="#ECFDF5" stroke="#6EE7B7" stroke-width="1"/>
      <text x="191" y="196" text-anchor="middle" font-size="11" font-weight="700" fill="#14533E">bash</text>

      <line x1="456" y1="168" x2="456" y2="218" stroke="#B47B2B" stroke-width="2.4" marker-start="url(#arr-o)" marker-end="url(#arr-o)"/>
      <rect x="366" y="181" width="80" height="22" rx="11" fill="#FFFBEB" stroke="#FCD34D" stroke-width="1"/>
      <text x="406" y="196" text-anchor="middle" font-size="11" font-weight="700" fill="#8C5A12">msg tools</text>

      <!-- Bottom-Left Hub: Shared /project Blackboard -->
      <rect x="6" y="224" width="292" height="188" rx="14" fill="#F1F8F5" stroke="#85BFA9" stroke-width="1.5"/>
      <text x="20" y="248" font-size="13.5" font-weight="700" fill="#14533E">Shared /project Blackboard</text>
      <text x="20" y="266" font-size="11" font-weight="600" fill="#2E7A61">Co-authorable 0777 · Full Sci Stack</text>

      <!-- Visual mini-file cards inside /project -->
      <rect x="20" y="280" width="80" height="58" rx="8" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <path d="M36 296 L46 303 L36 310 M52 310 L66 310" fill="none" stroke="#1E5AA8" stroke-width="2.2" stroke-linecap="round"/>
      <text x="60" y="328" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E293B">solver.py</text>

      <rect x="111" y="280" width="80" height="58" rx="8" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <line x1="125" y1="296" x2="177" y2="296" stroke="#216B56" stroke-width="2.5" stroke-linecap="round"/>
      <line x1="125" y1="305" x2="168" y2="305" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
      <line x1="125" y1="313" x2="173" y2="313" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
      <text x="151" y="328" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E293B">proof.md</text>

      <rect x="202" y="280" width="82" height="58" rx="8" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <circle cx="243" cy="303" r="11" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.6"/>
      <path d="M238 303 L242 307 L249 299" fill="none" stroke="#15803D" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
      <text x="243" y="328" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E293B">cert.json</text>

      <!-- Execd badge footer inside /project -->
      <rect x="20" y="350" width="264" height="48" rx="9" fill="#FFFFFF" stroke="#C5DFD5" stroke-width="1.1"/>
      <text x="152" y="370" text-anchor="middle" font-size="11.5" font-weight="700" fill="#1E293B">Persistent execd Daemon</text>
      <text x="152" y="387" text-anchor="middle" font-size="10.5" fill="#475569">gcc · numpy · scipy · z3 · pysat · 0.4s boot</text>

      <!-- Bottom-Right Hub: Native O(1) MessageBus -->
      <rect x="314" y="224" width="292" height="188" rx="14" fill="#FDF8EE" stroke="#DAB878" stroke-width="1.5"/>
      <text x="328" y="248" font-size="13.5" font-weight="700" fill="#784B0D">Native MessageBus</text>
      <text x="328" y="266" font-size="11" font-weight="600" fill="#9A6820">0% Truncation · Exact Read Receipts</text>

      <!-- Visual routing pills inside MessageBus -->
      <rect x="328" y="282" width="82" height="46" rx="10" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.3"/>
      <text x="369" y="303" text-anchor="middle" font-size="13" font-weight="800" fill="#1E5AA8">@all</text>
      <text x="369" y="320" text-anchor="middle" font-size="10" font-weight="600" fill="#475569">Broadcast</text>

      <rect x="419" y="282" width="82" height="46" rx="10" fill="#FFFFFF" stroke="#6EE7B7" stroke-width="1.3"/>
      <text x="460" y="303" text-anchor="middle" font-size="13" font-weight="800" fill="#15803D">DM</text>
      <text x="460" y="320" text-anchor="middle" font-size="10" font-weight="600" fill="#475569">Peer-to-Peer</text>

      <rect x="510" y="282" width="82" height="46" rx="10" fill="#FFFFFF" stroke="#C4B5FD" stroke-width="1.3"/>
      <text x="551" y="303" text-anchor="middle" font-size="13" font-weight="800" fill="#6D28D9">#topic</text>
      <text x="551" y="320" text-anchor="middle" font-size="10" font-weight="600" fill="#475569">Self-Named</text>

      <!-- OpenAI-compatible gateway bar -->
      <rect x="328" y="344" width="264" height="54" rx="9" fill="#FFFFFF" stroke="#E5CF9F" stroke-width="1.1"/>
      <text x="460" y="366" text-anchor="middle" font-size="11.5" font-weight="700" fill="#1E293B">Any OpenAI-Compatible API</text>
      <text x="460" y="384" text-anchor="middle" font-size="10.5" fill="#475569">Shared HTTP/2 · 20× Auto-Retry · 1M Context</text>
    </svg>
    """

    # Right scene SVG: Ablations (top) + Zero-Trust Eval (bottom)
    right_svg = f"""
    <svg width="318" height="482" viewBox="0 0 318 482">
      <!-- Top Box: Module 3 Causal Ablations -->
      <rect x="2" y="2" width="314" height="222" rx="14" fill="#F7F4FB" stroke="#C8B8DF" stroke-width="1.5"/>
      <circle cx="24" cy="28" r="12" fill="#5B3A8C"/>
      <text x="24" y="32.5" text-anchor="middle" font-size="13" font-weight="700" fill="#FFFFFF">3</text>
      <text x="44" y="33" font-size="15" font-weight="700" fill="#3B1D6E">Causal Ablations</text>

      <!-- 3 crisp visual mode chips -->
      <rect x="16" y="52" width="286" height="44" rx="10" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.3"/>
      <circle cx="38" cy="74" r="10" fill="#DBEAFE" stroke="#285F97" stroke-width="1.3"/>
      <text x="38" y="78" text-anchor="middle" font-size="11" font-weight="800" fill="#1E5AA8">✓</text>
      <text x="58" y="71" font-size="12.5" font-weight="700" fill="#0F172A">Full Native</text>
      <text x="58" y="87" font-size="10.5" fill="#475569">@all  +  DM  +  #channels</text>
      <text x="290" y="78" text-anchor="end" font-size="10.5" font-weight="700" fill="#1E5AA8">1M ctx</text>

      <rect x="16" y="106" width="286" height="44" rx="10" fill="#FFFFFF" stroke="#C4B5FD" stroke-width="1.3"/>
      <circle cx="38" cy="128" r="10" fill="#F3E8FF" stroke="#6D28D9" stroke-width="1.3"/>
      <text x="38" y="132" text-anchor="middle" font-size="11" font-weight="800" fill="#6D28D9">⊘</text>
      <text x="58" y="125" font-size="12.5" font-weight="700" fill="#0F172A">No-Broadcast</text>
      <text x="58" y="141" font-size="10.5" fill="#475569">DM + #channels only</text>
      <text x="290" y="132" text-anchor="end" font-size="10.5" font-weight="700" fill="#6D28D9">no @all</text>

      <rect x="16" y="160" width="286" height="48" rx="10" fill="#FFFFFF" stroke="#F1B8C2" stroke-width="1.3"/>
      <circle cx="38" cy="184" r="10" fill="#FFE4E6" stroke="#A0374C" stroke-width="1.3"/>
      <text x="38" y="188" text-anchor="middle" font-size="11" font-weight="800" fill="#A0374C">✕</text>
      <text x="58" y="181" font-size="12.5" font-weight="700" fill="#0F172A">Blackboard &amp; Memory</text>
      <text x="58" y="197" font-size="10.5" fill="#475569">/project only · 32k vs 64k vs 1M</text>

      <!-- Connector down arrow -->
      <line x1="159" y1="224" x2="159" y2="246" stroke="#5B3A8C" stroke-width="2"/>
      <polygon points="153,244 165,244 159,254" fill="#5B3A8C"/>

      <!-- Bottom Box: Module 4 Zero-Trust Eval -->
      <rect x="2" y="256" width="314" height="224" rx="14" fill="#F0F8F4" stroke="#94C5B1" stroke-width="1.5"/>
      <circle cx="24" cy="282" r="12" fill="#166049"/>
      <text x="24" y="286.5" text-anchor="middle" font-size="13" font-weight="700" fill="#FFFFFF">4</text>
      <text x="44" y="287" font-size="15" font-weight="700" fill="#114B38">Zero-Trust Evaluation</text>

      <!-- Visual Card A: Org Topology Icon -->
      <rect x="16" y="306" width="286" height="74" rx="11" fill="#FFFFFF" stroke="#B2D6C7" stroke-width="1.3"/>
      <!-- Mini network glyph -->
      <line x1="42" y1="332" x2="66" y2="343" stroke="#285F97" stroke-width="1.8"/>
      <line x1="42" y1="358" x2="66" y2="343" stroke="#285F97" stroke-width="1.8"/>
      <line x1="66" y1="343" x2="88" y2="332" stroke="#216B56" stroke-width="1.8"/>
      <line x1="66" y1="343" x2="88" y2="358" stroke="#B47B2B" stroke-width="1.8"/>
      <circle cx="42" cy="332" r="5" fill="#285F97"/>
      <circle cx="42" cy="358" r="5" fill="#285F97"/>
      <circle cx="66" cy="343" r="6.5" fill="#166049"/>
      <circle cx="88" cy="332" r="5" fill="#216B56"/>
      <circle cx="88" cy="358" r="5" fill="#B47B2B"/>
      <text x="108" y="335" font-size="12.5" font-weight="700" fill="#0F172A">Org Topology</text>
      <text x="108" y="354" font-size="10.8" fill="#475569">Cent · #Ch · LCC · Gov / Aud</text>
      <text x="108" y="370" font-size="10.5" font-weight="600" fill="#1E7D63">Causal receipts · &lt;1s</text>

      <!-- Visual Card B: Exact Math Shield -->
      <rect x="16" y="392" width="286" height="74" rx="11" fill="#FFFFFF" stroke="#B2D6C7" stroke-width="1.3"/>
      <path d="M62 406 L84 414 L84 432 C84 446 74 454 62 459 C50 454 40 446 40 432 L40 414 Z" fill="#DCFCE7" stroke="#15803D" stroke-width="2"/>
      <path d="M53 432 L59 438 L72 424" fill="none" stroke="#15803D" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/>
      <text x="108" y="421" font-size="12.5" font-weight="700" fill="#0F172A">Exact Math Verifiers</text>
      <text x="108" y="440" font-size="10.8" fill="#475569">Disks · Brent · F₃ⁿ · K₅ · C₁</text>
      <text x="108" y="456" font-size="10.5" font-weight="700" fill="#15803D">No LLM Judge</text>
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:14px;padding:14px 16px;height:100%;">
      <!-- Panel 1: Left -->
      <div class="card" style="width:294px;background:#FBF7EE;border-color:#D9C293;padding:14px;display:flex;flex-direction:column;justify-content:space-between;">
        <div>
          <div class="panel-hdr" style="color:#634009;">
            <span class="badge-num" style="background:#8C5A12;">1</span>
            <span>Open Problems</span>
          </div>
          <div class="sub-lbl" style="margin:3px 0 18px 32px;">10 Frontier Tasks · 8 Domains</div>
          <div style="margin-top:8px;">{problem_icons}</div>
        </div>
        <div style="background:#FFFDF7;border:1.3px solid #D9C293;border-radius:10px;padding:11px 10px;text-align:center;">
          <div style="display:flex;justify-content:center;gap:6px;margin-bottom:6px;">
            <span class="pill" style="background:#FEE2E2;color:#991B1B;border:1px solid #FCA5A5;">⊘ No Roles</span>
            <span class="pill" style="background:#FEE2E2;color:#991B1B;border:1px solid #FCA5A5;">⊘ No Leader</span>
          </div>
          <div style="font-size:13px;font-weight:800;color:#0F172A;">N ∈ {{1, 16, 64, 128}}</div>
          <div style="font-size:11px;color:#475569;margin-top:3px;">Fixed 40 turns / agent · ★ Exact check</div>
        </div>
      </div>

      <!-- Arrow 1 -> 2 -->
      <div style="display:flex;align-items:center;margin:0 -6px;">
        <svg width="24" height="24" viewBox="0 0 24 24"><line x1="1" y1="12" x2="17" y2="12" stroke="#475569" stroke-width="2.6"/><polygon points="15,6 23,12 15,18" fill="#475569"/></svg>
      </div>

      <!-- Panel 2: Center -->
      <div class="card" style="width:640px;background:#F2F6FB;border-color:#A5BFDC;padding:14px;">
        <div class="panel-hdr" style="color:#163D73;margin-bottom:8px;">
          <span class="badge-num" style="background:#1E5AA8;">2</span>
          <span>Shared Multi-UID Sandbox &amp; Native Bus</span>
        </div>
        {center_svg}
      </div>

      <!-- Arrow 2 -> 3/4 -->
      <div style="display:flex;flex-direction:column;justify-content:space-around;align-items:center;margin:0 -6px;padding:60px 0;">
        <svg width="24" height="24" viewBox="0 0 24 24"><line x1="1" y1="12" x2="17" y2="12" stroke="#5B3A8C" stroke-width="2.6"/><polygon points="15,6 23,12 15,18" fill="#5B3A8C"/></svg>
        <svg width="24" height="24" viewBox="0 0 24 24"><line x1="1" y1="12" x2="17" y2="12" stroke="#166049" stroke-width="2.6"/><polygon points="15,6 23,12 15,18" fill="#166049"/></svg>
      </div>

      <!-- Panel 3 & 4: Right -->
      <div style="width:318px;">
        {right_svg}
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 2: Real Sample Data Point (Visual Storyboard of N=128 Circle Packing)
# Canvas: 1350 x 520 px  (ICML 6.75 x 2.60 in) — ZERO GRAPHS, PURE VISUAL!
# ══════════════════════════════════════════════════════════════════════════════
def build_fig2_html(bundle: dict) -> tuple[int, int, str]:
    W, H = 1350, 520

    # Render the ACTUAL 32 verified circles into crisp SVG (no axes, pure geometric art!)
    circles = bundle["fig2_n32_circles"]
    radii = [c[2] for c in circles]
    rmin, rmax = min(radii), max(radii)
    sq_x, sq_y, sq_s = 134, 62, 232  # centered cleanly inside middle panel SVG

    # Build contact lines + shaded circles
    contact_lines = []
    for i in range(len(circles)):
        x1, y1, r1 = circles[i]
        for j in range(i + 1, len(circles)):
            x2, y2, r2 = circles[j]
            if abs(math.hypot(x1 - x2, y1 - y2) - (r1 + r2)) < 3e-3:
                px1, py1 = sq_x + x1 * sq_s, sq_y + (1 - y1) * sq_s
                px2, py2 = sq_x + x2 * sq_s, sq_y + (1 - y2) * sq_s
                contact_lines.append(f'<line x1="{px1:.1f}" y1="{py1:.1f}" x2="{px2:.1f}" y2="{py2:.1f}" stroke="#94A3B8" stroke-width="0.9" opacity="0.5"/>')

    # Clean editorial teal-to-slate-blue interpolation by radius
    def _disk_color(r: float) -> str:
        t = (r - rmin) / max(1e-9, rmax - rmin)
        # Interpolate #8FD3C1 (small) -> #3A86B5 (mid) -> #1E4E8C (large)
        if t < 0.5:
            u = t * 2
            c0, c1 = (143, 211, 193), (58, 134, 181)
        else:
            u = (t - 0.5) * 2
            c0, c1 = (58, 134, 181), (30, 78, 140)
        rgb = tuple(int(c0[k] + (c1[k] - c0[k]) * u) for k in range(3))
        return f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"

    disk_els = []
    for x, y, r in circles:
        cx = sq_x + x * sq_s
        cy = sq_y + (1 - y) * sq_s
        rr = r * sq_s
        disk_els.append(f'<circle cx="{cx:.2f}" cy="{cy:.2f}" r="{rr:.2f}" fill="{_disk_color(r)}" fill-opacity="0.90" stroke="#1E293B" stroke-width="1.15"/>')

    # Panel A SVG: Spontaneous Channel Formation (N=128 robot crowd -> 4 #channel clusters)
    panel_a_svg = f"""
    <svg width="100%" height="440" viewBox="0 0 398 436">
      <defs>
        <marker id="fa" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#64748B"/>
        </marker>
      </defs>

      <!-- Top: Unstructured N=128 Start -->
      <rect x="10" y="6" width="378" height="106" rx="12" fill="#FFFFFF" stroke="#D8C294" stroke-width="1.3"/>
      <text x="24" y="25" font-size="11.5" font-weight="700" fill="#784B0D">t = 0 min · Identical Unassigned Swarm (N = 128)</text>
      {bot_svg("a-curious", 66, 68, 56, -6)}
      {bot_svg("b-curious", 122, 72, 56, 4)}
      {bot_svg("c-curious", 178, 66, 56, -5)}
      {bot_svg("d-curious", 234, 72, 56, 6)}
      {bot_svg("a-curious", 290, 68, 56, -3)}
      {bot_svg("b-curious", 344, 70, 52, 5, 0.55)}

      <!-- Split arrows downward -->
      <path d="M120 112 Q100 132 100 150" fill="none" stroke="#64748B" stroke-width="2" marker-end="url(#fa)"/>
      <path d="M278 112 Q298 132 298 150" fill="none" stroke="#64748B" stroke-width="2" marker-end="url(#fa)"/>
      <rect x="135" y="121" width="128" height="22" rx="11" fill="#FEF3C7" stroke="#F59E0B" stroke-width="1"/>
      <text x="199" y="136" text-anchor="middle" font-size="10.8" font-weight="700" fill="#92400E">0.3–8.3 min · Self-Split</text>

      <!-- 4 Emergent #Channel Pods (2x2 visual clusters with robot heads!) -->
      <!-- #circle-packing -->
      <rect x="10" y="156" width="184" height="128" rx="12" fill="#EFF6FF" stroke="#93C5FD" stroke-width="1.4"/>
      <rect x="20" y="165" width="112" height="21" rx="10.5" fill="#1E5AA8"/>
      <text x="76" y="179" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#circle-packing</text>
      <text x="184" y="179" text-anchor="end" font-size="10.5" font-weight="700" fill="#1E5AA8">60 msgs</text>
      {bot_svg("a-speaking", 58, 224, 62, -4)}
      {bot_svg("b-focused", 112, 232, 58, 3)}
      {bot_svg("a-attentive", 156, 222, 52, -2)}
      <rect x="22" y="256" width="160" height="21" rx="8" fill="#FFFFFF" stroke="#BFDBFE" stroke-width="1"/>
      <text x="102" y="270" text-anchor="middle" font-size="10.2" font-weight="600" fill="#1E3A5F">“Posting n=26, 32 seeds”</text>

      <!-- #verification -->
      <rect x="204" y="156" width="184" height="128" rx="12" fill="#ECFDF5" stroke="#6EE7B7" stroke-width="1.4"/>
      <rect x="214" y="165" width="96" height="21" rx="10.5" fill="#15803D"/>
      <text x="262" y="179" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#verification</text>
      <text x="378" y="179" text-anchor="end" font-size="10.5" font-weight="700" fill="#15803D">36 msgs</text>
      {bot_svg("b-squinting", 254, 224, 62, 4)}
      {bot_svg("c-focused", 316, 228, 60, -3)}
      <circle cx="362" cy="218" r="14" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.6"/>
      <path d="M356 218 L360 222 L369 213" fill="none" stroke="#15803D" stroke-width="2.4" stroke-linecap="round"/>
      <rect x="216" y="256" width="160" height="21" rx="8" fill="#FFFFFF" stroke="#A7F3D0" stroke-width="1"/>
      <text x="296" y="270" text-anchor="middle" font-size="10.2" font-weight="600" fill="#14533E">“Exact Fraction check ✓”</text>

      <!-- #packing -->
      <rect x="10" y="294" width="184" height="128" rx="12" fill="#FFFBEB" stroke="#FCD34D" stroke-width="1.4"/>
      <rect x="20" y="303" width="76" height="21" rx="10.5" fill="#B47B2B"/>
      <text x="58" y="317" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#packing</text>
      <text x="184" y="317" text-anchor="end" font-size="10.5" font-weight="700" fill="#92400E">15 msgs</text>
      {bot_svg("c-speaking", 66, 364, 60, -3)}
      {bot_svg("d-attentive", 136, 366, 58, 4)}
      <rect x="22" y="394" width="160" height="21" rx="8" fill="#FFFFFF" stroke="#FDE68A" stroke-width="1"/>
      <text x="102" y="408" text-anchor="middle" font-size="10.2" font-weight="600" fill="#784B0D">“Sharing C++ / SLSQP”</text>

      <!-- #heilbronn -->
      <rect x="204" y="294" width="184" height="128" rx="12" fill="#F5F3FF" stroke="#C4B5FD" stroke-width="1.4"/>
      <rect x="214" y="303" width="84" height="21" rx="10.5" fill="#6D28D9"/>
      <text x="256" y="317" text-anchor="middle" font-size="11" font-weight="700" fill="#FFFFFF">#heilbronn</text>
      <text x="378" y="317" text-anchor="end" font-size="10.5" font-weight="700" fill="#6D28D9">t = 8.3m</text>
      {bot_svg("d-curious", 260, 364, 60, -5)}
      {bot_svg("a-focused", 330, 366, 58, 3)}
      <rect x="216" y="394" width="160" height="21" rx="8" fill="#FFFFFF" stroke="#DDD6FE" stroke-width="1"/>
      <text x="296" y="408" text-anchor="middle" font-size="10.2" font-weight="600" fill="#4C1D95">“Taking triangle lane!”</text>
    </svg>
    """

    # Panel B SVG: Centerpiece — Actual Verified n=32 Packing + 3-Robot Relay Chain
    panel_b_svg = f"""
    <svg width="100%" height="440" viewBox="0 0 500 436">
      <defs>
        <marker id="fb-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#15803D"/>
        </marker>
        <marker id="fb-b" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#1E5AA8"/>
        </marker>
      </defs>

      <!-- Real n=32 unit square [0,1]^2 -->
      <rect x="{sq_x-8}" y="{sq_y-8}" width="{sq_s+16}" height="{sq_s+16}" rx="10" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>
      <rect x="{sq_x}" y="{sq_y}" width="{sq_s}" height="{sq_s}" fill="#F8FBFE" stroke="#0F172A" stroke-width="2"/>
      {''.join(contact_lines)}
      {''.join(disk_els)}

      <!-- Top verified stamp above square -->
      <rect x="96" y="8" width="308" height="36" rx="18" fill="#DCFCE7" stroke="#22C55E" stroke-width="1.5"/>
      <text x="250" y="31" text-anchor="middle" font-size="13.5" font-weight="800" fill="#14533E">Exact Verified n = 32 : Σrᵢ = 2.939573 ✓</text>

      <!-- Left Robot: Research61 (Seed) -->
      <rect x="6" y="102" width="108" height="148" rx="12" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.4"/>
      {bot_svg("b-focused", 60, 146, 74, -4)}
      <text x="60" y="196" text-anchor="middle" font-size="12.5" font-weight="800" fill="#1E5AA8">R61</text>
      <text x="60" y="213" text-anchor="middle" font-size="10.5" font-weight="700" fill="#334155">Seed Packing</text>
      <text x="60" y="232" text-anchor="middle" font-size="10.5" font-weight="600" fill="#475569">2.939493</text>

      <!-- Right Robot: Research75 (Auditor / Leaderboard) -->
      <rect x="386" y="102" width="108" height="148" rx="12" fill="#FFFFFF" stroke="#FCD34D" stroke-width="1.4"/>
      {bot_svg("c-relieved", 440, 146, 74, 4)}
      <text x="440" y="196" text-anchor="middle" font-size="12.5" font-weight="800" fill="#92400E">R75</text>
      <text x="440" y="213" text-anchor="middle" font-size="10.5" font-weight="700" fill="#334155">Exact Auditor</text>
      <text x="440" y="232" text-anchor="middle" font-size="10.5" font-weight="700" fill="#15803D">Board Cert ✓</text>

      <!-- Bottom Robot: Research97 (Joint SLSQP Polish + Fraction Proof) -->
      <rect x="92" y="330" width="316" height="96" rx="13" fill="#ECFDF5" stroke="#34A87E" stroke-width="1.6"/>
      {bot_svg("a-speaking", 148, 378, 78, -2)}
      <text x="198" y="362" font-size="13" font-weight="800" fill="#14533E">R97 · Joint SLSQP Polish</text>
      <text x="198" y="382" font-size="11.2" font-weight="700" fill="#15803D">+7.9×10⁻⁵ over R61 → 2.939573</text>
      <text x="198" y="402" font-size="10.5" fill="#334155">Exact Fraction proof · n=26: 2.635983</text>

      <!-- Relay Curved Arrows: R61 -> R97 -> R75 -->
      <path d="M58 252 Q58 345 88 364" fill="none" stroke="#1E5AA8" stroke-width="2.6" marker-end="url(#fb-b)"/>
      <path d="M410 364 Q442 345 442 254" fill="none" stroke="#15803D" stroke-width="2.6" marker-end="url(#fb-g)"/>
      <line x1="250" y1="330" x2="250" y2="306" stroke="#15803D" stroke-width="2.2" marker-end="url(#fb-g)"/>
    </svg>
    """

    # Panel C SVG: Spontaneous Niche Differentiation (peeling off from 100-agent crowd)
    panel_c_svg = f"""
    <svg width="100%" height="440" viewBox="0 0 366 436">
      <defs>
        <marker id="fc-p" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto">
          <path d="M0 1 L9 5 L0 9 z" fill="#6D28D9"/>
        </marker>
      </defs>

      <!-- Top compact crowd pill -->
      <rect x="8" y="6" width="350" height="82" rx="12" fill="#FFFFFF" stroke="#CBD5E1" stroke-width="1.3"/>
      {bot_svg("a-focused", 52, 46, 52, -4, 0.7)}
      {bot_svg("b-focused", 90, 48, 52, 4, 0.7)}
      {bot_svg("c-focused", 128, 46, 52, -3, 0.7)}
      {bot_svg("d-focused", 166, 48, 52, 5, 0.7)}
      <text x="275" y="42" text-anchor="middle" font-size="13" font-weight="800" fill="#1E293B">~100 Searchers</text>
      <text x="275" y="61" text-anchor="middle" font-size="11" font-weight="600" fill="#64748B">Dense numerical pool</text>

      <!-- Peel-off arrows -->
      <path d="M183 88 L183 116" fill="none" stroke="#6D28D9" stroke-width="2.3" marker-end="url(#fc-p)"/>
      <rect x="200" y="92" width="142" height="20" rx="10" fill="#F3E8FF" stroke="#C4B5FD" stroke-width="1"/>
      <text x="271" y="106" text-anchor="middle" font-size="10.2" font-weight="700" fill="#5B21B6">Self-initiated peel-off</text>

      <!-- Niche 1: Research05 Theory & KKT Rigidity -->
      <rect x="8" y="122" width="350" height="142" rx="14" fill="#FFFFFF" stroke="#C4B5FD" stroke-width="1.5"/>
      <rect x="20" y="132" width="178" height="22" rx="11" fill="#5B3A8C"/>
      <text x="109" y="147" text-anchor="middle" font-size="11.2" font-weight="700" fill="#FFFFFF">Niche 1 · KKT Theory</text>
      {bot_svg("a-squinting", 68, 204, 86, -4)}
      <!-- Mini KKT force-balance diagram icon -->
      <rect x="128" y="164" width="218" height="86" rx="10" fill="#FAF5FF" stroke="#DDD6FE" stroke-width="1.1"/>
      <circle cx="164" cy="207" r="18" fill="#EDE9FE" stroke="#6D28D9" stroke-width="1.8"/>
      <line x1="164" y1="207" x2="188" y2="195" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc-p)"/>
      <line x1="164" y1="207" x2="140" y2="195" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc-p)"/>
      <line x1="164" y1="207" x2="164" y2="233" stroke="#6D28D9" stroke-width="2" marker-end="url(#fc-p)"/>
      <text x="202" y="188" font-size="12" font-weight="800" fill="#3B1D6E">Research05</text>
      <text x="202" y="207" font-size="10.8" font-weight="600" fill="#334155">Self-stress rigidity</text>
      <text x="202" y="224" font-size="10.8" font-weight="600" fill="#334155">&amp; global upper bounds</text>
      <text x="202" y="241" font-size="9.8" font-style="italic" fill="#6D28D9">“Distinct from ~100 solvers”</text>

      <!-- Niche 2: Research51 & R07 Heilbronn Triangles -->
      <rect x="8" y="280" width="350" height="142" rx="14" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.5"/>
      <rect x="20" y="290" width="192" height="22" rx="11" fill="#1E5AA8"/>
      <text x="116" y="305" text-anchor="middle" font-size="11.2" font-weight="700" fill="#FFFFFF">Niche 2 · Heilbronn Lane</text>
      {bot_svg("c-curious", 54, 360, 72, -5)}
      {bot_svg("b-focused", 96, 376, 64, 5)}
      <!-- Mini Heilbronn triangle square icon -->
      <rect x="136" y="322" width="210" height="86" rx="10" fill="#EFF6FF" stroke="#BFDBFE" stroke-width="1.1"/>
      <rect x="148" y="338" width="52" height="52" fill="#FFFFFF" stroke="#1E3A5F" stroke-width="1.5"/>
      <polygon points="154,384 194,380 172,344" fill="#BFDBFE" fill-opacity="0.7" stroke="#1E5AA8" stroke-width="1.5"/>
      <circle cx="154" cy="384" r="3.2" fill="#0F172A"/>
      <circle cx="194" cy="380" r="3.2" fill="#0F172A"/>
      <circle cx="172" cy="344" r="3.2" fill="#0F172A"/>
      <circle cx="192" cy="346" r="3.2" fill="#0F172A"/>
      <circle cx="154" cy="350" r="3.2" fill="#0F172A"/>
      <text x="212" y="346" font-size="12" font-weight="800" fill="#163D73">R51 &amp; R07</text>
      <text x="212" y="365" font-size="10.8" font-weight="600" fill="#334155">Min-area triangles</text>
      <text x="212" y="382" font-size="10.8" font-weight="600" fill="#334155">n = 11..14 point sets</text>
      <text x="212" y="399" font-size="9.8" font-style="italic" fill="#1E5AA8">“Avoid 128× redundancy”</text>
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:14px;padding:14px 16px;height:100%;">
      <!-- Panel (a): exact fit 396 + 506 + 388 + 28 gaps + 32 pad = 1350px -->
      <div class="card" style="width:396px;flex-shrink:0;background:#FBF7EE;border-color:#D8C294;padding:12px 12px;">
        <div class="panel-hdr" style="color:#5C3B08;margin-bottom:4px;">
          <span class="badge-num" style="background:#8C5A12;">a</span>
          <span>Spontaneous #Channel Splitting</span>
        </div>
        {panel_a_svg}
      </div>

      <!-- Panel (b) -->
      <div class="card" style="width:506px;flex-shrink:0;background:#F2F7FB;border-color:#A8C3DF;padding:12px 12px;">
        <div class="panel-hdr" style="color:#163D73;margin-bottom:4px;">
          <span class="badge-num" style="background:#1E5AA8;">b</span>
          <span>Multi-Agent Relay → Exact Verified Packing</span>
        </div>
        {panel_b_svg}
      </div>

      <!-- Panel (c) -->
      <div class="card" style="width:388px;flex-shrink:0;background:#F6F3FA;border-color:#C5B6DC;padding:12px 12px;">
        <div class="panel-hdr" style="color:#3B1D6E;margin-bottom:4px;">
          <span class="badge-num" style="background:#5B3A8C;">c</span>
          <span>Spontaneous Niche Roles</span>
        </div>
        {panel_c_svg}
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 3: Four Emergent Organizational Behavior Modes at N=128 (2x2 Field Guide)
# Canvas: 1350 x 770 px  (ICML 6.75 x 3.85 in) — ZERO GRAPHS, PURE VISUAL!
# ══════════════════════════════════════════════════════════════════════════════
def build_fig3_html() -> tuple[int, int, str]:
    W, H = 1350, 770

    # ── Mode (a): Decentralized Federation (DeepSeek) ─────────────────────────
    mode_a_svg = f"""
    <svg width="622" height="290" viewBox="0 0 622 290">
      <!-- Inter-cluster clean bridges -->
      <line x1="158" y1="88" x2="296" y2="88" stroke="#285F97" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="158" y1="204" x2="296" y2="204" stroke="#285F97" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="108" y1="128" x2="108" y2="162" stroke="#285F97" stroke-width="2.5" stroke-dasharray="5 4"/>
      <line x1="344" y1="128" x2="344" y2="162" stroke="#285F97" stroke-width="2.5" stroke-dasharray="5 4"/>

      <!-- 4 Autonomous #channel Sub-Team Pods -->
      <rect x="16" y="24" width="184" height="106" rx="14" fill="#FFFFFF" stroke="#8FB4DC" stroke-width="1.5"/>
      <rect x="26" y="32" width="74" height="19" rx="9.5" fill="#1E5AA8"/>
      <text x="63" y="45" text-anchor="middle" font-size="10.2" font-weight="700" fill="#FFFFFF">#theory</text>
      {bot_svg("a-curious", 66, 92, 62, -5)}
      {bot_svg("a-focused", 122, 94, 58, 4)}
      {bot_svg("a-relieved", 168, 86, 52, -2)}

      <rect x="252" y="24" width="184" height="106" rx="14" fill="#FFFFFF" stroke="#8FB4DC" stroke-width="1.5"/>
      <rect x="262" y="32" width="84" height="19" rx="9.5" fill="#1E5AA8"/>
      <text x="304" y="45" text-anchor="middle" font-size="10.2" font-weight="700" fill="#FFFFFF">#numerics</text>
      {bot_svg("a-speaking", 302, 92, 62, 3)}
      {bot_svg("b-focused", 358, 94, 58, -4)}
      {bot_svg("a-curious", 404, 86, 52, 3)}

      <rect x="16" y="160" width="184" height="106" rx="14" fill="#FFFFFF" stroke="#8FB4DC" stroke-width="1.5"/>
      <rect x="26" y="168" width="84" height="19" rx="9.5" fill="#1E7D63"/>
      <text x="68" y="181" text-anchor="middle" font-size="10.2" font-weight="700" fill="#FFFFFF">#auditing</text>
      {bot_svg("b-squinting", 66, 228, 62, -3)}
      {bot_svg("a-attentive", 126, 230, 58, 5)}
      <circle cx="174" cy="222" r="14" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.6"/>
      <path d="M168 222 L172 226 L181 217" fill="none" stroke="#15803D" stroke-width="2.4" stroke-linecap="round"/>

      <rect x="252" y="160" width="184" height="106" rx="14" fill="#FFFFFF" stroke="#8FB4DC" stroke-width="1.5"/>
      <rect x="262" y="168" width="86" height="19" rx="9.5" fill="#5B3A8C"/>
      <text x="305" y="181" text-anchor="middle" font-size="10.2" font-weight="700" fill="#FFFFFF">#synthesis</text>
      {bot_svg("a-relieved", 308, 228, 62, 2)}
      {bot_svg("b-curious", 374, 228, 58, -4)}

      <!-- Right Side: Rich Tall Output Stack -->
      <rect x="462" y="24" width="146" height="242" rx="14" fill="#FFFFFF" stroke="#60A5FA" stroke-width="1.6"/>
      <text x="535" y="48" text-anchor="middle" font-size="12" font-weight="800" fill="#163D73">/project Output</text>
      <!-- Stacked neat artifact layers -->
      <rect x="480" y="62" width="110" height="26" rx="6" fill="#DBEAFE" stroke="#285F97" stroke-width="1.1"/>
      <text x="535" y="79" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E3A5F">297 Code Files</text>
      <rect x="480" y="94" width="110" height="26" rx="6" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.1"/>
      <text x="535" y="111" text-anchor="middle" font-size="10.5" font-weight="700" fill="#14533E">133 Audits ✓</text>
      <rect x="480" y="126" width="110" height="26" rx="6" fill="#EDE9FE" stroke="#6D28D9" stroke-width="1.1"/>
      <text x="535" y="143" text-anchor="middle" font-size="10.5" font-weight="700" fill="#4C1D95">13 Gov · 10 Syn</text>
      <rect x="480" y="158" width="110" height="26" rx="6" fill="#EFF6FF" stroke="#3B82F6" stroke-width="1.1"/>
      <text x="535" y="175" text-anchor="middle" font-size="10.5" font-weight="700" fill="#1E5AA8">693 Total Files</text>

      <rect x="476" y="200" width="118" height="52" rx="9" fill="#ECFDF5" stroke="#34A87E" stroke-width="1.2"/>
      <text x="535" y="221" text-anchor="middle" font-size="11.5" font-weight="800" fill="#14533E">Cent = 0.12 ↓</text>
      <text x="535" y="240" text-anchor="middle" font-size="10.5" font-weight="700" fill="#15803D">5 #ch · 3.15× @128</text>
    </svg>
    """

    # ── Mode (b): Centralized Star Hub (Kimi) ─────────────────────────────────
    hub_cx, hub_cy = 224, 146
    sat_angles = [0, 45, 90, 135, 180, 225, 270, 315]
    spokes = []
    sats = []
    for idx, deg in enumerate(sat_angles):
        rad = math.radians(deg)
        sx = hub_cx + 124 * math.cos(rad)
        sy = hub_cy + 96 * math.sin(rad)
        spokes.append(f'<line x1="{hub_cx}" y1="{hub_cy}" x2="{sx:.1f}" y2="{sy:.1f}" stroke="#C47D1A" stroke-width="2.2" opacity="0.72"/>')
        mood = "c-attentive" if idx % 2 == 0 else "c-curious"
        sats.append(bot_svg(mood, sx, sy, 52, -4 if idx % 2 == 0 else 4))

    mode_b_svg = f"""
    <svg width="622" height="290" viewBox="0 0 622 290">
      <!-- Outer hub orbit ring -->
      <ellipse cx="{hub_cx}" cy="{hub_cy}" rx="124" ry="96" fill="none" stroke="#F3D49B" stroke-width="1.5" stroke-dasharray="6 4"/>
      {''.join(spokes)}
      {''.join(sats)}

      <!-- Central Dominant Hub Robot -->
      <circle cx="{hub_cx}" cy="{hub_cy}" r="48" fill="#FEF3C7" stroke="#D97706" stroke-width="2.4"/>
      {bot_svg("c-speaking", hub_cx, hub_cy + 2, 82, 0)}
      <rect x="{hub_cx - 48}" y="{hub_cy + 36}" width="96" height="21" rx="10.5" fill="#B47B2B"/>
      <text x="{hub_cx}" y="{hub_cy + 50}" text-anchor="middle" font-size="10.5" font-weight="800" fill="#FFFFFF">Central Hub</text>

      <!-- DM label chip -->
      <rect x="24" y="16" width="108" height="24" rx="12" fill="#FFFFFF" stroke="#E5B96B" stroke-width="1.2"/>
      <text x="78" y="32" text-anchor="middle" font-size="11" font-weight="700" fill="#92400E">926 Msgs (377 DM)</text>

      <!-- Right Side: Document-Heavy Output Stack -->
      <rect x="462" y="24" width="146" height="242" rx="14" fill="#FFFFFF" stroke="#E5B96B" stroke-width="1.6"/>
      <text x="535" y="48" text-anchor="middle" font-size="12" font-weight="800" fill="#784B0D">/project Output</text>
      <rect x="480" y="64" width="110" height="32" rx="6" fill="#FEF3C7" stroke="#D97706" stroke-width="1.1"/>
      <text x="535" y="84" text-anchor="middle" font-size="10.5" font-weight="700" fill="#784B0D">313 Docs / Notes</text>
      <rect x="480" y="104" width="110" height="28" rx="6" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.1"/>
      <text x="535" y="122" text-anchor="middle" font-size="10.5" font-weight="700" fill="#14533E">58 Audits</text>
      <rect x="480" y="140" width="110" height="28" rx="6" fill="#F1F5F9" stroke="#94A3B8" stroke-width="1.1"/>
      <text x="535" y="158" text-anchor="middle" font-size="10.5" font-weight="600" fill="#475569">1 Code File</text>

      <rect x="476" y="196" width="118" height="56" rx="9" fill="#FFFBEB" stroke="#F59E0B" stroke-width="1.2"/>
      <text x="535" y="218" text-anchor="middle" font-size="11.5" font-weight="800" fill="#92400E">Cent = 0.50 ↑</text>
      <text x="535" y="238" text-anchor="middle" font-size="10.5" font-weight="700" fill="#B45309">Star Phase Shift</text>
    </svg>
    """

    # ── Mode (c): Capacity Plateau (GLM-Flash) ────────────────────────────────
    mode_c_svg = f"""
    <svg width="622" height="290" viewBox="0 0 622 290">
      <!-- Left Zone: Thriving N=64 Core -->
      <rect x="14" y="22" width="206" height="244" rx="14" fill="#FFFFFF" stroke="#52A98A" stroke-width="1.6"/>
      <rect x="26" y="32" width="130" height="22" rx="11" fill="#1E7D63"/>
      <text x="91" y="47" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">N = 64 Sweet Spot</text>
      <!-- Connected cohesive cluster -->
      <line x1="68" y1="108" x2="152" y2="108" stroke="#1E7D63" stroke-width="2.2"/>
      <line x1="68" y1="108" x2="110" y2="176" stroke="#1E7D63" stroke-width="2.2"/>
      <line x1="152" y1="108" x2="110" y2="176" stroke="#1E7D63" stroke-width="2.2"/>
      <line x1="68" y1="108" x2="68" y2="196" stroke="#1E7D63" stroke-width="1.8"/>
      <line x1="152" y1="108" x2="158" y2="196" stroke="#1E7D63" stroke-width="1.8"/>
      {bot_svg("b-relieved", 68, 108, 62, -4)}
      {bot_svg("b-speaking", 152, 108, 62, 4)}
      {bot_svg("b-focused", 112, 178, 64, 0)}
      <text x="117" y="238" text-anchor="middle" font-size="11.5" font-weight="800" fill="#14533E">73% Connected</text>
      <text x="117" y="255" text-anchor="middle" font-size="10.5" font-weight="600" fill="#2E7A61">229 files · 5× gain</text>

      <!-- Ceiling Barrier Wall -->
      <line x1="238" y1="22" x2="238" y2="266" stroke="#D97706" stroke-width="3" stroke-dasharray="7 5"/>
      <rect x="208" y="130" width="60" height="28" rx="8" fill="#FEF3C7" stroke="#D97706" stroke-width="1.3"/>
      <text x="238" y="148" text-anchor="middle" font-size="10.5" font-weight="800" fill="#92400E">CAP</text>

      <!-- Right Zone: N=128 Disconnected Spillover -->
      <rect x="256" y="22" width="192" height="244" rx="14" fill="#F8FAFC" stroke="#CBD5E1" stroke-width="1.4" stroke-dasharray="4 3"/>
      <rect x="268" y="32" width="136" height="22" rx="11" fill="#64748B"/>
      <text x="336" y="47" text-anchor="middle" font-size="10.8" font-weight="700" fill="#FFFFFF">N = 128 Spillover</text>
      <!-- Isolated unconnected robots -->
      {bot_svg("b-squinting", 304, 104, 56, -6, 0.72)}
      {bot_svg("b-confused", 394, 112, 56, 8, 0.72)}
      {bot_svg("b-squinting", 302, 186, 56, 5, 0.65)}
      {bot_svg("b-confused", 392, 190, 56, -7, 0.65)}
      <text x="352" y="238" text-anchor="middle" font-size="11.5" font-weight="800" fill="#475569">9% Connected ↓</text>
      <text x="352" y="255" text-anchor="middle" font-size="10.5" font-weight="600" fill="#64748B">0 #ch · flat output</text>

      <!-- Right Output Card: Flat 229 = 229 -->
      <rect x="462" y="24" width="146" height="242" rx="14" fill="#FFFFFF" stroke="#85BFA9" stroke-width="1.6"/>
      <text x="535" y="48" text-anchor="middle" font-size="12" font-weight="800" fill="#14533E">Flat Ceiling</text>
      <rect x="480" y="72" width="110" height="44" rx="8" fill="#ECFDF5" stroke="#1E7D63" stroke-width="1.3"/>
      <text x="535" y="92" text-anchor="middle" font-size="11" font-weight="700" fill="#14533E">N = 64</text>
      <text x="535" y="109" text-anchor="middle" font-size="11.5" font-weight="800" fill="#0F172A">229 Files</text>
      <text x="535" y="137" text-anchor="middle" font-size="16" font-weight="800" fill="#64748B">=</text>
      <rect x="480" y="148" width="110" height="44" rx="8" fill="#F1F5F9" stroke="#94A3B8" stroke-width="1.3"/>
      <text x="535" y="168" text-anchor="middle" font-size="11" font-weight="700" fill="#475569">N = 128</text>
      <text x="535" y="185" text-anchor="middle" font-size="11.5" font-weight="800" fill="#334155">229 Files</text>

      <rect x="476" y="206" width="118" height="46" rx="9" fill="#FFFBEB" stroke="#E5B96B" stroke-width="1.2"/>
      <text x="535" y="226" text-anchor="middle" font-size="11" font-weight="800" fill="#92400E">1.00× Gain</text>
      <text x="535" y="243" text-anchor="middle" font-size="10.2" font-weight="600" fill="#784B0D">Per-agent halved</text>
    </svg>
    """

    # ── Mode (d): Bureaucratic Collapse (Nemotron) ────────────────────────────
    # Tangled dense red/slate chatter web around worried/confused robots
    chaos_pts = [(76, 86), (176, 72), (280, 82), (376, 94), (92, 198), (196, 212), (308, 206), (390, 186), (228, 142)]
    tangle = []
    for i in range(len(chaos_pts)):
        for j in range(i + 1, len(chaos_pts)):
            if (i + j) % 2 == 0 or abs(i - j) <= 2:
                x1, y1 = chaos_pts[i]
                x2, y2 = chaos_pts[j]
                col = "#DC2626" if (i * j) % 3 == 0 else "#94A3B8"
                tangle.append(f'<line x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}" stroke="{col}" stroke-width="1.45" opacity="0.48"/>')

    mode_d_svg = f"""
    <svg width="622" height="290" viewBox="0 0 622 290">
      <!-- Chaotic chatter web -->
      <rect x="14" y="22" width="434" height="244" rx="14" fill="#FFFFFF" stroke="#F1B8C2" stroke-width="1.5"/>
      {''.join(tangle)}

      <!-- Confused & worried robot heads drowned in chatter -->
      {bot_svg("d-worried", 76, 88, 60, -8)}
      {bot_svg("d-confused", 178, 74, 58, 9)}
      {bot_svg("d-worried", 282, 84, 60, -6)}
      {bot_svg("d-confused", 378, 96, 56, 7)}
      {bot_svg("d-confused", 94, 200, 58, 8)}
      {bot_svg("d-worried", 204, 212, 60, -9)}
      {bot_svg("d-confused", 322, 204, 58, 6)}
      {bot_svg("d-worried", 228, 144, 66, -4)}

      <!-- Overlapping noise speech bubbles (positioned cleanly without occluding robot eyes) -->
      <rect x="26" y="132" width="76" height="22" rx="8" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.2"/>
      <text x="64" y="147" text-anchor="middle" font-size="10.2" font-weight="700" fill="#991B1B">“Status?”</text>
      <rect x="336" y="134" width="96" height="22" rx="8" fill="#FEF2F2" stroke="#DC2626" stroke-width="1.2"/>
      <text x="384" y="149" text-anchor="middle" font-size="10.2" font-weight="700" fill="#991B1B">“Sync #ch7!”</text>
      <rect x="184" y="29" width="94" height="21" rx="10.5" fill="#FFF1F2" stroke="#E11D48" stroke-width="1.2"/>
      <text x="231" y="43" text-anchor="middle" font-size="10.2" font-weight="800" fill="#9F1239">1,286 pairs</text>

      <!-- Bottom status bar -->
      <rect x="118" y="236" width="226" height="22" rx="11" fill="#FEE2E2" stroke="#FCA5A5" stroke-width="1"/>
      <text x="231" y="251" text-anchor="middle" font-size="10.5" font-weight="800" fill="#991B1B">93% Channel Chatter · Gridlock</text>

      <!-- Right Side: Nearly Empty Output Tray -->
      <rect x="462" y="24" width="146" height="242" rx="14" fill="#FFFFFF" stroke="#E598A4" stroke-width="1.6"/>
      <text x="535" y="48" text-anchor="middle" font-size="12" font-weight="800" fill="#881337">/project Output</text>

      <!-- Mostly empty tray visualization -->
      <rect x="480" y="66" width="110" height="114" rx="8" fill="#FAFAFA" stroke="#CBD5E1" stroke-width="1.2" stroke-dasharray="4 3"/>
      <text x="535" y="106" text-anchor="middle" font-size="11" font-weight="600" fill="#94A3B8">(mostly empty)</text>
      <rect x="492" y="146" width="86" height="24" rx="5" fill="#FFE4E6" stroke="#E11D48" stroke-width="1.1"/>
      <text x="535" y="162" text-anchor="middle" font-size="10.5" font-weight="800" fill="#9F1239">29 Files (0.23/ag)</text>

      <rect x="476" y="194" width="118" height="58" rx="9" fill="#FEF2F2" stroke="#F87171" stroke-width="1.3"/>
      <text x="535" y="216" text-anchor="middle" font-size="11.5" font-weight="800" fill="#991B1B">0.49× Collapse</text>
      <text x="535" y="236" text-anchor="middle" font-size="10.2" font-weight="700" fill="#B91C1C">Quality −12% ↓</text>
    </svg>
    """

    body = f"""
    <div style="display:grid;grid-template-columns:1fr 1fr;grid-template-rows:1fr 1fr;gap:16px;padding:14px 16px;height:100%;">
      <!-- Card (a) -->
      <div class="card" style="background:#F2F6FB;border-color:#93B5DC;padding:12px 16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
          <div class="panel-hdr" style="color:#163D73;">
            <span class="badge-num" style="background:#1E5AA8;">a</span>
            <span>Decentralized Federation</span>
          </div>
          <span class="pill" style="background:#DBEAFE;color:#1E40AF;border:1px solid #93C5FD;">DeepSeek-V4.1-Flash · N = 128</span>
        </div>
        {mode_a_svg}
      </div>

      <!-- Card (b) -->
      <div class="card" style="background:#FBF7EE;border-color:#DAB878;padding:12px 16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
          <div class="panel-hdr" style="color:#6B4208;">
            <span class="badge-num" style="background:#B47B2B;">b</span>
            <span>Centralized Star Hub</span>
          </div>
          <span class="pill" style="background:#FEF3C7;color:#92400E;border:1px solid #FCD34D;">Kimi-K3.1-Pro · N = 128</span>
        </div>
        {mode_b_svg}
      </div>

      <!-- Card (c) -->
      <div class="card" style="background:#F0F8F4;border-color:#8EC4AF;padding:12px 16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
          <div class="panel-hdr" style="color:#114B38;">
            <span class="badge-num" style="background:#1E7D63;">c</span>
            <span>Capacity Plateau</span>
          </div>
          <span class="pill" style="background:#DCFCE7;color:#166534;border:1px solid #86EFAC;">GLM-5.3-Flash · N = 64 → 128</span>
        </div>
        {mode_c_svg}
      </div>

      <!-- Card (d) -->
      <div class="card" style="background:#FDF3F4;border-color:#E5A1AC;padding:12px 16px;">
        <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;">
          <div class="panel-hdr" style="color:#881337;">
            <span class="badge-num" style="background:#A0374C;">d</span>
            <span>Bureaucratic Collapse (Brooks’s Law)</span>
          </div>
          <span class="pill" style="background:#FFE4E6;color:#9F1239;border:1px solid #FDA4AF;">Nemotron-3-Ultra · N = 128</span>
        </div>
        {mode_d_svg}
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


def _render_chrome(html_path: Path, png_path: Path, pdf_path: Path, width: int, height: int) -> None:
    """Render HTML+SVG to crisp 3x retina PNG and exact-size ICML vector PDF via headless Chrome."""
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
        raise FileNotFoundError(f"Missing SwarmHarm robot sprite sheet at {out_dir / 'assets/finding-agents.svg'}")

    specs = [
        ("fig1_framework", build_fig1_html()),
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
