"""Offline detection, review and verified export for text and flat JSON."""

import codecs
import ctypes
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import stat
import tempfile


class ReviewError(ValueError):
    """A user-facing error whose message contains no source text or path."""


MAX_BYTES = 1024 * 1024
TEXT_SUFFIXES = (".txt", ".log", ".py", ".js", ".ts", ".rs", ".c", ".cpp", ".cs", ".java",
                 ".sh", ".ps1", ".env", ".ini", ".cfg", ".toml", ".yaml", ".yml", ".md")
# WinNT.h file attributes for cloud placeholders, absent from Python 3.13's stat.
RECALL_ON_OPEN = 0x00040000
RECALL_ON_DATA_ACCESS = 0x00400000
EMAIL = re.compile(r"(?<![\w.%+\-])[A-Za-z0-9._%+\-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+", re.ASCII)
PHONE = re.compile(r"(?<![0-9])1[3-9][0-9]{9}(?![0-9])")
SECRET_KEY = r"(?:password|passwd|api[_-]?key|access[_-]?token|secret|token)"
ASSIGNMENT = re.compile(rf"(?im)^[ \t]*{SECRET_KEY}[ \t]*[:=][ \t]*(?P<value>[^\r\n]+)")
CODE_SECRET = re.compile(
    rf"""(?ix)(?<![\w-])(?:[a-z][\w-]*[_-])?{SECRET_KEY}["']?[ \t]*[:=][ \t]*
         (?P<quote>["'])(?P<value>(?:\\[^\r\n]|(?!(?P=quote))[^\\\r\n])+)(?P=quote)"""
)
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
        path = local_path(path)
        suffix = ".env" if path.name.lower() == ".env" else path.suffix.lower()
        if suffix in (".docx", ".xlsx"):
            from .office import read_office
            if path.stat().st_size > 64 << 20:
                raise ReviewError("Office 输入上限为 64 MiB。")
            fields, layout = read_office(path.read_bytes(), suffix)
            if any("\x00" in v for v in fields.values()):
                raise ReviewError("Office 字段包含无法预览的空字符。")
            return cls(fields, suffix, False, path, layout)
        if suffix not in (*TEXT_SUFFIXES, ".json"):
            raise ReviewError("不支持此文件格式。")
        text, bom = read_utf8(path)
        fields = config_fields(text) if suffix == ".json" else {"正文": text}
        return cls(fields, suffix, bom, Path(path).resolve(strict=True))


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


def detect(doc, words=()):
    matches = {}
    words = tuple(dict.fromkeys(word for word in words if word))
    if len(words) > 512:
        raise ReviewError("单次复核支持最多 512 个不同的词典条目。")
    total = 0
    for field, value in doc.fields.items():
        hits = []
        def add(start, end, reason):
            nonlocal total
            total += 1
            if total > 5000:
                raise ReviewError("命中超过单次复核上限（5000 处），请缩小输入或词典。")
            hits.append(Hit(start, end, reason))

        for pattern, reason in ((EMAIL, "邮箱"), (PHONE, "手机号"), (PEM, "私钥块"),
                                (ASSIGNMENT, "凭据赋值"), (CODE_SECRET, "凭据字符串")):
            group = "value" if "value" in pattern.groupindex else 0
            for match in pattern.finditer(value):
                add(*match.span(group), reason)
        if value and doc.suffix == ".json" and re.fullmatch(SECRET_KEY, field, re.I):
            add(0, len(value), "凭据字段")
        for word in words:
            start = value.find(word)
            while start != -1:
                add(start, start + len(word), "词典")
                start = value.find(word, start + 1)
        matches[field] = merged(hits)
    return matches


def replace(value, hits, replacement):
    parts = []
    cursor = 0
    for hit in merged(hits):
        if not 0 <= hit.start < hit.end <= len(value):
            raise ReviewError("选区与原文不符，请重新复核。")
        target = value[hit.start:hit.end]
        parts.extend((value[cursor:hit.start], replacement(target) if callable(replacement) else replacement))
        cursor = hit.end
    return "".join(parts) + value[cursor:]


def export(doc, selected, replacement, folder):
    folder = output_directory(folder)
    expected = {key: replace(value, selected[key], replacement) for key, value in doc.fields.items()}
    removed = {value[a:b] for key, value in doc.fields.items() for h in selected[key]
               for a,b in ((h.start,h.end), *h.parts)}
    if not removed and doc.layout is None:
        raise ReviewError("请先选择至少一处要处理的内容。")
    def check_residue(fields):
        for index, (key, value) in enumerate(fields.items(), 1):
            if any(term in value or (doc.suffix == ".json" and term in key) for term in removed):
                raise ReviewError(f"第 {index} 个字段仍有选中原值。请检查重复项、字段名和替换文本。")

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


def publish(data, suffix, folder, source, verify, *, stem="sanitized"):
    folder = output_directory(folder)
    def targets():
        for number in range(1, 100_001):
            name = stem if number == 1 else f"{stem}-{number}"
            path = folder / (name + suffix)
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
