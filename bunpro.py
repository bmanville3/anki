import re
from bs4 import BeautifulSoup, NavigableString, Tag
from playwright.sync_api import sync_playwright

lines = []
with open('./url.txt') as f:
    lines = f.readlines()

lines = [l for l in lines if len(l) > 0]

if len(lines) != 1:
    raise ValueError(f"Either no lines or too many lines found: {lines}")

URL = lines[0]
if not URL.startswith("https://bunpro.jp/grammar_points/"):
    raise ValueError(f"Can only examine bunpro grammar urls (https://bunpro.jp/grammar_points/). Got {URL}")

BOLD_CLASSES = {"bp-strong", "text-primary-accent"}
HL_OPEN = '<span style="background-color: rgb(240, 240, 240); color: rgb(199, 74, 74);">'
HL_CLOSE = "</span>"
SKIP_TAGS = {"button", "svg", "script", "style", "rp", "rt"}


def inline(node):
    """Convert a node to text, keeping only <ruby> and <b>."""
    if isinstance(node, NavigableString):
        return str(node)
    if not isinstance(node, Tag) or node.name in SKIP_TAGS:
        return ""

    if node.name == "ruby":
        rt = node.find("rt")
        base = "".join(inline(c) for c in node.children)
        if rt:
            return f"<ruby>{base}<rt>{rt.get_text(strip=True)}</rt></ruby>"
        return base

    inner = "".join(inline(c) for c in node.children)
    if not inner.strip():
        return inner
    if node.name in ("b", "strong") or BOLD_CLASSES & set(node.get("class", [])):
        if inner.startswith(HL_OPEN):      # avoid double-wrapping nested highlights
            return inner
        return f"{HL_OPEN}<b>{inner}</b>{HL_CLOSE}"
    return inner


def clean(html):
    html = re.sub(r"\s+", " ", html).strip()
    html = html.replace("</b>" + HL_CLOSE + HL_OPEN + "<b>", "")  # merge adjacent highlighted runs
    html = re.sub(r"<b><b>(.*?)</b></b>", r"<b>\1</b>", html)
    return html


def parse_about(html):
    soup = BeautifulSoup(html, "html.parser")
    about = soup.select_one("section:has(#about) .bp-writeup-body")
    if not about:
        raise RuntimeError("Could not find the About section")

    blocks = []
    for child in about.children:
        if not isinstance(child, Tag):
            continue
        if child.name == "p":
            text = clean(inline(child))
            if text:
                blocks.append(text)
        elif child.name == "ul":
            for li in child.find_all("li", recursive=False):
                lines = [clean(inline(p)) for p in li.find_all("p")]
                lines = [l for l in lines if l]
                if lines:
                    blocks.append("\n".join(lines))
    return blocks


with sync_playwright() as p:
    browser = p.chromium.launch()
    page = browser.new_page()
    page.goto(URL, wait_until="domcontentloaded")
    # wait until the example sentences have actually rendered
    page.wait_for_selector("li[data-study-question]", timeout=30000)
    html = page.content()
    browser.close()

blocks = parse_about(html)
plain = "\n\n".join(blocks)

with open("about.txt", "w", encoding="utf-8") as f:
    f.write(plain)
with open("about_anki.html", "w", encoding="utf-8") as f:
    f.write(plain.replace("\n", "<br>"))

print(f"Extracted {len(blocks)} blocks")
