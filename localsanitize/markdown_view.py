"""Offline Markdown reading view. Source markup is only ever interpreted as text and styles."""

from html import escape
from html.parser import HTMLParser
import re
from tkinter import font

from . import ui
from .markup import TABLE_RULE, table_cells


INLINE = re.compile(
    r"(?P<escape>\\[\\*`_~\[\]()|])|(?P<code>`([^`\n]+)`)|"
    r"(?P<link>!?\[(?P<label>[^\[\]\n]*)\]\((?P<url>[^\s()]+|[^\s()]*\([^\s()]*\)[^\s()]*)\))|"
    r"(?P<strong>\*\*[^*\n]+\*\*|__[^_\n]+__)|(?P<strike>~~[^~\n]+~~)|"
    r"(?P<em>\*[^*\n]+\*|(?<!\w)_[^_\n]+_(?!\w))|"
    r"(?P<html></?[A-Za-z][\w:-]*(?:\s[^<>]*)?\s*/?>|&(?:#\d+|#x[\da-fA-F]+|\w+);)"
)
FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def inline(line):
    parts = []
    pos = 0
    for match in INLINE.finditer(line):
        parts.append(escape(line[pos:match.start()]))
        raw = match[0]
        if match["link"]:
            dest = escape(match["url"], quote=True)
            if raw.startswith("!"):
                parts.append(f'<img src="{dest}" alt="{escape(match["label"], quote=True)}">')
            else:
                parts.append(f'<a href="{dest}">{escape(match["label"])}</a>')
        elif match["html"]:
            parts.append(raw)
        elif match["escape"]:
            parts.append(escape(raw[1:]))
        else:
            tag, trim = {"strong": ("b", 2), "strike": ("s", 2), "code": ("code", 1), "em": ("i", 1)}[match.lastgroup]
            parts.append(f"<{tag}>{escape(raw[trim:-trim])}</{tag}>")
        pos = match.end()
    return "".join((*parts, escape(line[pos:])))


def cells(line):
    return [value for _, value in table_cells(line)]


def blocks(source):
    lines = source.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        fence = FENCE.match(line)
        if fence:
            marker = fence[1]
            start = i
            while i < len(lines):
                closing = lines[i].strip()
                if len(closing) >= len(marker) and not closing.strip(marker[0]):
                    break
                i += 1
            yield "<pre>" + escape("\n".join(lines[start:i])) + "</pre>"
            i += 1
        elif "|" in line and i < len(lines) and "|" in lines[i] and all(TABLE_RULE.fullmatch(c) for c in cells(lines[i])):
            yield "<table><tr>" + "".join(f"<th>{inline(c)}</th>" for c in cells(line)) + "</tr>"
            i += 1
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                yield "<tr>" + "".join(f"<td>{inline(c)}</td>" for c in cells(lines[i])) + "</tr>"
                i += 1
            yield "</table>"
        elif heading := re.match(r"^ {0,3}(#{1,6})\s+(.+)", line):
            level = len(heading[1])
            yield f"<h{level}>{inline(heading[2])}</h{level}>"
        elif re.fullmatch(r"\s*(?:-{3,}|\*{3,}|_{3,})\s*", line):
            yield "<hr>"
        elif line.lstrip().startswith(">"):
            yield "<blockquote>" + inline(line.lstrip()[1:].lstrip()) + "</blockquote>"
        elif item := re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.+)", line):
            bullet = "•" if len(item[2]) == 1 else item[2]
            yield "<p>" + escape(item[1] + bullet) + "  " + inline(item[3]) + "</p>"
        elif line.lstrip().startswith("<"):
            yield line + "\n"
        elif line.strip():
            yield "<p>" + inline(line) + "</p>"
        else:
            yield "\n"


class ReadingView(HTMLParser):
    """Render inert formatting into Tk. Images and links are shown as references."""

    STYLES = {"strong": "bold", "b": "bold", "em": "italic", "i": "italic", "s": "strike",
              "del": "strike", "code": "code", "kbd": "code", "pre": "pre", "blockquote": "quote",
              **{f"h{n}": f"h{min(n, 3)}" for n in range(1, 7)}}
    HIDDEN = {"script", "style", "head", "iframe", "object", "template"}
    BLOCKS = {"div", "p", "li", "ul", "ol", "pre", "blockquote", "section", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, widget):
        super().__init__(convert_charrefs=True)
        self.widget = widget
        self.active = []
        self.hidden = []
        self.links = []
        self.rows = []
        self.row = self.cell = None
        self.ended_line = True
        self.table_count = 0

    def write(self, text, tags=()):
        if not text:
            return
        text = text.replace("\x00", "*")
        if self.cell is not None:
            self.cell.append(text)
        elif self.row is None:
            self.widget.insert("end", text, tuple(self.active) + tags)
            self.ended_line = text.endswith("\n")

    def newline(self):
        if not self.ended_line and self.cell is None:
            self.write("\n")

    def handle_starttag(self, tag, attrs):
        if tag in self.HIDDEN:
            self.hidden.append(tag)
        if self.hidden:
            return
        attrs = dict(attrs)
        if tag in self.BLOCKS or tag == "table":
            self.newline()
        if tag in self.STYLES:
            self.active.append(self.STYLES[tag])
        if tag == "tr":
            self.row = []
            self.rows.append(self.row)
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            self.row.append((self.cell, tag == "th"))
        elif tag == "li":
            self.write("•  ")
        elif tag == "br":
            self.write("\n")
        elif tag == "hr":
            self.newline()
            self.write("────────────\n", ("quote",))
        elif tag == "a":
            self.links.append(attrs.get("href") or "")
        elif tag == "img":
            self.write("〔图片 · " + (attrs.get("alt") or "无说明") + "〕", ("quote",))
            if attrs.get("src"):
                self.write(" " + attrs["src"], ("ref",))

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
            return
        if tag == "a" and self.links:
            target = self.links.pop()
            if target:
                self.write("  ‹" + target + "›", ("ref",))
        if tag in ("td", "th"):
            self.cell = None
        elif tag == "tr":
            self.cell = self.row = None
        elif tag == "table":
            self.flush_table()
        if tag in self.BLOCKS:
            self.newline()
        style = self.STYLES.get(tag)
        if style in self.active:
            self.active.pop(len(self.active) - 1 - self.active[::-1].index(style))

    def handle_data(self, data):
        if self.hidden or (not data.strip() and self.ended_line and "pre" not in self.active):
            return
        self.write(data if "pre" in self.active else re.sub(r"\s+", " ", data))

    def flush_table(self):
        if not self.rows:
            return
        self.row = self.cell = None
        self.newline()
        rows = [[(" ".join("".join(bits).split()), heading) for bits, heading in row] for row in self.rows]
        self.rows.clear()
        widths = [0] * max(map(len, rows))
        measure = font.Font(self.widget, font=self.widget.cget("font")).measure
        for row in rows:
            for col, (value, _) in enumerate(row):
                widths[col] = max(widths[col], measure(value) + 22)
        stops = []
        for width in widths:
            stops.append((stops[-1] if stops else 0) + width)
        name = f"table{self.table_count}"
        self.table_count += 1
        self.widget.tag_configure(name, tabs=tuple(stops), wrap="none", spacing3=4)
        for row in rows:
            head = any(heading for _, heading in row)
            self.write("\t".join(value for value, _ in row) + "\n", (name, "thead" if head else "tbody"))


def render(widget, text, html_source=False):
    for name in widget.tag_names():
        if name.startswith("table") and name[5:].isdigit():
            widget.tag_delete(name)
    for n, size in enumerate((19, 15, 12), 1):
        widget.tag_configure(f"h{n}", font=(ui.BODY, size, "bold"), foreground=ui.GREEN, spacing1=8, spacing3=3)
    widget.tag_configure("bold", font=(ui.BODY, 10, "bold"))
    widget.tag_configure("italic", font=(ui.BODY, 10, "italic"))
    widget.tag_configure("strike", overstrike=True)
    widget.tag_configure("code", font=("Consolas", 10), background=ui.PALE)
    widget.tag_configure("pre", font=("Consolas", 10), background=ui.PALE, lmargin1=8, lmargin2=8, wrap="none")
    widget.tag_configure("quote", foreground=ui.MUTED, lmargin1=10, lmargin2=10)
    widget.tag_configure("ref", foreground=ui.GREEN)
    widget.tag_configure("thead", background=ui.PALE, foreground=ui.GREEN)
    parser = ReadingView(widget)
    parser.feed(text if html_source else "".join(blocks(text)))
    parser.close()
    parser.flush_table()
