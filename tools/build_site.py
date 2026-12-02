"""Build the project page (site/index.html) from FEATURES.md and the git history.

Run by .github/workflows/pages.yml on every push, so the page stays current by itself.
"""
import html
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def md_inline(text: str) -> str:
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    t = re.sub(r"\[(.+?)\]\((https?://[^)]+)\)", r'<a href="\2">\1</a>', t)
    return t


def parse_features():
    """{section: [(done, text, [subitems])]}, in file order."""
    sections, current = {}, None
    for line in (ROOT / "FEATURES.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
        elif current and re.match(r"^- \[( |x)\] ", line):
            sections[current].append([line[3] == "x", line[6:].strip(), []])
        elif current and sections[current] and re.match(r"^\s+- ", line):
            sections[current][-1][2].append(line.strip()[2:])
    return sections


def commits(n=60):
    out = subprocess.run(["git", "log", f"-{n}", "--date=short", "--format=%ad\t%s"],
                         cwd=ROOT, capture_output=True, text=True).stdout
    return [l.split("\t", 1) for l in out.splitlines() if "\t" in l]


def item_html(done, text, subs):
    sub = "".join(f"<li>{md_inline(s)}</li>" for s in subs)
    sub = f"<ul class=sub>{sub}</ul>" if sub else ""
    return f'<li class="{"done" if done else "todo"}"><span class=box></span><div>{md_inline(text)}{sub}</div></li>'


def build():
    sections = parse_features()
    done = [i for items in sections.values() for i in items if i[0]]
    todo = {name: [i for i in items if not i[0]] for name, items in sections.items()}
    total = len(done) + sum(len(v) for v in todo.values())
    pct = round(100 * len(done) / total) if total else 0

    roadmap = "".join(
        f"<h3>{html.escape(name)}</h3><ul class=items>{''.join(item_html(*i) for i in items)}</ul>"
        for name, items in todo.items() if items)
    shipped = "".join(item_html(*i) for i in reversed(done))
    log = "".join(f"<li><time>{d}</time><span>{html.escape(s)}</span></li>" for d, s in commits())

    page = f"""<!doctype html>
<html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width, initial-scale=1">
<title>Mono-Listen · progress and roadmap</title>
<style>
:root {{ --bg:#fbfbfd; --fg:#1d1d1f; --muted:#6e6e73; --card:#fff; --line:#e5e5ea; --accent:#5b45d6; --coral:#ff7864; }}
@media (prefers-color-scheme: dark) {{ :root {{ --bg:#0f0f14; --fg:#f2f2f7; --muted:#98989f; --card:#1c1c22; --line:#2c2c34; --accent:#9d8cff; }} }}
* {{ box-sizing:border-box }}
body {{ margin:0; font:16px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif; background:var(--bg); color:var(--fg) }}
main {{ max-width:860px; margin:0 auto; padding:56px 22px 80px }}
header {{ display:flex; gap:18px; align-items:center }}
header img {{ width:72px; height:72px; border-radius:16px }}
h1 {{ margin:0; font-size:34px; letter-spacing:-.02em }}
.tag {{ color:var(--muted); margin:2px 0 0 }}
.progress {{ margin:28px 0 8px; height:10px; background:var(--line); border-radius:99px; overflow:hidden }}
.progress div {{ height:100%; width:{pct}%; background:linear-gradient(90deg,var(--accent),var(--coral)) }}
.stats {{ color:var(--muted); font-size:14px }}
h2 {{ margin:44px 0 12px; font-size:22px }}
h3 {{ margin:22px 0 8px; font-size:15px; text-transform:uppercase; letter-spacing:.06em; color:var(--muted) }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:6px 20px }}
ul.items {{ list-style:none; margin:0; padding:0 }}
ul.items > li {{ display:flex; gap:12px; padding:11px 0; border-bottom:1px solid var(--line) }}
ul.items > li:last-child {{ border-bottom:0 }}
.box {{ flex:none; width:18px; height:18px; margin-top:3px; border-radius:6px; border:2px solid var(--muted) }}
.done .box {{ border-color:var(--accent); background:var(--accent) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 16 16'%3E%3Cpath d='M3.5 8.5l3 3 6-7' fill='none' stroke='white' stroke-width='2.2'/%3E%3C/svg%3E") center/12px no-repeat }}
ul.sub {{ margin:6px 0 0; padding-left:18px; color:var(--muted); font-size:14px }}
code {{ font-size:.9em; background:var(--line); padding:1px 5px; border-radius:5px }}
ol.log {{ list-style:none; margin:0; padding:0 }}
ol.log li {{ display:flex; gap:16px; padding:7px 0; border-bottom:1px solid var(--line); font-size:14px }}
ol.log time {{ flex:none; color:var(--muted); font-variant-numeric:tabular-nums }}
a {{ color:var(--accent) }}
footer {{ margin-top:48px; color:var(--muted); font-size:13px }}
</style></head>
<body><main>
<header><img src="icon.png" alt=""><div><h1>Mono-Listen</h1>
<p class=tag>A personal, ad-free podcast and video player. Home server + iPhone app.</p></div></header>
<div class=progress><div></div></div>
<p class=stats>{len(done)} shipped · {total - len(done)} on the roadmap · updated {datetime.now(timezone.utc):%B %-d, %Y}</p>
<h2>Roadmap</h2><div class=card>{roadmap or "<p>Nothing planned right now.</p>"}</div>
<h2>Shipped</h2><div class=card><ul class=items>{shipped}</ul></div>
<h2>Recent changes</h2><div class=card><ol class=log>{log}</ol></div>
<footer>Built automatically from <a href="https://github.com/zmarra/mono-listen/blob/main/FEATURES.md">FEATURES.md</a>
and the commit history · <a href="https://github.com/zmarra/mono-listen">source</a> · personal use only</footer>
</main></body></html>"""
    out = ROOT / "site"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(page, encoding="utf-8")
    icon = ROOT / "ios/MonoListen/Assets.xcassets/AppIcon.appiconset/icon-1024.png"
    if icon.exists():
        (out / "icon.png").write_bytes(icon.read_bytes())
    print(f"site/index.html: {len(done)} shipped, {total - len(done)} planned")


if __name__ == "__main__":
    build()
