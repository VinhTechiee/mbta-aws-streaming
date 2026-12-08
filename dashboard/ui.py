"""Colors and CSS for the dashboard (dark theme, see .streamlit/config.toml)."""

ACCENT = "#338ced"  # normal marks: one series, one hue
HIGHLIGHT = "#e76624"  # the thing the text is talking about
CONTEXT = "#6b7a90"  # everything else, in gray
MUTED = "#9fb7d9"
HALO = [231, 102, 36]  # ring around bunched pairs on the map
STATUS_COLOR = {"action": "#ff5c5c", "watch": "#f0a030", "good": "#2fbf71", "unknown": "#8aa0bd"}
TOOLTIP_STYLE = {"backgroundColor": "#0f1b2d", "color": "#e6edf7", "fontSize": "12px"}


def rgb(c) -> str:
    return f"rgb({c[0]},{c[1]},{c[2]})"


CSS = """
<style>
.hero{background:linear-gradient(120deg,#2a0f0f 0%,#4a1f12 45%,#11284a 100%);border:1px solid #5a2e1e;
  border-radius:18px;padding:18px 24px;margin:4px 0 12px}
.hero.ok{background:linear-gradient(120deg,#0d2a1c 0%,#11402a 50%,#11284a 100%);border-color:#1f5a3a}
.hero .k{font-size:.74rem;letter-spacing:.12em;color:#ffb38a;font-weight:700;margin-left:10px}
.hero.ok .k{color:#7fe0a8}
.hero h2{font-size:1.9rem;line-height:1.2;margin:8px 0 6px;color:#fff;padding:0}
.hero .s{color:#d5dfee;font-size:.95rem}
.live{display:inline-flex;align-items:center;gap:8px;background:rgba(230,57,70,.16);color:#ff7070;font-weight:700;
  letter-spacing:.1em;padding:3px 11px;border-radius:999px;font-size:.72rem}
.dot{width:9px;height:9px;border-radius:50%;background:#ff4d4d;animation:pulse 1.6s infinite}
@keyframes pulse{0%{box-shadow:0 0 0 0 rgba(255,77,77,.75)}70%{box-shadow:0 0 0 11px rgba(255,77,77,0)}
  100%{box-shadow:0 0 0 0 rgba(255,77,77,0)}}
.live.off{background:rgba(255,193,7,.16);color:#ffc857}
.live.off .dot{background:#ffc857;animation:none}
.act{border:1px solid rgba(255,255,255,.12);border-left:6px solid var(--c);border-radius:12px;padding:14px 16px;
  background:rgba(255,255,255,.035);height:100%}
.act .n{font-size:2.1rem;font-weight:800;color:var(--c);line-height:1}
.act .t{font-size:1.05rem;font-weight:700;color:#fff;margin:6px 0 4px}
.act .d{font-size:.9rem;color:#cfdcf0}
.act .i{margin-top:8px;font-size:.88rem;color:#fff;background:rgba(255,255,255,.06);border-radius:8px;padding:6px 9px}
.ev{border-left:4px solid var(--c);background:rgba(255,255,255,.045);border-radius:8px;padding:6px 10px;margin:0 4px 6px 0;
  font-size:.86rem;color:#e6edf7}
.ev.new{animation:slidein .6s ease-out;background:rgba(51,140,237,.13)}
.ev .t{color:#8aa0bd;font-family:ui-monospace,monospace;font-size:.74rem;margin-right:6px}
@keyframes slidein{from{opacity:0;transform:translateX(-10px)}to{opacity:1;transform:none}}
.legend{display:flex;gap:14px;flex-wrap:wrap;font-size:.8rem;color:#c9d6e8;margin:2px 0 4px}
.legend span::before{content:"";display:inline-block;width:10px;height:10px;border-radius:50%;background:var(--c);
  margin-right:5px;vertical-align:-1px}
.story{border:1px solid rgba(255,255,255,.1);border-radius:14px;padding:14px 18px;margin:0 0 12px;background:rgba(255,255,255,.025)}
.story .lead{font-size:1.02rem;color:#e6edf7;margin:0 0 10px}
.story .steps{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}
.story .steps div{background:rgba(51,140,237,.09);border-radius:10px;padding:8px 12px}
.story .steps b{display:block;color:#fff;font-size:.92rem;margin-bottom:2px}
.story .steps span{font-size:.82rem;color:#b9c8dc}
.story .note{font-size:.82rem;color:#8aa0bd;margin:10px 0 0}
@media (max-width:900px){.story .steps{grid-template-columns:1fr 1fr}}
</style>
"""


def story(lead: str, steps: list[tuple[str, str]], note: str = "") -> str:
    """The intro box at the top of a page: one sentence, then the questions the page answers, in page order."""
    cards = "".join(f"<div><b>{i} · {title}</b><span>{text}</span></div>" for i, (title, text) in enumerate(steps, 1))
    return f'<div class="story"><p class="lead">{lead}</p><div class="steps">{cards}</div>' + (f'<p class="note">{note}</p>' if note else "") + "</div>"
