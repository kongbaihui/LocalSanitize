"""Construct small, self-contained Office copies from reviewed content only."""

from dataclasses import dataclass, field
from io import BytesIO
import math
import posixpath
import re
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from .engine import ReviewError

BASE = "http://schemas.openxmlformats.org/"
W = "{"+BASE+"wordprocessingml/2006/main}"
S = "{"+BASE+"spreadsheetml/2006/main}"
R = BASE+"officeDocument/2006/relationships"
REL = "{"+BASE+"package/2006/relationships}"
CT = "{"+BASE+"package/2006/content-types}"
SPACE = "{http://www.w3.org/XML/1998/namespace}space"
MIME = "application/vnd.openxmlformats-officedocument."
ESCAPE = re.compile(r"_x([0-9a-fA-F]{4})_")


@dataclass
class Layout:
    sheets: int = 0
    types: dict[str, str] = field(default_factory=dict)


def _xml(package, path):
    raw = package.read(path)
    if b"<!DOCTYPE" in raw.replace(b"\0", b"").upper():
        raise ReviewError("Office 部件含有不支持的文档类型声明。")
    return ET.fromstring(raw)


def _paragraphs(document, styles):
    hidden = set()
    parents = {}
    if styles is not None:
        if styles.find(f"{W}docDefaults//{W}vanish") is not None:
            raise ReviewError("默认样式隐藏文字，无法可靠提取正文。")
        for style in styles.findall(W+"style"):
            name = style.get(W+"styleId")
            if any(style.find(".//"+W+t) is not None for t in ("vanish", "webHidden")):
                hidden.add(name)
            parent = style.find(W+"basedOn")
            if parent is not None:
                parents[name] = parent.get(W+"val")
        while extra := {s for s, p in parents.items() if p in hidden} - hidden:
            hidden.update(extra)
    result = []
    field_depth = 0
    def walk(element):
        nonlocal field_depth
        if element.tag in {W+t for t in ("body", "tbl", "tr", "tc", "hyperlink", "document")}:
            return "".join(walk(child) for child in element)
        if element.tag == W+"p":
            text = "".join(walk(child) for child in element)
            style = element.find(f"{W}pPr/{W}pStyle")
            result.append("" if style is not None and style.get(W+"val") in hidden else text)
        if element.tag == W+"r":
            value = []
            style = element.find(f"{W}rPr/{W}rStyle")
            visible = (style is None or style.get(W+"val") not in hidden) and all(
                element.find(f"{W}rPr/{W}{tag}") is None for tag in ("vanish", "webHidden"))
            for child in element:
                if child.tag == W+"fldChar":
                    kind = child.get(W+"fldCharType")
                    field_depth += (kind == "begin") - (kind == "end")
                    if field_depth < 0:
                        raise ReviewError("Word 域边界无效。")
                elif visible and not field_depth:
                    if child.tag == W+"t":
                        value.append(child.text or "")
                    elif child.tag in (W+"br", W+"cr", W+"tab"):
                        value.append("\t" if child.tag == W+"tab" else "\n")
            return "".join(value)
        return ""
    walk(document)
    if field_depth:
        raise ReviewError("Word 域未闭合。")
    return {"正文": "\n".join(result)}


def _column(letters):
    number = 0
    for char in letters:
        number = number * 26 + ord(char) - ord("A") + 1
    return number


def _coord(address):
    match = re.fullmatch(r"([A-Z]{1,3})([1-9][0-9]{0,6})", address)
    if not match or _column(match[1]) > 16384 or int(match[2]) > 1048576:
        raise ReviewError("工作表坐标无效。")
    return _column(match[1]), int(match[2])


def _string(element):
    pieces = [child.text or "" for child in element.iterfind(S+"t")]
    pieces += [child.text or "" for child in element.iterfind(f"{S}r/{S}t")]
    text = ESCAPE.sub(lambda m: chr(int(m[1], 16)), "".join(pieces))
    # Normalize escaped UTF-16 pairs; refuse unpaired surrogates.
    return text.encode("utf-16-le", "surrogatepass").decode("utf-16-le")


def _workbook(package):
    book = _xml(package, "xl/workbook.xml")
    rels = _xml(package, "xl/_rels/workbook.xml.rels")
    targets = {r.get("Id"): r.get("Target") for r in rels if r.get("Type") == R+"/worksheet" and r.get("TargetMode") != "External"}
    shared = []
    if "xl/sharedStrings.xml" in package.namelist():
        shared = [_string(node) for node in _xml(package, "xl/sharedStrings.xml").findall(S+"si")]
    fields, layout = {}, Layout()
    for sheet in book.iterfind(f"{S}sheets/{S}sheet"):
        if sheet.get("state", "visible") != "visible":
            continue
        path = targets[sheet.attrib["{"+R+"}id"]]
        name = posixpath.normpath(posixpath.join("xl", path)).lstrip("/")
        if not name.startswith("xl/"):
            raise ReviewError("无法定位工作表。")
        layout.sheets += 1
        ws = _xml(package, name)
        if ws.tag != S+"worksheet":
            raise ReviewError("工作表部件类型不受支持。")
        hidden = [(int(c.attrib["min"]), int(c.attrib["max"])) for c in ws.iterfind(f"{S}cols/{S}col") if c.get("hidden") in ("1", "true")]
        ranges = []
        for formula in ws.iter(S+"f"):
            ref = formula.get("ref", "")
            if ":" in ref:
                first, last = ref.split(":")
                ranges.append((*_coord(first), *_coord(last)))
        default_hidden = ws.find(S+"sheetFormatPr")
        zero_height = default_hidden is not None and default_hidden.get("zeroHeight") in ("1", "true")
        for row in ws.iterfind(f"{S}sheetData/{S}row"):
            if row.get("hidden", "1" if zero_height else "0") in ("1", "true"):
                continue
            for cell in row.findall(S+"c"):
                address = cell.attrib["r"]
                col, number = _coord(address)
                if cell.find(S+"f") is not None or any(a <= col <= b for a,b in hidden):
                    continue
                if any(x1 <= col <= x2 and y1 <= number <= y2 for x1,y1,x2,y2 in ranges):
                    continue
                kind = cell.get("t", "n")
                value = cell.findtext(S+"v", "")
                if kind == "inlineStr":
                    value = _string(cell.find(S+"is"))
                elif kind == "s":
                    if not value.isdigit():
                        raise ReviewError("共享字符串索引无效。")
                    value = shared[int(value)]
                elif kind not in ("n", "b", "d", "str") or not value:
                    continue
                key = f"Sheet{layout.sheets}!{address}"
                if key in fields or len(fields) >= 10000:
                    raise ReviewError("单元格重复或超出单次复核上限（10000 个）。")
                fields[key] = value
                layout.types[key] = kind if kind in ("n", "b") else "inlineStr"
                if kind == "n" and not math.isfinite(float(value)) or kind == "b" and value not in ("0","1"):
                    raise ReviewError("单元格类型与值不符。")
    if not layout.sheets:
        raise ReviewError("没有可供复核的可见工作表。")
    return fields, layout


def read_office(data, suffix):
    try:
        with ZipFile(BytesIO(data)) as package:
            entries = package.infolist()
            if len(entries) > 4096 or sum(e.file_size for e in entries) > 64 << 20:
                raise ReviewError("Office 包过大，无法完整复核。")
            if len({e.filename for e in entries}) != len(entries):
                raise ReviewError("Office 包含重复部件。")
            if suffix == ".xlsx":
                return _workbook(package)
            document = _xml(package, "word/document.xml")
            if document.find(W+"body") is None:
                raise ReviewError("Word 正文部件无效。")
            styles = _xml(package, "word/styles.xml") if "word/styles.xml" in package.namelist() else None
            return _paragraphs(document, styles), Layout()
    except ReviewError:
        raise
    except (BadZipFile, KeyError, IndexError, ValueError, AttributeError, ET.ParseError, RuntimeError, OSError):
        raise ReviewError("Office 文件加密、结构不受支持或部件损坏。") from None


def office_bytes(suffix, fields, layout, original):
    word = suffix == ".docx"
    main = "word/document.xml" if word else "xl/workbook.xml"
    parts = {}
    types = ET.Element(CT+"Types")
    ET.SubElement(types, CT+"Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    ET.SubElement(types, CT+"Default", Extension="xml", ContentType="application/xml")
    def part(path, node, kind):
        parts[path] = node
        ET.SubElement(types, CT+"Override", PartName="/"+path, ContentType=MIME+kind)
    root_rels = ET.Element(REL+"Relationships")
    ET.SubElement(root_rels, REL+"Relationship", Id="r1", Target=main, Type=R+"/officeDocument")
    parts["_rels/.rels"] = root_rels
    if word:
        doc = ET.Element(W+"document")
        body = ET.SubElement(doc, W+"body")
        for line in fields["正文"].split("\n"):
            run = ET.SubElement(ET.SubElement(body, W+"p"), W+"r")
            for index, segment in enumerate(line.split("\t")):
                if index:
                    ET.SubElement(run, W+"tab")
                ET.SubElement(run, W+"t", {SPACE:"preserve"}).text = segment
        part(main, doc, "wordprocessingml.document.main+xml")
    else:
        workbook = ET.Element(S+"workbook")
        sheets = ET.SubElement(workbook, S+"sheets")
        rels = ET.Element(REL+"Relationships")
        parts["xl/_rels/workbook.xml.rels"] = rels
        rows = {}
        for i in range(1,layout.sheets+1):
            rid = f"r{i}"
            path = f"worksheets/sheet{i}.xml"
            ET.SubElement(sheets, S+"sheet", {"name":f"Sheet{i}","sheetId":str(i),"{"+R+"}id":rid})
            ET.SubElement(rels, REL+"Relationship", Id=rid, Target=path, Type=R+"/worksheet")
            sheet = ET.Element(S+"worksheet")
            rows[f"Sheet{i}"] = (ET.SubElement(sheet, S+"sheetData"), {})
            part("xl/"+path, sheet, "spreadsheetml.worksheet+xml")
        for key, value in fields.items():
            sheet_name, addr = key.split("!")
            data, by_number = rows[sheet_name]
            number = addr.lstrip("ABCDEFGHIJKLMNOPQRSTUVWXYZ")
            if number not in by_number:
                by_number[number] = ET.SubElement(data, S+"row", r=number)
            kind = layout.types[key] if original[key] == value else "inlineStr"
            cell = ET.SubElement(by_number[number], S+"c", r=addr, t=kind)
            if kind == "inlineStr":
                encoded = ESCAPE.sub(lambda m:"_x005F_"+m[0][1:], value)
                encoded = re.sub(r"[\x00-\x08\x0b-\x0d\x0e-\x1f]", lambda m: f"_x{ord(m[0]):04X}_", encoded)
                ET.SubElement(ET.SubElement(cell,S+"is"), S+"t", {SPACE:"preserve"}).text = encoded
            else:
                ET.SubElement(cell,S+"v").text = value
        part(main, workbook, "spreadsheetml.sheet.main+xml")
    parts["[Content_Types].xml"] = types
    buf = BytesIO()
    with ZipFile(buf, "w", compression=ZIP_DEFLATED) as package:
        for path, element in parts.items():
            package.writestr(path, ET.tostring(element, encoding="utf-8", xml_declaration=True))
    return buf.getvalue()
