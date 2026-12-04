"""Offline detection, review and verified export for text and flat JSON."""

import codecs
import ctypes
from dataclasses import dataclass
from html import unescape
import json
import os
from pathlib import Path
import re
import stat
import tempfile

from .field_rules import CREDENTIALS, structured_span, text_spans, worksheet_labels
from .endpoints import explicit_port, network_spans
from .markup import MARKUP_SUFFIXES, markup_hits, markdown_network_cells, pieces, readable_text, supports_markup


class ReviewError(ValueError):
    """A user-facing error whose message contains no source text or path."""


MAX_BYTES = 1024 * 1024
TEXT_SUFFIXES = (".txt", ".log", ".py", ".js", ".ts", ".rs", ".c", ".cpp", ".cs", ".java",
                 ".sh", ".ps1", ".env", ".ini", ".cfg", ".toml", ".yaml", ".yml", ".md", ".markdown", ".html", ".htm")
# WinNT.h file attributes for cloud placeholders, absent from Python 3.13's stat.
RECALL_ON_OPEN = 0x00040000
RECALL_ON_DATA_ACCESS = 0x00400000
EMAIL = re.compile(r"(?<![\w.%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII)
PEM = re.compile(r"-----BEGIN (?P<label>(?:[A-Z0-9]+ )*PRIVATE KEY)-----(?:(?!-----BEGIN ).)*?-----END (?P=label)-----", re.DOTALL)


def check_local_drive(path):
    if path.drive.startswith("\\\\") or ctypes.windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3, 6):
        raise ReviewError("请选择本机磁盘上的文件或目录。")


def local_path(path):
    path = Path(path).absolute()
    if os.name != "nt":
        return path.resolve(strict=True)
    # Inspect each component before traversing it. Resolving an entire path
    # first could already contact a share through a local directory junction.
    for _ in range(32):
        check_local_drive(path)
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if info.st_file_attributes & (stat.FILE_ATTRIBUTE_OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS):
                raise ReviewError("该项目需要从远端读取，请选择已完整保存在本机的文件或目录。")
            if info.st_reparse_tag & 0x20000000:  # Name-surrogate reparse point
                target = os.readlink(part)
                if target.startswith("\\\\?\\UNC\\"):
                    raise ReviewError("请选择本机目录，链接指向网络共享。")
                target = target.removeprefix("\\\\?\\")
                path = Path(os.path.abspath(part.parent / target / path.relative_to(part)))
                break
        else:
            return path
    raise ReviewError("无法验证链接目标，请直接选择本机文件。")


def output_directory(path):
    folder = local_path(path)
    if not folder.is_dir():
        raise ReviewError("请选择本机目录。")
    for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        location = os.environ.get(name)
        if location and folder.is_relative_to(Path(location).resolve()):
            raise ReviewError("目标位于 OneDrive 同步目录中，请另选本地目录。")
    return folder


def read_utf8(path):
    path = local_path(path)
    if not path.is_file():
        raise ReviewError("请选择普通文件。")
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ReviewError("当前支持最大 1 MiB 的输入文件。")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ReviewError("无法按 UTF-8 解码。") from None
    if "\x00" in text:
        raise ReviewError("文件含有空字符，无法作为文本复核。")
    return text, data.startswith(codecs.BOM_UTF8)


def config_fields(text):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ReviewError("JSON 含有重复键，无法无歧义地回写。")
        return result

    try:
        fields = json.loads(text, object_pairs_hook=unique)
        if not isinstance(fields, dict) or any(not isinstance(v, str) for v in fields.values()):
            raise ReviewError("当前 JSON 配置仅支持一层对象，字段值须全部为字符串。")
        for value in (*fields.keys(), *fields.values()):
            value.encode("utf-8")
            if "\x00" in value:
                raise ReviewError("JSON 解码后含有空字符，无法完整预览。")
    except ReviewError:
        raise
    except (RecursionError, ValueError):
        raise ReviewError("JSON 语法或字符编码无效。") from None
    return fields


@dataclass(frozen=True)
class Document:
    fields: dict[str, str]
    suffix: str
    bom: bool
    source: Path | None = None
    layout: object | None = None

    @classmethod
    def open(cls, path):
        source = Path(path).absolute()
        path = local_path(source)
        suffix = ".env" if path.name.lower() == ".env" else path.suffix.lower()
        if suffix in (".docx", ".xlsx"):
            from .office import read_office
            if path.stat().st_size > 64 << 20:
                raise ReviewError("Office 输入上限为 64 MiB。")
            fields, layout = read_office(path.read_bytes(), suffix)
            if any("\x00" in v for v in fields.values()):
                raise ReviewError("Office 字段包含无法预览的空字符。")
            return cls(fields, suffix, False, source, layout)
        if suffix not in (*TEXT_SUFFIXES, ".json"):
            raise ReviewError("不支持此文件格式。")
        text, bom = read_utf8(path)
        fields = config_fields(text) if suffix == ".json" else {"正文": text}
        return cls(fields, suffix, bom, source)


@dataclass(frozen=True, order=True)
class Hit:
    start: int
    end: int
    reason: str
    parts: tuple[tuple[int, int], ...] = ()


def merged(hits):
    result = []
    for hit in sorted(hits):
        if result and hit.start < result[-1].end:
            previous = result.pop()
            reasons = dict.fromkeys((previous.reason + "、" + hit.reason).split("、"))
            end = max(previous.end, hit.end)
            spans = set(previous.parts + hit.parts)
            spans.update(((previous.start, previous.end), (hit.start, hit.end)))
            spans.discard((previous.start, end))
            hit = Hit(previous.start, end, "、".join(reasons), tuple(sorted(spans)))
        result.append(hit)
    return result


def literal_occurrences(value, term):
    if term:
        start = value.find(term)
        while start >= 0:
            yield start, start + len(term)
            start = value.find(term, start + 1)


_TOKEN_START = re.compile(r"(?<![A-Za-z0-9_])(?=\S)")


def repeated_credentials(value, prefixes):
    for match in _TOKEN_START.finditer(value):
        start = match.start()
        for term in prefixes.get(value[start:start + 4], ()):
            end = start + len(term)
            if value.startswith(term, start) and not (end < len(value) and value[end].isascii()
                                                       and (value[end].isalnum() or value[end] == "_")):
                yield start, end
                break


def detect(doc, words=(), *, ocr=False):
    matches = {}
    words = tuple(dict.fromkeys(word for word in words if word))
    if len(words) > 512:
        raise ReviewError("单次复核支持最多 512 个不同的词典条目。")
    total = 0
    columns = worksheet_labels(doc.fields) if doc.suffix == ".xlsx" else {}
    structured = doc.suffix in (".json", ".xlsx")
    secrets = set()
    literals = {}

    def add(hits, start, end, reason):
        nonlocal total
        total += 1
        if total > 5000:
            raise ReviewError("命中超过单次复核上限（5000 处），请缩小输入或词典。")
        hits.append(Hit(start, end, reason))

    for field, value in doc.fields.items():
        hits = []
        has_html = False
        for pattern, reason in ((EMAIL, "邮箱"), (PEM, "私钥块")):
            for match in pattern.finditer(value):
                add(hits, *match.span(), reason)
        for start, end, reason in network_spans(value):
            add(hits, start, end, reason)
        if doc.suffix in MARKUP_SUFFIXES and not ocr:
            for start, end, reason in markdown_network_cells(value):
                add(hits, start, end, reason)
        label = field if doc.suffix == ".json" else columns.get(field, "")
        labeled = structured_span(label, value)
        if labeled:
            spans = [labeled]
        elif not ocr and supports_markup(doc.suffix, value):
            parts = pieces(value, doc.suffix)
            has_html = any(p.role == "tag" for p in parts)
            literals[field] = {(p.start, p.end): p.text for p in parts if p.role in ("literal", "style")}
            spans = markup_hits(value, parts, doc.suffix, not structured)
        else:
            spans = text_spans(value, allow_loose=not structured, suffix=doc.suffix, ocr=ocr)
        for start, end, kind in spans:
            add(hits, start, end, kind)
            if kind in CREDENTIALS:
                term = value[start:end]
                if has_html:
                    term = unescape(term)
                secrets.add(literals.get(field, {}).get((start, end), term))
        for word in words:
            for start, end in literal_occurrences(value, word):
                add(hits, start, end, "词典")
        matches[field] = hits
    # Plain prose supplies less context than a bounded code literal. Only link
    # distinctive values there, keeping short words and bare numbers reviewable.
    prefixes = {}
    for term in sorted(secrets, key=len, reverse=True):
        if len(term) >= 6 and any(c.isalpha() for c in term) and not term.isalpha():
            prefixes.setdefault(term[:4], []).append(term)
    if secrets:
        for field, hits in matches.items():
            known = {(hit.start, hit.end) for hit in hits}
            repeats = {bounds for bounds, term in literals.get(field, {}).items() if term in secrets}
            if prefixes:
                for bounds in repeated_credentials(doc.fields[field], prefixes):
                    if bounds not in known and bounds not in repeats:
                        add(hits, *bounds, "重复凭据")
            for bounds in sorted(repeats - known):
                add(hits, *bounds, "重复凭据")
    return {key: merged(hits) for key, hits in matches.items()}


def mask_middle(value, inner_terms=()):
    """Keep a small identifying edge while concealing at least one character."""
    if len(value) <= 1 or PEM.search(value):
        return "****"
    edge = 2 if len(value) >= 7 else 1
    left = value[:edge]
    right = value[-edge:] if len(value) > 2 else ""
    # A shorter selected entity can sit at the edge of a wider one (e.g. a
    # place inside an organisation). Never preserve that whole nested entity.
    for term in inner_terms:
        if term and term in left:
            left = left.partition(term)[0]
        if term and term in right:
            right = right.rpartition(term)[2]
    return left + "****" + right


def replacement_runs(value, hits, replacement):
    """Yield both versions of each unchanged or selected span for preview and export."""
    cursor = 0
    for hit in merged(hits):
        if not 0 <= hit.start < hit.end <= len(value):
            raise ReviewError("选区与原文不符，请重新复核。")
        target = value[hit.start:hit.end]
        if cursor < hit.start:
            unchanged = value[cursor:hit.start]
            yield unchanged, unchanged, False
        if replacement is mask_middle:
            new = mask_middle(target, (value[a:b] for a, b in hit.parts))
        else:
            new = replacement(target) if callable(replacement) else replacement
        yield target, new, True
        cursor = hit.end
    if cursor < len(value):
        yield value[cursor:], value[cursor:], False


def replace(value, hits, replacement):
    return "".join(new for _, new, _ in replacement_runs(value, hits, replacement))


def export(doc, selected, replacement, folder):
    folder = output_directory(folder)
    expected = {key: replace(value, selected[key], replacement) for key, value in doc.fields.items()}
    # A standalone service port may also be a harmless order number or part of a date.
    # Keep substring verification for secrets. Recheck port numbers in their own context.
    ports, removed = set(), set()
    for key, hits in selected.items():
        source_text = doc.fields[key]
        for hit in hits:
            if hit.reason == "端口":
                text = readable_text(source_text[hit.start:hit.end]).strip()
                if text.isdecimal() and len(text) <= 5:
                    ports.add(int(text))
                    continue
            removed.update(source_text[a:b] for a, b in ((hit.start, hit.end), *hit.parts))
    if not (removed or ports) and doc.layout is None:
        raise ReviewError("请先选择至少一处要处理的内容。")
    markup_source = doc.suffix in (".html", ".htm") or any(
        supports_markup(doc.suffix, v) and re.search(r"</?[A-Za-z][\w:-]*(?=[\s/>])", v)
        for v in doc.fields.values())
    readable_terms = {readable_text(v) for v in removed} - {"", "\x00"} if markup_source else set()
    def check_residue(fields):
        for index, (key, value) in enumerate(fields.items(), 1):
            if any(term in value or (doc.suffix == ".json" and term in key) for term in removed):
                raise ReviewError(f"第 {index} 个字段仍有选中原值。请检查重复项、字段名和替换文本。")
            if readable_terms:
                visible = readable_text(value)
                decoded_source = unescape(value)
                if any(term in visible or term in decoded_source for term in readable_terms):
                    raise ReviewError(f"第 {index} 个字段仍可读出已选原值。请检查字符实体、重复项和拆开的文字。")
        if ports:
            for index, (key, hits) in enumerate(detect(Document(fields, doc.suffix, doc.bom)).items(), 1):
                for hit in hits:
                    if {"内网地址", "服务地址", "端口"}.isdisjoint(hit.reason.split("、")):
                        continue
                    for a, b in ((hit.start, hit.end), *hit.parts):
                        if explicit_port(unescape(fields[key][a:b]).strip()) in ports:
                            raise ReviewError(f"第 {index} 个字段仍含已选的服务端口，请复核后导出。")

    if doc.layout is not None:
        from .office import office_bytes, read_office
        data = office_bytes(doc.suffix, expected, doc.layout, doc.fields)
        def verify_office(saved):
            fields, layout = read_office(saved, doc.suffix)
            if fields != expected or layout.sheets != doc.layout.sheets:
                raise ReviewError("Office 成品解包复检失败。")
            check_residue(fields)
        return publish(data, doc.suffix, folder, doc.source, verify_office)
    if doc.suffix == ".json":
        rendered = json.dumps(expected, ensure_ascii=False, indent=2) + "\n"
    else:
        rendered = expected["正文"]
    encoding = "utf-8-sig" if doc.bom else "utf-8"
    def verify(data):
        actual = data.decode(encoding)
        fields = config_fields(actual) if doc.suffix == ".json" else {"正文": actual}
        if fields != expected or actual != rendered:
            raise ReviewError("副本复检失败，已停止交付。")
        check_residue(fields)
    suffix = ".json" if doc.suffix == ".json" else ".txt"
    return publish(rendered.encode(encoding), suffix, folder, doc.source, verify)


def publish(data, suffix, folder, source, verify, *, stem=None):
    folder = output_directory(folder)
    if stem is None:
        stem = "sanitized"
        if source is not None:
            source = Path(source).absolute()
            stem = source.stem
            if source.suffix.lower() == suffix.lower():
                suffix = source.suffix
    if os.name == "nt" and os.path.isreserved(stem + suffix):
        raise ReviewError("原文件名无法用作副本名称。")

    def targets():
        # Leave room for the converted extension and collision number on the target volume.
        base = stem
        encoding, limit = ("utf-16-le", 510) if os.name == "nt" else ("utf-8", 255)
        for number in range(1, 100_001):
            ending = suffix if number == 1 else f"-{number}{suffix}"
            while base and len((base + ending).encode(encoding, "surrogatepass")) > limit:
                base = base[:-1]
            path = folder / (base + ending)
            if path != source:
                yield path
        raise ReviewError("目标目录同名文件过多，请选择其他目录。")
    if os.name == "nt":
        from .win_publish import publish_windows
        return publish_windows(data, targets(), verify)
    stage = tempfile.NamedTemporaryFile(dir=folder, prefix=".localsanitize-", suffix=".tmp", delete=False)
    staged = Path(stage.name)
    try:
        with stage:
            stage.write(data)
        saved = staged.read_bytes()
        if saved != data:
            raise ReviewError("写出的数据与预期副本不一致。")
        verify(saved)
        for target in targets():
            try:
                os.link(staged, target)
            except FileExistsError:
                continue
            return target
    finally:
        staged.unlink(missing_ok=True)
