"""Minimal dependency-free PDF writer (text documents) + HTML→blocks converter.

Good enough for contracts and executive summaries: A4, Helvetica / Helvetica-Bold,
word-wrapped paragraphs, headings, bullet lists, page numbers.  No third-party packages.

    pdf_bytes = render_pdf("Master Service Agreement", blocks)
    blocks    = html_to_blocks(contract_html)      # [("h1","Title"), ("p","text"), ("li","item")]
"""
import re
from html import unescape
from html.parser import HTMLParser

PAGE_W, PAGE_H = 595.28, 841.89        # A4 in points
MARGIN = 56
STYLES = {                              # style: (font, size, leading, space_after)
    "title": ("F2", 20, 26, 14),
    "h1":    ("F2", 15, 20, 8),
    "h2":    ("F2", 12.5, 17, 6),
    "p":     ("F1", 10.5, 14.5, 7),
    "li":    ("F1", 10.5, 14.5, 3),
    "meta":  ("F1", 9, 12, 2),
}

# Approximate Helvetica advance widths (per 1000 em) — enough for wrapping
_NARROW = set("iljtfI.,:;'!|()[] ")
_WIDE = set("mwMW@%")


def _w(ch: str, size: float, bold: bool) -> float:
    if ch in _NARROW:
        w = 0.28
    elif ch in _WIDE:
        w = 0.83
    elif ch.isupper() or ch.isdigit():
        w = 0.62
    else:
        w = 0.53
    return w * size * (1.07 if bold else 1.0)


def _wrap(text: str, size: float, bold: bool, width: float):
    lines, line, cur = [], [], 0.0
    for word in text.split():
        ww = sum(_w(c, size, bold) for c in word)
        sp = _w(" ", size, bold)
        if line and cur + sp + ww > width:
            lines.append(" ".join(line))
            line, cur = [word], ww
        else:
            cur += (sp if line else 0) + ww
            line.append(word)
    if line:
        lines.append(" ".join(line))
    return lines or [""]


def _esc(s: str) -> str:
    s = s.encode("cp1252", "replace").decode("cp1252")
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_pdf(title: str, blocks, footer: str = "Infratel Nexus 360") -> bytes:
    """blocks: iterable of (style, text) with style in STYLES; ('pb','') forces a page break."""
    width = PAGE_W - 2 * MARGIN
    pages, ops, y = [], [], PAGE_H - MARGIN

    def new_page():
        nonlocal ops, y
        if ops:
            pages.append(ops)
        ops, y = [], PAGE_H - MARGIN

    all_blocks = [("title", title)] + list(blocks)
    for style, text in all_blocks:
        if style == "pb":
            new_page()
            continue
        font, size, lead, after = STYLES.get(style, STYLES["p"])
        bullet = style == "li"
        indent = 14 if bullet else 0
        lines = _wrap(text, size, font == "F2", width - indent)
        for i, ln in enumerate(lines):
            if y - lead < MARGIN + 20:
                new_page()
            x = MARGIN + indent
            if bullet and i == 0:
                ops.append(f"BT /F1 {size} Tf {MARGIN + 3:.1f} {y - size:.1f} Td ({_esc(chr(149))}) Tj ET")
            ops.append(f"BT /{font} {size} Tf {x:.1f} {y - size:.1f} Td ({_esc(ln)}) Tj ET")
            y -= lead
        y -= after
    if ops or not pages:
        pages.append(ops)

    n = len(pages)
    objs = []                                   # 1-indexed object bodies
    def add(body):                              # returns object number
        objs.append(body)
        return len(objs)

    add("<< /Type /Catalog /Pages 2 0 R >>")                 # 1
    add("")                                                   # 2 (filled later)
    add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")       # 3  F1
    add("<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")  # 4  F2
    page_nums = []
    for idx, page_ops in enumerate(pages, 1):
        foot = f"BT /F1 8 Tf {MARGIN} 30 Td ({_esc(footer)}) Tj ET BT /F1 8 Tf {PAGE_W - MARGIN - 40:.1f} 30 Td ({_esc(f'Page {idx} of {n}')}) Tj ET"
        stream = "\n".join(page_ops + [foot])
        content_no = add(f"<< /Length {len(stream.encode('cp1252', 'replace'))} >>\nstream\n{stream}\nendstream")
        page_no = add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {PAGE_W} {PAGE_H}] "
                      f"/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents {content_no} 0 R >>")
        page_nums.append(page_no)
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{p} 0 R' for p in page_nums)}] /Count {n} >>"

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + body.encode("cp1252", "replace") + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R "
            f"/Info << /Title ({_esc(title)}) /Producer (Infratel Nexus 360) >> >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


class _Blocks(HTMLParser):
    TAGS = {"h1": "h1", "h2": "h2", "h3": "h2", "h4": "h2", "p": "p", "li": "li", "td": "p", "th": "h2", "div": "p"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self._style, self._buf = [], None, []

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        if text:
            self.blocks.append((self._style or "p", text))
        self._buf, self._style = [], None

    def handle_starttag(self, tag, attrs):
        if tag in self.TAGS:
            self._flush()
            self._style = self.TAGS[tag]
        elif tag in ("br", "tr"):
            self._flush()

    def handle_endtag(self, tag):
        if tag in self.TAGS:
            self._flush()

    def handle_data(self, data):
        self._buf.append(data)


def html_to_blocks(html: str):
    p = _Blocks()
    p.feed(html or "")
    p._flush()
    return p.blocks


def html_to_text(html: str) -> str:
    return "\n".join(t for _, t in html_to_blocks(html))
