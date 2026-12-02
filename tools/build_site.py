"""Build the project site (site/) from web/ templates, FEATURES.md and the git history.

Run by .github/workflows/pages.yml on every push, so the site stays current by itself.
"""
import html
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB, OUT = ROOT / "web", ROOT / "site"


def md_inline(text: str) -> str:
    t = html.escape(text)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"`(.+?)`", r"<code>\1</code>", t)
    return re.sub(r"\[(.+?)\]\((https?://[^)]+)\)", r'<a href="\2">\1</a>', t)


def parse_features():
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


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout


def item(done, text, subs):
    sub = "".join(f"<li>{md_inline(s)}</li>" for s in subs)
    sub = f"<ul>{sub}</ul>" if sub else ""
    return f'<li class="{"done" if done else "todo"}"><span class="dot"></span><div>{md_inline(text)}{sub}</div></li>'


def headline(text: str) -> str:
    """First clause of a roadmap item, for the short 'next up' list."""
    t = re.sub(r"^\*\*[A-Z ]+:\s*", "", text)          # drop labels like "**TOP PRIORITY: "
    t = re.sub(r"\*\*|`", "", t)
    t = re.split(r"(?<=[.:])\s", t, maxsplit=1)[0].rstrip(".:")
    t = t[:1].upper() + t[1:]
    return html.escape(t if len(t) <= 110 else t[:107].rsplit(" ", 1)[0] + "...")


def build():
    sections = parse_features()
    done = [i for items in sections.values() for i in items if i[0]]
    someday = [i for i in sections.pop("Someday", []) if not i[0]]
    todo = {n: [i for i in items if not i[0]] for n, items in sections.items()}
    n_todo = sum(len(v) for v in todo.values())
    total = len(done) + n_todo
    log = [l.split("\t", 1) for l in git("log", "-60", "--date=short", "--format=%ad\t%s").splitlines() if "\t" in l]
    values = {
        "{{PCT}}": str(round(100 * len(done) / total) if total else 0),
        "{{DONE}}": str(len(done)),
        "{{TODO}}": str(n_todo),
        "{{COMMITS}}": git("rev-list", "--count", "HEAD").strip() or "0",
        "{{NEXT}}": "".join(f"<li><strong>Next:</strong> {headline(t)}</li>"
                            for t in [i[1] for i in todo.get("App", [])][:4]),
        "{{ROADMAP}}": "".join(f'<div class="group"><h3>{html.escape(n)}</h3><ul class="items">'
                               f'{"".join(item(*i) for i in items)}</ul></div>'
                               for n, items in todo.items() if items)
                       + (f'<div class="group"><h3>Someday</h3><ul class="items">'
                          f'{"".join(item(*i) for i in someday)}</ul></div>' if someday else ""),
        "{{SHIPPED}}": "".join(item(*i) for i in reversed(done)),
        "{{LOG}}": "".join(f"<li><time>{d}</time><span>{html.escape(s)}</span></li>" for d, s in log),
        "{{VERSION}}": (ROOT / "VERSION").read_text().strip(),
        "{{UPDATED}}": datetime.now(timezone.utc).strftime("%B %d, %Y").replace(" 0", " "),
    }
    if OUT.exists():
        shutil.rmtree(OUT)
    shutil.copytree(WEB, OUT)
    for page in ("index.html", "roadmap.html"):
        p = OUT / page
        s = p.read_text(encoding="utf-8")
        for k, v in values.items():
            s = s.replace(k, v)
        p.write_text(s, encoding="utf-8")
    shutil.copy(ROOT / "ios/MonoListen/Assets.xcassets/AppIcon.appiconset/icon-1024.png", OUT / "icon.png")
    (OUT / ".nojekyll").write_text("")
    print(f"site/: {len(done)} shipped, {n_todo} planned")


if __name__ == "__main__":
    build()
