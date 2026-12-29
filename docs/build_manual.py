#!/usr/bin/env python3
"""Build a manual's PDF from its Markdown file (the PDF is written next to it).

    uv run --with weasyprint==69.0 --with markdown --with pymdown-extensions docs/build_manual.py docs/manual-getting-started/getting-started.md
"""
import pathlib
import re
import sys

import markdown
from weasyprint import HTML

CSS = """
@page { size: A4; margin: 20mm 18mm; @bottom-center { content: counter(page); font-size: 8pt; color: #888; } }
body { font-family: "DejaVu Sans", sans-serif; font-size: 9.5pt; line-height: 1.5; color: #222; }
h1, h2, h3 { color: #1a5f7a; break-after: avoid; }
h1 { font-size: 20pt; }
h2 { font-size: 14pt; margin-top: 1.4em; padding-bottom: 3px; border-bottom: 1px solid #ccd; }
h3 { font-size: 11pt; color: #222; margin-top: 1.2em; }
a { color: #1a5f7a; }
blockquote { margin: 1em 0; padding: 0.4em 1em; background: #f2f6f9; border-left: 3px solid #1a5f7a; break-inside: avoid; }
table { border-collapse: collapse; width: 100%; margin: 1em 0; font-size: 8.5pt; break-inside: avoid; }
th, td { border: 1px solid #99a; padding: 5px 7px; text-align: left; vertical-align: top; }
th { background: #e6edf2; }
code { font-family: "DejaVu Sans Mono", monospace; font-size: 8.5pt; background: #f2f4f6; padding: 0 2px; }
pre { background: #f2f4f6; padding: 8px 10px; break-inside: avoid; white-space: pre-wrap; }
pre code { padding: 0; }
.figrow { display: flex; gap: 8px; justify-content: center; margin: 1em 0; break-inside: avoid; }
figure { margin: 0; flex: 1; text-align: center; }
.figrow.single figure { flex: 0 1 55%; }
figure img { max-width: 100%; max-height: 70mm; }
figcaption { font-size: 7.5pt; color: #555; margin-top: 3px; }
ul.checklist { list-style: none; padding-left: 1em; }
"""


def figures(match):
    images = re.findall(r'<img alt="([^"]*)" src="([^"]*)"\s*/?>', match.group(0))
    cells = "".join(f'<figure><img src="{src}"><figcaption>{alt}</figcaption></figure>' for alt, src in images)
    return f'<div class="figrow{" single" if len(images) == 1 else ""}">{cells}</div>'


def build(md_path):
    md_path = pathlib.Path(md_path).resolve()
    text = md_path.read_text()
    text = re.sub(r"^(\s*)- \[ \] ", r"\1- ☐ ", text, flags=re.M)
    body = markdown.markdown(text, extensions=["tables", "pymdownx.superfences", "sane_lists"])
    body = re.sub(r"<p>(\s*<img [^>]*>\s*)+</p>", figures, body)
    body = re.sub(r"<ul>(\s*<li>☐)", r'<ul class="checklist">\1', body)
    title = re.search(r"<h1>(.*?)</h1>", body).group(1)
    html = f"<html><head><meta charset='utf-8'><title>{title}</title><style>{CSS}</style></head><body>{body}</body></html>"
    out = md_path.with_suffix(".pdf")
    HTML(string=html, base_url=str(md_path.parent)).write_pdf(out)
    print(out)


if __name__ == "__main__":
    for path in sys.argv[1:]:
        build(path)
