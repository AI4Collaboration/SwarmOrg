#!/usr/bin/env python3
"""Generate pure-visual ICML two-column figures (exact 6.75 in vector PDF + 3x PNG) in Stargazer pastel-mosaic style with SwarmHarm robot heads."""
from __future__ import annotations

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
/* Stargazer-style borderless soft pastel tile with solid colored header strip */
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
# FIGURE 1: Stargazer-Style RQ-Driven Overview of SwarmOrg
# Canvas: 1350 x 510 px  (ICML 6.75 x 2.55 in)
# ══════════════════════════════════════════════════════════════════════════════
def build_fig1_html() -> tuple[int, int, str]:
    W, H = 1350, 510

    # Left-Top SVG: 10 Open Research Problems (clean visual icons, zero text clutter)
    left_top_svg = """
    <svg width="100%" height="180" viewBox="0 0 340 180">
      <!-- 4 clean domain tiles (2x2) -->
      <rect x="12" y="10" width="152" height="72" rx="10" fill="#FFFFFF"/>
      <path d="M36 46 C36 31, 60 28, 64 41 C68 53, 46 61, 42 50 C38 42, 52 37, 55 45" fill="none" stroke="#3B71CA" stroke-width="2.6" stroke-linecap="round"/>
      <text x="80" y="42" font-size="11.8" font-weight="700" fill="#1E293B">PDEs</text>
      <text x="80" y="59" font-size="10.2" fill="#64748B">Navier–Stokes</text>

      <rect x="176" y="10" width="152" height="72" rx="10" fill="#FFFFFF"/>
      <rect x="190" y="25" width="40" height="40" fill="#F4F8FD" stroke="#334155" stroke-width="1.3"/>
      <circle cx="200" cy="35" r="8.5" fill="#4BA89E" fill-opacity="0.85" stroke="#1F5F5B" stroke-width="0.9"/>
      <circle cx="219" cy="36" r="9.2" fill="#3B71CA" fill-opacity="0.85" stroke="#1E40AF" stroke-width="0.9"/>
      <circle cx="201" cy="54" r="9.0" fill="#3B71CA" fill-opacity="0.65" stroke="#1E40AF" stroke-width="0.9"/>
      <circle cx="220" cy="55" r="8.2" fill="#60A5FA" fill-opacity="0.82" stroke="#1E5AA8" stroke-width="0.9"/>
      <text x="242" y="42" font-size="11.8" font-weight="700" fill="#1E293B">Geometry</text>
      <text x="242" y="59" font-size="10.2" fill="#64748B">Circle Packing</text>

      <rect x="12" y="92" width="152" height="72" rx="10" fill="#FFFFFF"/>
      <line x1="30" y1="124" x2="62" y2="124" stroke="#DC5A63" stroke-width="1.8"/>
      <line x1="30" y1="124" x2="37" y2="146" stroke="#3B71CA" stroke-width="1.8"/>
      <line x1="62" y1="124" x2="55" y2="146" stroke="#3B71CA" stroke-width="1.8"/>
      <line x1="37" y1="146" x2="55" y2="146" stroke="#DC5A63" stroke-width="1.8"/>
      <line x1="46" y1="112" x2="30" y2="124" stroke="#3B71CA" stroke-width="1.8"/>
      <line x1="46" y1="112" x2="62" y2="124" stroke="#DC5A63" stroke-width="1.8"/>
      <circle cx="46" cy="112" r="3.4" fill="#0F172A"/>
      <circle cx="30" cy="124" r="3.4" fill="#0F172A"/>
      <circle cx="62" cy="124" r="3.4" fill="#0F172A"/>
      <circle cx="37" cy="146" r="3.4" fill="#0F172A"/>
      <circle cx="55" cy="146" r="3.4" fill="#0F172A"/>
      <text x="76" y="124" font-size="11.8" font-weight="700" fill="#1E293B">Combinat.</text>
      <text x="76" y="141" font-size="10.2" fill="#64748B">Ramsey · Cap</text>

      <rect x="176" y="92" width="152" height="72" rx="10" fill="#FFFFFF"/>
      <polygon points="196,120 211,111 226,120 211,129" fill="#DBEAFE" stroke="#3B71CA" stroke-width="1.4"/>
      <polygon points="196,120 211,129 211,146 196,137" fill="#BFDBFE" stroke="#3B71CA" stroke-width="1.4"/>
      <polygon points="226,120 211,129 211,146 226,137" fill="#93C5FD" stroke="#3B71CA" stroke-width="1.4"/>
      <text x="238" y="124" font-size="11.8" font-weight="700" fill="#1E293B">Algebra/NT</text>
      <text x="238" y="141" font-size="10.2" fill="#64748B">Tensor · Collatz</text>
    </svg>
    """

    # Left-Bottom SVG: Unassigned Swarm Crowd (N=1 -> 128, No Roles / No Leader)
    left_bot_svg = f"""
    <svg width="100%" height="218" viewBox="0 0 340 218">
      <!-- Playful speech bubble -->
      <rect x="26" y="10" width="288" height="32" rx="14" fill="#FFFFFF"/>
      <polygon points="164,42 176,42 168,51" fill="#FFFFFF"/>
      <text x="170" y="30" text-anchor="middle" font-size="11.6" font-weight="700" fill="#134E4A">“128 of us, same hard problem, no boss?!”</text>

      <!-- Curious SwarmHarm robot crowd -->
      {bot_svg("a-curious", 58, 96, 68, -6)}
      {bot_svg("b-curious", 118, 90, 68, 4)}
      {bot_svg("c-curious", 178, 98, 68, -4)}
      {bot_svg("d-curious", 238, 90, 68, 5)}
      {bot_svg("a-curious", 290, 98, 56, -3, 0.6)}

      <!-- Scale pills -->
      <rect x="18" y="140" width="304" height="30" rx="15" fill="#FFFFFF"/>
      <text x="170" y="159" text-anchor="middle" font-size="12.2" font-weight="800" fill="#0F172A">N  =  1  →  16  →  64  →  128  agents</text>

      <!-- Zero cues badges -->
      <rect x="22" y="180" width="90" height="26" rx="13" fill="#FEE2E2"/>
      <text x="67" y="197" text-anchor="middle" font-size="11" font-weight="700" fill="#991B1B">⊘ No Roles</text>
      <rect x="122" y="180" width="96" height="26" rx="13" fill="#FEE2E2"/>
      <text x="170" y="197" text-anchor="middle" font-size="11" font-weight="700" fill="#991B1B">⊘ No Leader</text>
      <rect x="228" y="180" width="90" height="26" rx="13" fill="#FEE2E2"/>
      <text x="273" y="197" text-anchor="middle" font-size="11" font-weight="700" fill="#991B1B">⊘ No Script</text>
    </svg>
    """

    # Center Hero SVG: Living Swarm Lab (Robots collaborating around Shared /project + Open Chat!)
    center_svg = f"""
    <svg width="100%" height="444" viewBox="0 0 546 444">
      <defs>
        <marker id="sg-b" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#4E7FD9"/>
        </marker>
        <marker id="sg-g" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#3C9A8E"/>
        </marker>
        <marker id="sg-o" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse">
          <path d="M0 1 L9 5 L0 9 z" fill="#D29032"/>
        </marker>
      </defs>

      <!-- Comic speech bubbles floating above the living robot lab -->
      <rect x="16" y="14" width="184" height="44" rx="13" fill="#FFFFFF"/>
      <polygon points="88,58 100,58 94,68" fill="#FFFFFF"/>
      <text x="108" y="33" text-anchor="middle" font-size="11.2" font-weight="700" fill="#1E3A5F">“Polishing R61’s solution</text>
      <text x="108" y="49" text-anchor="middle" font-size="11.2" font-weight="700" fill="#1E3A5F">in /project right now!”</text>

      <rect x="216" y="14" width="174" height="44" rx="13" fill="#FFFBEB"/>
      <polygon points="292,58 304,58 298,68" fill="#FFFBEB"/>
      <text x="303" y="33" text-anchor="middle" font-size="11.2" font-weight="700" fill="#92400E">“Opening #verification —</text>
      <text x="303" y="49" text-anchor="middle" font-size="11.2" font-weight="700" fill="#92400E">who can cross-check?”</text>

      <rect x="404" y="14" width="128" height="44" rx="13" fill="#F3EFFB"/>
      <polygon points="454,58 466,58 460,68" fill="#F3EFFB"/>
      <text x="468" y="33" text-anchor="middle" font-size="11.2" font-weight="700" fill="#5B21B6">“I’ll take the</text>
      <text x="468" y="49" text-anchor="middle" font-size="11.2" font-weight="700" fill="#5B21B6">theory lane!”</text>

      <!-- Living Swarm Scene Card -->
      <rect x="16" y="72" width="514" height="142" rx="14" fill="#FFFFFF"/>
      <!-- Soft subtle peer connection arcs inside the swarm -->
      <path d="M90 144 Q188 108 286 144" fill="none" stroke="#93C5FD" stroke-width="2" stroke-dasharray="5 4"/>
      <path d="M286 144 Q374 112 462 144" fill="none" stroke="#C4B5FD" stroke-width="2" stroke-dasharray="5 4"/>
      <path d="M188 150 Q286 184 374 150" fill="none" stroke="#6EE7B7" stroke-width="2" stroke-dasharray="5 4"/>

      <!-- 5 Expressive SwarmHarm Robot Heads collaborating -->
      {bot_svg("a-focused", 86, 134, 84, -4)}
      <rect x="52" y="178" width="68" height="22" rx="11" fill="#EFF6FF"/>
      <text x="86" y="193" text-anchor="middle" font-size="11" font-weight="700" fill="#1E40AF">R01</text>

      {bot_svg("b-curious", 188, 138, 82, 4)}
      <rect x="154" y="178" width="68" height="22" rx="11" fill="#ECFDF5"/>
      <text x="188" y="193" text-anchor="middle" font-size="11" font-weight="700" fill="#166534">R02</text>

      {bot_svg("c-speaking", 292, 132, 86, -2)}
      <rect x="258" y="178" width="68" height="22" rx="11" fill="#FEF3C7"/>
      <text x="292" y="193" text-anchor="middle" font-size="11" font-weight="700" fill="#92400E">R03</text>

      {bot_svg("d-attentive", 386, 140, 74, 5)}
      <rect x="358" y="178" width="56" height="22" rx="11" fill="#F1F5F9"/>
      <text x="386" y="193" text-anchor="middle" font-size="11" font-weight="700" fill="#334155">···</text>

      {bot_svg("a-squinting", 470, 134, 82, -5)}
      <rect x="436" y="178" width="68" height="22" rx="11" fill="#F3E8FF"/>
      <text x="470" y="193" text-anchor="middle" font-size="11" font-weight="700" fill="#5B21B6">R128</text>

      <!-- Bidirectional arrows down to the 2 simple shared primitives -->
      <line x1="142" y1="218" x2="142" y2="256" stroke="#3C9A8E" stroke-width="2.6" marker-start="url(#sg-g)" marker-end="url(#sg-g)"/>
      <rect x="154" y="226" width="84" height="22" rx="11" fill="#FFFFFF"/>
      <text x="196" y="241" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1F5F5B">code &amp; edit</text>

      <line x1="404" y1="218" x2="404" y2="256" stroke="#D29032" stroke-width="2.6" marker-start="url(#sg-o)" marker-end="url(#sg-o)"/>
      <rect x="308" y="226" width="84" height="22" rx="11" fill="#FFFFFF"/>
      <text x="350" y="241" text-anchor="middle" font-size="10.8" font-weight="700" fill="#92400E">talk &amp; group</text>

      <!-- Primitive 1 (Bottom-Left): Shared Lab Workspace -->
      <rect x="16" y="262" width="250" height="168" rx="14" fill="#E6F5F2"/>
      <rect x="16" y="262" width="250" height="30" rx="14" fill="#4CA89A"/>
      <rect x="16" y="278" width="250" height="14" fill="#4CA89A"/>
      <text x="141" y="282" text-anchor="middle" font-size="12.5" font-weight="700" fill="#FFFFFF">Shared /project Desk</text>

      <rect x="28" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <path d="M48 330 L58 337 L48 344 M64 344 L78 344" fill="none" stroke="#3B71CA" stroke-width="2.5" stroke-linecap="round"/>
      <text x="63" y="366" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1E293B">Solvers</text>

      <rect x="106" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <line x1="120" y1="328" x2="162" y2="328" stroke="#3C9A8E" stroke-width="2.6" stroke-linecap="round"/>
      <line x1="120" y1="338" x2="154" y2="338" stroke="#94A3B8" stroke-width="2.1" stroke-linecap="round"/>
      <line x1="120" y1="348" x2="159" y2="348" stroke="#94A3B8" stroke-width="2.1" stroke-linecap="round"/>
      <text x="141" y="366" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1E293B">Proofs</text>

      <rect x="184" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <circle cx="219" cy="336" r="12" fill="#DCFCE7" stroke="#16A34A" stroke-width="1.8"/>
      <path d="M214 336 L218 340 L225 332" fill="none" stroke="#15803D" stroke-width="2.4" stroke-linecap="round"/>
      <text x="219" y="366" text-anchor="middle" font-size="10.8" font-weight="700" fill="#1E293B">Audits</text>

      <text x="141" y="408" text-anchor="middle" font-size="11" font-weight="600" fill="#1F5F5B">Full Python / C++ compute · Shared files</text>

      <!-- Primitive 2 (Bottom-Right): Open Messaging -->
      <rect x="280" y="262" width="250" height="168" rx="14" fill="#FDF6E8"/>
      <rect x="280" y="262" width="250" height="30" rx="14" fill="#D6983A"/>
      <rect x="280" y="278" width="250" height="14" fill="#D6983A"/>
      <text x="405" y="282" text-anchor="middle" font-size="12.5" font-weight="700" fill="#FFFFFF">Open Peer Messaging</text>

      <rect x="292" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <text x="327" y="339" text-anchor="middle" font-size="15" font-weight="800" fill="#3B71CA">@all</text>
      <text x="327" y="364" text-anchor="middle" font-size="10.5" font-weight="700" fill="#475569">Public</text>

      <rect x="370" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <text x="405" y="339" text-anchor="middle" font-size="15" font-weight="800" fill="#15803D">DM</text>
      <text x="405" y="364" text-anchor="middle" font-size="10.5" font-weight="700" fill="#475569">Direct</text>

      <rect x="448" y="306" width="70" height="72" rx="10" fill="#FFFFFF"/>
      <text x="483" y="339" text-anchor="middle" font-size="15" font-weight="800" fill="#7C3AED">#ch</text>
      <text x="483" y="364" text-anchor="middle" font-size="10.5" font-weight="700" fill="#475569">Topics</text>

      <text x="405" y="408" text-anchor="middle" font-size="11" font-weight="600" fill="#784B0D">Invent any #channel · Fixed 40 turns</text>
    </svg>
    """

    # Right Column SVG: RQ Outcomes + Stargazer-style contrasting robot reactions!
    right_top_svg = f"""
    <svg width="100%" height="232" viewBox="0 0 400 232">
      <!-- 3 intuitive emergent archetypes preview -->
      <rect x="12" y="10" width="376" height="64" rx="11" fill="#FFFFFF"/>
      <line x1="58" y1="42" x2="106" y2="42" stroke="#3B71CA" stroke-width="2.2" stroke-dasharray="4 3"/>
      {bot_svg("a-relieved", 44, 42, 46, -4)}
      {bot_svg("b-focused", 116, 42, 46, 4)}
      <text x="156" y="36" font-size="12.5" font-weight="800" fill="#1E40AF">Self-Divided Teams?</text>
      <text x="156" y="54" font-size="10.8" font-weight="600" fill="#475569">Topic #channels · Relay polish ✓</text>

      <rect x="12" y="84" width="376" height="64" rx="11" fill="#FFFFFF"/>
      <line x1="80" y1="116" x2="42" y2="104" stroke="#D6983A" stroke-width="1.8"/>
      <line x1="80" y1="116" x2="42" y2="128" stroke="#D6983A" stroke-width="1.8"/>
      <line x1="80" y1="116" x2="118" y2="104" stroke="#D6983A" stroke-width="1.8"/>
      <line x1="80" y1="116" x2="118" y2="128" stroke="#D6983A" stroke-width="1.8"/>
      <circle cx="42" cy="104" r="4.5" fill="#E5B96B"/>
      <circle cx="42" cy="128" r="4.5" fill="#E5B96B"/>
      <circle cx="118" cy="104" r="4.5" fill="#E5B96B"/>
      <circle cx="118" cy="128" r="4.5" fill="#E5B96B"/>
      {bot_svg("c-speaking", 80, 116, 52, 0)}
      <text x="156" y="110" font-size="12.5" font-weight="800" fill="#92400E">Emergent Central Hub?</text>
      <text x="156" y="128" font-size="10.8" font-weight="600" fill="#475569">One coordinator · Heavy DMs</text>

      <rect x="12" y="158" width="376" height="64" rx="11" fill="#FFFFFF"/>
      <line x1="40" y1="176" x2="120" y2="204" stroke="#DE5B63" stroke-width="1.7" opacity="0.7"/>
      <line x1="40" y1="204" x2="120" y2="176" stroke="#DE5B63" stroke-width="1.7" opacity="0.7"/>
      {bot_svg("d-worried", 54, 190, 46, -6)}
      {bot_svg("d-confused", 106, 190, 46, 7)}
      <text x="156" y="184" font-size="12.5" font-weight="800" fill="#991B1B">Or Coordination Collapse?</text>
      <text x="156" y="202" font-size="10.8" font-weight="600" fill="#475569">Chatter gridlock · Quality drops ↓</text>
    </svg>
    """

    # Stargazer-inspired comic contrast panel at bottom-right!
    right_bot_svg = f"""
    <svg width="100%" height="166" viewBox="0 0 400 166">
      <!-- Left joyful federated robot -->
      <rect x="12" y="10" width="182" height="58" rx="12" fill="#FFFFFF"/>
      <polygon points="88,68 100,68 92,78" fill="#FFFFFF"/>
      <text x="103" y="33" text-anchor="middle" font-size="11.2" font-weight="700" fill="#1E40AF">“5 #channels — and we</text>
      <text x="103" y="51" text-anchor="middle" font-size="11.2" font-weight="700" fill="#15803D">beat the record! ✓”</text>
      {bot_svg("a-relieved", 100, 120, 82, -4)}

      <!-- Right overwhelmed Brooks's Law robot -->
      <rect x="206" y="10" width="182" height="58" rx="12" fill="#FFFFFF"/>
      <polygon points="292,68 304,68 298,78" fill="#FFFFFF"/>
      <text x="297" y="33" text-anchor="middle" font-size="11.2" font-weight="700" fill="#991B1B">“1,286 replies... and we</text>
      <text x="297" y="51" text-anchor="middle" font-size="11.2" font-weight="700" fill="#991B1B">barely wrote a file!”</text>
      {bot_svg("d-worried", 298, 120, 82, 5)}
    </svg>
    """

    body = f"""
    <div style="display:flex;align-items:stretch;gap:12px;padding:12px 14px;height:100%;">
      <!-- Left Column: 340px -->
      <div style="width:340px;flex-shrink:0;display:flex;flex-direction:column;gap:12px;">
        <div class="tile" style="background:#EAF1FB;height:216px;">
          <div class="tile-bar" style="background:#5483D6;">What are the swarms tasked with?</div>
          <div class="tile-body">{left_top_svg}</div>
        </div>
        <div class="tile" style="background:#E4F4F2;flex:1;">
          <div class="tile-bar" style="background:#4FAEA4;">What if we assign NO roles or leaders?</div>
          <div class="tile-body">{left_bot_svg}</div>
        </div>
      </div>

      <!-- Center Hero Column: 550px -->
      <div class="tile" style="width:550px;flex-shrink:0;background:#EEF3FC;">
        <div class="tile-bar" style="background:#4A74C4;font-size:13.8px;">What happens when N agents share one open-research lab?</div>
        <div class="tile-body">{center_svg}</div>
      </div>

      <!-- Right Column: 408px -->
      <div style="width:408px;flex-shrink:0;display:flex;flex-direction:column;gap:12px;">
        <div class="tile" style="background:#FDEEEF;height:268px;">
          <div class="tile-bar" style="background:#DF747B;">How do swarms self-organize as N scales?</div>
          <div class="tile-body">{right_top_svg}</div>
        </div>
        <div class="tile" style="background:#F3EFFB;flex:1;">
          <div class="tile-bar" style="background:#8B72C7;">Does scaling N help or hurt?</div>
          <div class="tile-body">{right_bot_svg}</div>
        </div>
      </div>
    </div>
    """
    return W, H, _html_doc(W, H, body)


# ══════════════════════════════════════════════════════════════════════════════
# FIGURE 2: Stargazer-Style RQ-Driven Real Sample Data Point (N=128)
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
# FIGURE 3: Stargazer-Style 2x2 Field Guide of 4 Emergent Modes at N=128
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
