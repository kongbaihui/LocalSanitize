"""Locate bounded literals while retaining offsets into the original source."""

from dataclasses import dataclass
from html import unescape
from html.parser import HTMLParser
import re

from .field_rules import ALIASES, CREDENTIALS, FIELD, QUOTED, SOURCE_CODE, field_kind, structured_span, text_spans


MARKUP_SUFFIXES = {".txt", ".log", ".md", ".markdown", ".html", ".htm", ".docx", ".xlsx", ".json"}
INLINE = {"code", "kbd", "samp", "tt"}
STYLE = {"strong", "b", "em", "i", "span", "u", "mark"}
BLOCK = {"br", "p", "div", "li", "ul", "ol", "td", "th", "tr", "pre", "hr", "section",
         "h1", "h2", "h3", "h4", "h5", "h6", "script", "style"}
BACKTICK = re.compile(r"`+")
INPUT = re.compile(r"<input(?=[\s/>])", re.I)
ATTRIBUTE = re.compile(r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?""")
EMPHASIS = r"(?:\*{1,2}|_{1,2})?"
LABEL = re.compile(r"(?<![A-Za-z0-9_])" + EMPHASIS + "(" + "|".join(re.escape(s) for s in sorted(
    {s for aliases in ALIASES.values() for s in aliases}, key=len, reverse=True))
    + ")" + EMPHASIS + r"\s*(?:[:：=＝]|是|为)?" + EMPHASIS + r"\s*$", re.I)
NOTE = r"(?:[（(][^（）()\r\n]{0,40}[）)]\s*)?"
JOIN = re.compile(r"\s*" + NOTE + r"(?:和|与|或(?:者)?|、|/|and|or)\s*", re.I)
PAIR = re.compile(r"\s*" + NOTE + r"(?:这?两[个组套种]?|均为|都是)\s*(密码|口令|密钥)")
NEGATED = re.compile(r"(?:无需|不需要|不用|不是|并非|没有|不含)\s*$")
HTML_FRAGMENT = re.compile(r"</(?:code|kbd|samp|span|strong|b|em|i|tt)\s*>|<input\s", re.I)


def supports_markup(suffix, source):
    if suffix in MARKUP_SUFFIXES:
        return "<" in source or "`" in source
    return suffix in SOURCE_CODE and HTML_FRAGMENT.search(source) is not None


@dataclass(slots=True)
class Piece:
    start: int
    end: int
    text: str
    role: str


class TagPositions(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0, *(m.end() for m in re.finditer("\n", source))]
        self.tags = []
        self.feed(source)
        self.close()

    def source_position(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        start = self.source_position()
        self.tags.append((start, start + len(self.get_starttag_text()), tag, "open"))

    def handle_startendtag(self, tag, attrs):
        start = self.source_position()
        self.tags.append((start, start + len(self.get_starttag_text()), tag, "empty"))

    def handle_endtag(self, tag):
        start = self.source_position()
        self.tags.append((start, self.source.index(">", start) + 1, tag, "close"))


def markdown_pieces(source, start, end, enabled):
    # Pair equal-length inline code delimiters within a line. Fences remain source text.
    cursor = start
    if enabled and source.find("`", start, end) >= 0:
        pending = None
        last = start
        for match in BACKTICK.finditer(source, start, end):
            if pending and source.find("\n", last, match.start()) >= 0:
                pending = None
            last = match.end()
            if pending and len(pending[0]) == len(match[0]):
                yield Piece(cursor, pending.start(), source[cursor:pending.start()], "text")
                yield Piece(pending.end(), match.start(), source[pending.end():match.start()], "literal")
                cursor, pending = match.end(), None
            elif not pending and len(match[0]) <= 2:
                pending = match
    if cursor < end:
        yield Piece(cursor, end, source[cursor:end], "text")


def tag_positions(source, markdown):
    if "<" not in source or ">" not in source:
        return []
    # Angle brackets inside an explicitly delimited credential are literal data.
    protected = [(p.start, p.end) for p in markdown_pieces(source, 0, len(source), markdown)
                 if p.role == "literal" and "<" in p.text]
    for label in FIELD.finditer(source):
        if field_kind(label["key"] or label["natural"]) in CREDENTIALS:
            quoted = QUOTED.match(source, label.end())
            if quoted and "<" in quoted[0]:
                protected.append(quoted.span())
    if protected:
        masked = list(source)
        for start, end in protected:
            masked[start:end] = source[start:end].replace("<", " ")
        source = "".join(masked)
    try:
        tags = TagPositions(source).tags
    except (AssertionError, ValueError):
        # Malformed declarations can be rejected by HTMLParser. Keep scanning the raw text.
        return []
    # A lone angle-bracketed word can be part of a plaintext password.
    if not any(kind == "close" or name in BLOCK or name == "input" for _, _, name, kind in tags):
        return []
    return tags


def pieces(source, suffix):
    markdown = suffix in MARKUP_SUFFIXES and suffix not in (".html", ".htm")
    tags = tag_positions(source, markdown)
    pairs = {}
    opened = {}
    for i, (_, _, name, kind) in enumerate(tags):
        if name in BLOCK:
            opened.clear()
        elif name in INLINE or name in STYLE:
            if kind == "open":
                opened.setdefault(name, []).append(i)
            elif kind == "close" and opened.get(name):
                first = opened[name].pop()
                if name in INLINE or first + 1 == i:
                    pairs[first] = i
    result = []
    cursor = i = 0
    while i < len(tags):
        start, end, name, _ = tags[i]
        result.extend(markdown_pieces(source, cursor, start, markdown))
        result.append(Piece(start, end, "\x00" if name in BLOCK else "", "tag"))
        if i in pairs:
            last = pairs[i]
            close, finish, _, _ = tags[last]
            plain = []
            cursor = end
            for a, b, _, _ in tags[i + 1:last]:
                plain.append(source[cursor:a])
                cursor = b
            plain.append(source[cursor:close])
            result.append(Piece(end, close, unescape("".join(plain)), "literal" if name in INLINE else "style"))
            result.append(Piece(close, finish, "", "tag"))
            end, i = finish, last
        cursor, i = end, i + 1
    result.extend(markdown_pieces(source, cursor, len(source), markdown))
    return result


def input_value_spans(raw):
    tag = INPUT.match(raw)
    if not tag:
        return
    values = []
    kind = None
    for attr in ATTRIBUTE.finditer(raw, tag.end()):
        name = attr[1].casefold()
        if attr.lastindex == 1:
            continue
        value = unescape(attr[attr.lastindex])
        if name == "value":
            values.append((*attr.span(attr.lastindex), value))
        elif name == "type" and value.casefold() == "password":
            kind = "密码"
        elif name == "name" and kind is None:
            kind = field_kind(value)
    for start, end, value in values:
        if kind and structured_span(kind, value):
            yield start, end, kind


TABLE_RULE = re.compile(r":?-{3,}:?")


def table_cells(line):
    """Trim outer pipes and cell padding, retaining source character positions."""
    start = len(line) - len(line.lstrip())
    end = len(line.rstrip())
    if start < end and line[start] == "|":
        start += 1
    if start < end and line[end - 1] == "|" and not line[:end - 1].endswith("\\"):
        end -= 1
    bounds = []
    for border in re.finditer(r"(?<!\\)\|", line[start:end]):
        bounds.append(start + border.start())
    for stop in (*bounds, end):
        cell = line[start:stop]
        offset = start + len(cell) - len(cell.lstrip())
        yield offset, cell.strip()
        start = stop + 1


def network_columns(cells):
    columns = {}
    for i, (_, value) in enumerate(cells):
        kind = field_kind(unescape(value).strip("*_` "))
        if kind in ("端口", "服务地址"):
            columns[i] = kind
    return columns


def network_cells(columns, cells):
    for i, kind in columns.items():
        if i >= len(cells):
            continue
        start, text = cells[i]
        value = text.strip("`")
        decoded = unescape(value)
        span = structured_span(kind, decoded)
        if span:
            offset = start + len(text) - len(text.lstrip("`"))
            if decoded == value:
                yield offset + span[0], offset + span[1], kind
            else:
                yield offset, offset + len(value), kind


def markdown_network_cells(source):
    if "|" not in source:
        return
    offset, fence = 0, ""
    preceding, columns = [], {}
    for line in source.splitlines(keepends=True):
        stripped = line.strip()
        if fence:
            if len(stripped) >= len(fence) and not stripped.strip(fence[0]):
                fence = ""
        elif marker := re.match(r"^`{3,}|^~{3,}", stripped):
            fence = marker[0]
            preceding, columns = [], {}
        elif "|" in line:
            cells = [(offset + a, v) for a, v in table_cells(line)]
            if preceding and cells and all(TABLE_RULE.fullmatch(v) for _, v in cells):
                columns = network_columns(preceding)
            elif columns:
                yield from network_cells(columns, cells)
            preceding = cells
        else:
            preceding, columns = [], {}
        offset += len(line)


def html_network_cells(source, parts):
    if "<table" not in source.lower():
        return
    tables = []
    row = cell = None
    for part in parts:
        if part.role != "tag":
            if cell is not None and part.text.strip():
                cell.append(part)
            continue
        tag = re.match(r"<(/?)(table|tr|td|th)\b", source[part.start:part.end], re.I)
        if not tag:
            continue
        name = tag[2].lower()
        closing = bool(tag[1])
        if name == "table":
            if not closing:
                tables.append({})
            elif tables:
                tables.pop()
            row = cell = None
        elif tables and name == "tr":
            if closing and row is not None:
                headers = network_columns(row)
                if headers or heading:
                    tables[-1] = headers
                else:
                    yield from network_cells(tables[-1], row)
            row, cell, heading = (None if closing else []), None, False
        elif row is not None and not closing:
            heading |= name == "th"
            # Merged columns require a grid beyond the simple header mapping.
            if re.search(r"\b(?:colspan|rowspan)\s*=", source[part.start:part.end], re.I):
                tables[-1] = {}
                row = cell = None
            else:
                cell = []
        elif row is not None and cell is not None:
            if len(cell) == 1:
                p = cell[0]
                raw = source[p.start:p.end]
                row.append((p.start + len(raw) - len(raw.lstrip()), raw.strip()))
            else:
                row.append((0, ""))
            cell = None


def markup_hits(source, parts, suffix, allow_loose):
    yield from html_network_cells(source, parts)
    visible = "".join(p.text for p in parts)
    offset = 0
    previous = None
    for part in parts:
        start = offset
        offset += len(part.text)
        if part.role == "tag":
            # Scan source attributes independently (e.g. a quoted password assignment).
            raw = source[part.start:part.end]
            for a, b, kind in input_value_spans(raw):
                yield part.start + a, part.start + b, kind
            for a, b, kind in text_spans(raw, suffix=".py", allow_loose=False):
                yield part.start + a, part.start + b, kind
            continue
        raw = source[part.start:part.end]
        if part.role != "text":
            context = visible[max(0, start - 100):start].rsplit("\x00", 1)[-1]
            label = LABEL.search(context)
            kind = field_kind(label[1]) if label and not NEGATED.search(context[:label.start()]) else None
            if previous and start - previous[1] <= 100 and JOIN.fullmatch(visible[previous[1]:start]):
                prior, _, prior_kind = previous
                pair = PAIR.match(visible, offset)
                shared = field_kind(pair[1]) if pair else prior_kind
                if shared in CREDENTIALS:
                    if not prior_kind and structured_span(shared, prior.text):
                        yield prior.start, prior.end, shared
                    kind = kind or shared
            previous = (part, offset, kind)
            if kind and structured_span(kind, part.text):
                yield part.start, part.end, kind
                continue
        elif previous and previous[1] == start and previous[0].role == "style":
            # A formatted label may precede a value in an ordinary text node.
            label_text = previous[0].text.strip()
            kind = field_kind(label_text.rstrip(":：=＝").strip())
            separator = re.match(r"[ \t　]*[:：=＝][ \t　]*|[ \t　]+", raw)
            if kind and (label_text.endswith((":", "：", "=", "＝")) or separator):
                skip = separator.end() if separator else 0
                prefix = kind + "："
                for a, b, reason in text_spans(prefix + raw[skip:], suffix=suffix, allow_loose=allow_loose):
                    if a >= len(prefix):
                        yield part.start + skip + a - len(prefix), part.start + skip + b - len(prefix), reason
                continue
        for a, b, kind in text_spans(raw, suffix=suffix, allow_loose=allow_loose):
            yield part.start + a, part.start + b, kind


class ReadableText(HTMLParser):
    """Independent read-back of text and character references for the residual check."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.chunks = []

    def handle_data(self, data):
        self.chunks.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in BLOCK:
            self.chunks.append("\x00")

    def handle_endtag(self, tag):
        self.handle_starttag(tag, ())


def readable_text(source):
    if "<" not in source:
        return unescape(source)
    parser = ReadableText()
    try:
        parser.feed(source)
        parser.close()
    except (AssertionError, ValueError):
        return unescape(source)
    return "".join(parser.chunks)
