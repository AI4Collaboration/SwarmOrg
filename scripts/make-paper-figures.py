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
# FIGURE 1: SwarmOrg Setting & Core RQ (Pure Visual, Zero Jargon)
# Canvas: 1350 x 470 px  (ICML 6.75 x 2.35 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig1_html() -> tuple[int, int, str]:
    W, H = 1350, 470

    # Scene 1 (Left): One Open Problem + N Identical Unassigned Agents
    scene1_svg = f"""
    <svg width="100%" height="388" viewBox="0 0 330 388">
      <!-- Top: Open Research Problem Card -->
      <rect x="8" y="6" width="314" height="128" rx="14" fill="#FFFFFF" stroke="#D9C293" stroke-width="1.5"/>
      <text x="165" y="29" text-anchor="middle" font-size="13" font-weight="800" fill="#5C3B08">1 Open Research Problem</text>

      <!-- 3 clean visual problem icons side by side -->
      <!-- PDE swirl -->
      <rect x="22" y="42" width="88" height="76" rx="10" fill="#F8FBFE" stroke="#CBD5E1" stroke-width="1.1"/>
      <path d="M48 73 C48 58, 72 55, 76 68 C80 80, 58 88, 54 77 C50 69, 64 64, 67 72" fill="none" stroke="#285F97" stroke-width="2.5" stroke-linecap="round"/>
      <text x="66" y="109" text-anchor="middle" font-size="10.2" font-weight="700" fill="#334155">PDEs</text>

      <!-- Circle packing -->
      <rect x="121" y="42" width="88" height="76" rx="10" fill="#F8FBFE" stroke="#CBD5E1" stroke-width="1.1"/>
      <rect x="147" y="51" width="36" height="36" fill="#FFFFFF" stroke="#334155" stroke-width="1.3"/>
      <circle cx="156" cy="60" r="7.5" fill="#216B56" fill-opacity="0.82" stroke="#14533E" stroke-width="0.9"/>
      <circle cx="173" cy="61" r="8.2" fill="#285F97" fill-opacity="0.82" stroke="#163D73" stroke-width="0.9"/>
      <circle cx="157" cy="77" r="8.0" fill="#285F97" fill-opacity="0.65" stroke="#163D73" stroke-width="0.9"/>
      <circle cx="174" cy="78" r="7.2" fill="#38BDF8" fill-opacity="0.80" stroke="#1E5AA8" stroke-width="0.9"/>
      <text x="165" y="109" text-anchor="middle" font-size="10.2" font-weight="700" fill="#334155">Geometry</text>

      <!-- Combinatorics graph -->
      <rect x="220" y="42" width="88" height="76" rx="10" fill="#F8FBFE" stroke="#CBD5E1" stroke-width="1.1"/>
      <line x1="246" y1="68" x2="282" y2="68" stroke="#A0374C" stroke-width="1.8"/>
      <line x1="246" y1="68" x2="254" y2="90" stroke="#285F97" stroke-width="1.8"/>
      <line x1="282" y1="68" x2="274" y2="90" stroke="#285F97" stroke-width="1.8"/>
      <line x1="254" y1="90" x2="274" y2="90" stroke="#A0374C" stroke-width="1.8"/>
      <line x1="264" y1="55" x2="246" y2="68" stroke="#285F97" stroke-width="1.8"/>
      <line x1="264" y1="55" x2="282" y2="68" stroke="#A0374C" stroke-width="1.8"/>
      <circle cx="264" cy="55" r="3.5" fill="#0F172A"/>
      <circle cx="246" cy="68" r="3.5" fill="#0F172A"/>
      <circle cx="282" cy="68" r="3.5" fill="#0F172A"/>
      <circle cx="254" cy="90" r="3.5" fill="#0F172A"/>
      <circle cx="274" cy="90" r="3.5" fill="#0F172A"/>
      <text x="264" y="109" text-anchor="middle" font-size="10.2" font-weight="700" fill="#334155">Math &amp; CS</text>

      <!-- Plus sign / handout arrow -->
      <line x1="165" y1="136" x2="165" y2="162" stroke="#8C5A12" stroke-width="2.2"/>
      <polygon points="159,159 171,159 165,169" fill="#8C5A12"/>

      <!-- Bottom: N Identical Curious Agents (scaling crowd) -->
      <rect x="8" y="172" width="314" height="208" rx="14" fill="#FFFFFF" stroke="#D9C293" stroke-width="1.5"/>
      <text x="165" y="196" text-anchor="middle" font-size="13" font-weight="800" fill="#0F172A">N Identical Agents</text>
      <text x="165" y="214" text-anchor="middle" font-size="11.5" font-weight="700" fill="#8C5A12">N = 1  →  16  →  64  →  128</text>

      <!-- Growing robot crowd visual -->
      {bot_svg("a-curious", 60, 266, 62, -6)}
      {bot_svg("b-curious", 118, 260, 62, 4)}
      {bot_svg("c-curious", 176, 268, 62, -4)}
      {bot_svg("d-curious", 234, 260, 62, 5)}
      {bot_svg("a-curious", 282, 268, 52, -3, 0.55)}

      <!-- Clear crossed-out org cues pills -->
      <rect x="22" y="324" width="88" height="26" rx="13" fill="#FEF2F2" stroke="#FCA5A5" stroke-width="1.2"/>
      <text x="66" y="341" text-anchor="middle" font-size="10.8" font-weight="700" fill="#991B1B">⊘ No Roles</text>

      <rect x="118" y="324" width="96" height="26" rx="13" fill="#FEF2F2" stroke="#FCA5A5" stroke-width="1.2"/>
      <text x="166" y="341" text-anchor="middle" font-size="10.8" font-weight="700" fill="#991B1B">⊘ No Leader</text>

      <rect x="222" y="324" width="88" height="26" rx="13" fill="#FEF2F2" stroke="#FCA5A5" stroke-width="1.2"/>
      <text x="266" y="341" text-anchor="middle" font-size="10.8" font-weight="700" fill="#991B1B">⊘ No Script</text>

      <text x="165" y="370" text-anchor="middle" font-size="10.5" font-weight="600" fill="#64748B">Same prompt · Fixed 40 turns / agent</text>
    </svg>
    """

    # Scene 2 (Center): Intuitive Shared Lab Environment (Robots + Shared /project + Open Chat)
    scene2_svg = f"""
    <svg width="100%" height="388" viewBox="0 0 510 388">
      <defs>
        <marker id="s2-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#216B56"/>
        </marker>
        <marker id="s2-o" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#B47B2B"/>
        </marker>
      </defs>

      <!-- Top Row: 4 Expressive SwarmHarm Robots working side-by-side -->
      <rect x="8" y="6" width="494" height="148" rx="14" fill="#FFFFFF" stroke="#B8CEE5" stroke-width="1.5"/>
      <text x="24" y="29" font-size="13" font-weight="700" fill="#1E3A5F">Autonomous Peers</text>

      <!-- Speech bubble from R03 -->
      <rect x="246" y="12" width="132" height="24" rx="10" fill="#FFFBEB" stroke="#F59E0B" stroke-width="1.2"/>
      <text x="312" y="28" text-anchor="middle" font-size="10.8" font-weight="700" fill="#92400E">“Who’s on n=32?”</text>

      <!-- 4 crisp robot workstations -->
      <rect x="22" y="46" width="104" height="96" rx="11" fill="#F4F8FD" stroke="#93B5DC" stroke-width="1.2"/>
      {bot_svg("a-focused", 74, 84, 72, -3)}
      <text x="74" y="131" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1E3A5F">R01 · bash</text>

      <rect x="138" y="46" width="104" height="96" rx="11" fill="#F2FBF7" stroke="#85BFA9" stroke-width="1.2"/>
      {bot_svg("b-curious", 190, 84, 72, 3)}
      <text x="190" y="131" text-anchor="middle" font-size="10.8" font-weight="700" fill="#14533E">R02 · bash</text>

      <rect x="254" y="46" width="104" height="96" rx="11" fill="#FEFBF2" stroke="#D9B675" stroke-width="1.2"/>
      {bot_svg("c-speaking", 306, 84, 72, -2)}
      <text x="306" y="131" text-anchor="middle" font-size="10.8" font-weight="700" fill="#784B0D">R03 · msg</text>

      <rect x="386" y="46" width="104" height="96" rx="11" fill="#F8FAFC" stroke="#94A3B8" stroke-width="1.2"/>
      {bot_svg("d-attentive", 438, 84, 72, 3)}
      <text x="438" y="131" text-anchor="middle" font-size="10.8" font-weight="700" fill="#334155">RN · msg</text>

      <text x="372" y="98" text-anchor="middle" font-size="16" font-weight="800" fill="#64748B">···</text>

      <!-- Two clean bidirectional bridges down -->
      <line x1="132" y1="158" x2="132" y2="208" stroke="#216B56" stroke-width="2.6" marker-start="url(#s2-g)" marker-end="url(#s2-g)"/>
      <rect x="142" y="171" width="96" height="22" rx="11" fill="#ECFDF5" stroke="#6EE7B7" stroke-width="1.1"/>
      <text x="190" y="186" text-anchor="middle" font-size="10.8" font-weight="700" fill="#14533E">read / write</text>

      <line x1="378" y1="158" x2="378" y2="208" stroke="#B47B2B" stroke-width="2.6" marker-start="url(#s2-o)" marker-end="url(#s2-o)"/>
      <rect x="274" y="171" width="94" height="22" rx="11" fill="#FFFBEB" stroke="#FCD34D" stroke-width="1.1"/>
      <text x="321" y="186" text-anchor="middle" font-size="10.8" font-weight="700" fill="#8C5A12">send / read</text>

      <!-- Bottom-Left: Shared Lab Table (/project) -->
      <rect x="8" y="214" width="238" height="166" rx="14" fill="#F1F8F5" stroke="#85BFA9" stroke-width="1.6"/>
      <text x="127" y="238" text-anchor="middle" font-size="13.5" font-weight="800" fill="#14533E">Shared /project</text>
      <text x="127" y="256" text-anchor="middle" font-size="11" font-weight="600" fill="#2E7A61">Co-edit code, data &amp; proofs</text>

      <!-- 3 Clean File Icons -->
      <rect x="22" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <path d="M38 294 L48 301 L38 308 M54 308 L68 308" fill="none" stroke="#1E5AA8" stroke-width="2.4" stroke-linecap="round"/>
      <text x="54" y="328" text-anchor="middle" font-size="10" font-weight="700" fill="#1E293B">code</text>

      <rect x="95" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <line x1="108" y1="292" x2="146" y2="292" stroke="#216B56" stroke-width="2.6" stroke-linecap="round"/>
      <line x1="108" y1="302" x2="139" y2="302" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
      <line x1="108" y1="311" x2="144" y2="311" stroke="#94A3B8" stroke-width="2" stroke-linecap="round"/>
      <text x="127" y="328" text-anchor="middle" font-size="10" font-weight="700" fill="#1E293B">notes</text>

      <rect x="168" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#99CBB7" stroke-width="1.2"/>
      <circle cx="200" cy="300" r="11" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.7"/>
      <path d="M195 300 L199 304 L206 296" fill="none" stroke="#15803D" stroke-width="2.3" stroke-linecap="round"/>
      <text x="200" y="328" text-anchor="middle" font-size="10" font-weight="700" fill="#1E293B">checks</text>

      <text x="127" y="364" text-anchor="middle" font-size="10.8" font-weight="600" fill="#334155">Python · C/C++ · Scientific tools</text>

      <!-- Bottom-Right: Open Messaging -->
      <rect x="264" y="214" width="238" height="166" rx="14" fill="#FDF8EE" stroke="#DAB878" stroke-width="1.6"/>
      <text x="383" y="238" text-anchor="middle" font-size="13.5" font-weight="800" fill="#784B0D">Open Messaging</text>
      <text x="383" y="256" text-anchor="middle" font-size="11" font-weight="600" fill="#9A6820">Self-organize communication</text>

      <rect x="278" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.3"/>
      <text x="310" y="303" text-anchor="middle" font-size="14" font-weight="800" fill="#1E5AA8">@all</text>
      <text x="310" y="325" text-anchor="middle" font-size="9.8" font-weight="700" fill="#475569">Public</text>

      <rect x="351" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#6EE7B7" stroke-width="1.3"/>
      <text x="383" y="303" text-anchor="middle" font-size="14" font-weight="800" fill="#15803D">DM</text>
      <text x="383" y="325" text-anchor="middle" font-size="9.8" font-weight="700" fill="#475569">1-to-1</text>

      <rect x="424" y="274" width="64" height="64" rx="9" fill="#FFFFFF" stroke="#C4B5FD" stroke-width="1.3"/>
      <text x="456" y="303" text-anchor="middle" font-size="14" font-weight="800" fill="#6D28D9">#ch</text>
      <text x="456" y="325" text-anchor="middle" font-size="9.8" font-weight="700" fill="#475569">Topics</text>

      <text x="383" y="364" text-anchor="middle" font-size="10.8" font-weight="600" fill="#334155">Create any #channel on the fly</text>
    </svg>
    """

    # Scene 3 (Right): BRING OUT THE CORE RQ VISUALLY!
    scene3_svg = f"""
    <svg width="100%" height="388" viewBox="0 0 388 388">
      <!-- Big Crisp Core RQ Banner -->
      <rect x="8" y="6" width="372" height="82" rx="14" fill="#1E3A5F" stroke="#0F172A" stroke-width="1.4"/>
      <text x="194" y="34" text-anchor="middle" font-size="12.5" font-weight="800" fill="#93C5FD">CORE RESEARCH QUESTION</text>
      <text x="194" y="57" text-anchor="middle" font-size="13.8" font-weight="800" fill="#FFFFFF">How do unscripted LLM swarms</text>
      <text x="194" y="76" text-anchor="middle" font-size="13.8" font-weight="800" fill="#FFFFFF">self-organize as N scales 1 → 128?</text>

      <!-- 3 Intuitive Outcome Mini-Scenes (What emerges?) -->
      <!-- Outcome 1: Coordinated Teams? -->
      <rect x="8" y="102" width="372" height="84" rx="13" fill="#FFFFFF" stroke="#93C5FD" stroke-width="1.5"/>
      <line x1="62" y1="144" x2="116" y2="144" stroke="#1E5AA8" stroke-width="2" stroke-dasharray="4 3"/>
      {bot_svg("a-relieved", 46, 144, 48, -4)}
      {bot_svg("b-focused", 124, 144, 48, 4)}
      <text x="166" y="136" font-size="13.5" font-weight="800" fill="#163D73">Emergent Teams &amp; Niches?</text>
      <text x="166" y="157" font-size="11.2" font-weight="600" fill="#475569">Sub-teams · Relay polish</text>

      <!-- Outcome 2: Emergent Hierarchy? -->
      <rect x="8" y="198" width="372" height="84" rx="13" fill="#FFFFFF" stroke="#FCD34D" stroke-width="1.5"/>
      <line x1="84" y1="240" x2="42" y2="226" stroke="#B47B2B" stroke-width="1.8"/>
      <line x1="84" y1="240" x2="42" y2="254" stroke="#B47B2B" stroke-width="1.8"/>
      <line x1="84" y1="240" x2="126" y2="226" stroke="#B47B2B" stroke-width="1.8"/>
      <line x1="84" y1="240" x2="126" y2="254" stroke="#B47B2B" stroke-width="1.8"/>
      <circle cx="42" cy="226" r="5" fill="#E5B96B"/>
      <circle cx="42" cy="254" r="5" fill="#E5B96B"/>
      <circle cx="126" cy="226" r="5" fill="#E5B96B"/>
      <circle cx="126" cy="254" r="5" fill="#E5B96B"/>
      {bot_svg("c-speaking", 84, 240, 56, 0)}
      <text x="166" y="232" font-size="13.5" font-weight="800" fill="#784B0D">Centralized Hub?</text>
      <text x="166" y="253" font-size="11.2" font-weight="600" fill="#475569">Central hub · Heavy DMs</text>

      <!-- Outcome 3: Coordination Collapse? -->
      <rect x="8" y="294" width="372" height="86" rx="13" fill="#FFFFFF" stroke="#FDA4AF" stroke-width="1.5"/>
      <line x1="42" y1="322" x2="126" y2="352" stroke="#DC2626" stroke-width="1.6" opacity="0.65"/>
      <line x1="42" y1="352" x2="126" y2="322" stroke="#DC2626" stroke-width="1.6" opacity="0.65"/>
      <line x1="46" y1="337" x2="122" y2="337" stroke="#94A3B8" stroke-width="1.6" opacity="0.7"/>
      {bot_svg("d-worried", 56, 338, 48, -6)}
      {bot_svg("d-confused", 112, 338, 48, 7)}
      <text x="166" y="329" font-size="13.5" font-weight="800" fill="#881337">Or Brooks’s Law Collapse?</text>
      <text x="166" y="350" font-size="11.2" font-weight="600" fill="#475569">Chatter gridlock · Quality ↓</text>
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:8px;padding:14px 14px;height:100%;">
      <!-- Step 1: 344 + 512 + 394 + 40 arrows + 32 gaps + 28 pad = 1350px exact -->
      <div class="card" style="width:344px;flex-shrink:0;background:#FBF7EE;border-color:#D8C294;padding:12px;">
        <div class="panel-hdr" style="color:#5C3B08;margin-bottom:6px;">
          <span class="badge-num" style="background:#8C5A12;">1</span>
          <span>Zero-Cue Task &amp; Scale</span>
        </div>
        {scene1_svg}
      </div>

      <!-- Arrow 1 -> 2 -->
      <div style="display:flex;align-items:center;flex-shrink:0;">
        <svg width="20" height="24" viewBox="0 0 20 24"><line x1="1" y1="12" x2="14" y2="12" stroke="#475569" stroke-width="2.6"/><polygon points="12,6 19,12 12,18" fill="#475569"/></svg>
      </div>

      <!-- Step 2: 512px -->
      <div class="card" style="width:512px;flex-shrink:0;background:#F2F6FB;border-color:#A5BFDC;padding:12px;">
        <div class="panel-hdr" style="color:#163D73;margin-bottom:6px;">
          <span class="badge-num" style="background:#1E5AA8;">2</span>
          <span>SwarmOrg Shared Environment</span>
        </div>
        {scene2_svg}
      </div>

      <!-- Arrow 2 -> 3 -->
      <div style="display:flex;align-items:center;flex-shrink:0;">
        <svg width="20" height="24" viewBox="0 0 20 24"><line x1="1" y1="12" x2="14" y2="12" stroke="#1E3A5F" stroke-width="2.6"/><polygon points="12,6 19,12 12,18" fill="#1E3A5F"/></svg>
      </div>

      <!-- Step 3: 394px -->
      <div class="card" style="width:394px;flex-shrink:0;background:#F4F6FA;border-color:#94A3B8;padding:12px;">
        <div class="panel-hdr" style="color:#0F172A;margin-bottom:6px;">
          <span class="badge-num" style="background:#1E3A5F;">?</span>
          <span>What Emerges at Scale?</span>
        </div>
        {scene3_svg}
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
