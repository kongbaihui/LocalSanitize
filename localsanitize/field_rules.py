"""Locate labeled values without changing offsets in the original document."""

import re
import unicodedata

from .endpoints import valid_port, valid_service


ALIASES = {
    "端口": ("端口", "端口号", "监听端口", "服务端口", "port", "server_port", "listen_port", "ssh_port", "db_port"),
    "服务地址": ("内网地址", "内网网址", "内部地址", "服务地址", "主机名", "目标节点", "hostname",
                 "internal_url", "service_url", "endpoint"),
    "账号": ("账号", "帐号", "账户", "用户名", "登录名", "登录账号", "登录帐号", "登录账户", "用户账号", "用户帐号", "微信号", "QQ号",
             "username", "user_name", "login_id", "account", "account_id"),
    "密码": ("密码", "口令", "登录密码", "初始密码", "账户密码", "password", "passwd", "pwd", "db_password"),
    "API 密钥": ("API Key", "API 密钥", "接口密钥", "密钥", "访问令牌", "令牌", "api_key",
                 "access_token", "api_token", "auth_token", "token", "secret", "secret_key", "client_secret"),
    "姓名": ("真实姓名", "姓名", "学生姓名", "联系人姓名", "联系人", "项目负责人", "技术负责人", "负责人",
           "申请人", "申报人", "编写人", "审核人", "real_name", "full_name", "student_name"),
    "机构名": ("机构名", "申报单位", "申请单位", "承担单位", "牵头单位", "合作单位", "建设单位"),
    "地名": ("地名", "实施地点", "项目地点", "建设地点", "试点地点", "部署地点"),
    "项目代号": ("项目代号", "项目编号", "课题编号"),
    "学号": ("学号", "学生编号", "学生学号", "student_id", "student_no", "student_number"),
    "电话": ("电话", "电话号码", "联系电话", "手机", "手机号", "手机号码", "移动电话", "座机",
            "联系方式", "联系", "phone", "phone_number", "mobile", "mobile_phone", "tel"),
}


def canonical(label):
    text = unicodedata.normalize("NFKC", label).casefold().strip()
    text = re.sub(r"(?:\((?:必填|选填)\)|\*)$", "", text)
    return re.sub(r"[\s_-]+", "", text)


KINDS = {canonical(label): kind for kind, labels in ALIASES.items() for label in labels}
ORDINARY_HEADERS = {
    "订单号", "运单号", "编号", "序号", "备注", "说明", "状态", "日期", "地址", "项目", "名称", "班级", "年级",
    "院系", "专业", "年龄", "性别", "部门", "职务", "成绩", "订单编号", "id", "orderid", "notes", "status",
}


def field_kind(label):
    key = canonical(label)
    kind = KINDS.get(key.removeprefix("我的").removeprefix("本人"))
    if not kind and re.fullmatch(r"[a-z][a-z0-9_]*[_-]port", label, re.I | re.ASCII):
        return "端口"
    if not kind and re.fullmatch(r"[a-z][a-z0-9_]*_(?:api_key|access_token|client_secret)", label, re.I):
        return "API 密钥"
    return kind


# Include ordinary keys so that the next field also terminates an unquoted value.
_NATURAL = sorted({s for labels in ALIASES.values() for s in labels if s[0] >= "\u3000"}
                  | {"订单号", "订单", "运单号", "编号", "备注"}, key=len, reverse=True)
_KEY = r"api[ \t]+(?:key|密钥)|(?:student|phone|real|full)[ \t]+(?:id|number|name)|[^\W\d][\w-]{0,63}"
FIELD = re.compile(
    r"""(?<![^\s,，;；|{(\[。])(?:(?:\$env:|\$)?["'“‘]?(?P<key>""" + _KEY
    + r""")["'”’]?[ \t　]*(?:[（(](?:必填|选填)[）)]|\*)?[ \t　]*[:：=＝][ \t　]*"""
    r"|(?:我的|本人)?(?P<natural>" + "|".join(map(re.escape, _NATURAL))
    + r")(?:[ \t　]*(?:是|为)[ \t　]*|[ \t　]+))", re.I)
QUOTED = re.compile(r'''"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|“([^”]*)”|‘([^’]*)’''')
MOBILE = r"(?:\+?86[ -]?)?1[3-9][0-9](?:[ -]?[0-9]{4}){2}"
LANDLINE = r"(?:\(0[0-9]{2,3}\)|（0[0-9]{2,3}）|0[0-9]{2,3})[ -]?[0-9]{7,8}"
PHONE = re.compile(rf"(?:{MOBILE}|{LANDLINE}|[0-9]{{7,8}})(?:[ ]*(?:转|分机)[ ]*[0-9]{{1,6}})?")
FORMATTED_PHONE = re.compile(rf"(?<![a-zA-Z0-9_+-])(?:{MOBILE}|{LANDLINE})(?![a-zA-Z0-9_-])")
NAME = re.compile(r"(?:[\u3400-\u9fff]{2,5}|[\u3400-\u9fff]+(?:[·•][\u3400-\u9fff]+)+|[A-Za-z][A-Za-z'-]*(?: +[A-Za-z][A-Za-z'-]*)+)")
STUDENT = re.compile(r"(?=[A-Za-z0-9-]*[0-9])[A-Za-z0-9][A-Za-z0-9-]{1,31}")
ACCOUNT = re.compile(r"[\w.@+\-·]+")
REPORT_VALUE = re.compile(r"[\w·-][\w· \-]{1,79}")
PROJECT_CODE = re.compile(r"[\w-]{2,48}")
ABSENT = {"无", "暂无", "未提供", "未填写", "未设置", "待填写", "选填", "必填", "必填项", "必填字段", "可选项", "[已遮除]"}
CREDENTIALS = {"密码", "API 密钥"}
SOURCE_CODE = {".py", ".js", ".ts", ".rs", ".c", ".cpp", ".cs", ".java", ".ps1"}
CONFIG_FILES = {".env", ".cfg", ".ini", ".toml", ".yaml", ".yml"}
NUMBER_LABEL = re.compile(r"(?:订单号?|运单号?|流水号|单据号|编号|序号|order[_ -]?(?:id|no))[ \t]*$", re.I)
_WIDTH = str.maketrans({n: n - 0xfee0 for n in range(0xff10, 0xff1a)} | {0xff0d: 45, 0xff0b: 43})


def valid_value(kind, value):
    if kind == "端口":
        return valid_port(value)
    if not value or value in ABSENT:
        return False
    if value.startswith(("请输入", "请填写", "请选择")):
        return False
    if kind in CREDENTIALS and re.fullmatch(r"\$\{[\w.:-]+\}|\{\{[^{}]+\}\}", value):
        return False
    if kind not in CREDENTIALS and (value.casefold() in ("null", "none", "n/a") or re.fullmatch(r"[-—*_•]+", value)):
        return False
    if kind == "服务地址":
        return valid_service(value)
    pattern = {"姓名": NAME, "账号": ACCOUNT, "学号": STUDENT, "电话": PHONE,
               "机构名": REPORT_VALUE, "地名": REPORT_VALUE, "项目代号": PROJECT_CODE}.get(kind)
    return pattern is None or (canonical(value) not in KINDS and pattern.fullmatch(value) is not None)


def structured_span(label, value):
    kind = field_kind(label)
    if kind and valid_value(kind, value.strip().translate(_WIDTH)):
        # Whitespace may be part of a credential in a JSON string or cell.
        if kind in CREDENTIALS:
            return 0, len(value), kind
        start = len(value) - len(value.lstrip())
        return start, start + len(value.strip()), kind
    return None


def line_spans(line, allow_loose, suffix):
    labels = list(FIELD.finditer(line))
    if allow_loose:
        for match in FORMATTED_PHONE.finditer(line, 0, labels[0].start() if labels else len(line)):
            prefix = line[max(0, match.start() - 32):match.start()]
            if any(c in match[0] for c in "+ -()（）") and not NUMBER_LABEL.search(prefix):
                yield match.start(), match.end(), "电话格式"
    consumed = 0
    for i, label in enumerate(labels):
        if label.start() < consumed:
            continue
        kind = field_kind(label["key"] or label["natural"])
        start = label.end()
        if not kind or start == len(line):
            continue
        if line[start] in "\"'“‘":
            quoted = QUOTED.match(line, start)
            if not quoted:
                continue
            start, end = quoted.span(quoted.lastindex)
            consumed = quoted.end()
        else:
            if kind == "端口":
                port = re.match(r"[0-9]{1,5}(?![a-zA-Z0-9_.-])", line[start:])
                if port and valid_port(port[0]):
                    yield start, start + port.end(), kind
                continue
            single_value = (i == 0 and kind in CREDENTIALS and suffix in CONFIG_FILES
                            and line[:label.start()].strip() in ("", "export"))
            has_next = i + 1 < len(labels) and not single_value
            end = labels[i + 1].start() if has_next else len(line)
            raw = line[start:end]
            if has_next:
                # Only the last delimiter separates fields. Earlier punctuation
                # may belong to the credential itself (e.g. "pass!;, account:").
                raw = raw.rstrip()
                if raw.endswith((",", "，", ";", "；", "|")):
                    raw = raw[:-1]
            if kind in CREDENTIALS:
                if suffix in SOURCE_CODE:  # An unquoted expression need not contain a literal secret.
                    continue
                if single_value:
                    raw = re.split(r"[ \t]+[#;]" if suffix == ".ini" else r"[ \t]+#", raw, maxsplit=1)[0]
                    consumed = len(line)
                elif suffix == ".sh":
                    raw = re.split(r"[ \t;&|]", raw, maxsplit=1)[0]
                    if "$" in raw or "`" in raw:
                        continue
                else:
                    raw = re.split(r"[ \t]+(?:#|//)|[，；。]|[（(](?=注意|说明|带句号|不带句号)", raw, maxsplit=1)[0]
            else:
                if kind == "服务地址":
                    raw = re.split(r"[\s,，；。（）|]", raw, maxsplit=1)[0]
                else:
                    raw = re.split(r"[,，;；。|#\t]", raw, maxsplit=1)[0]
                if kind not in ("电话", "服务地址"):
                    raw = re.split(r"[(（]", raw, maxsplit=1)[0]
                if suffix in SOURCE_CODE and not raw.strip().isdecimal():
                    # A bare identifier or function call is code, not a literal value.
                    continue
            end = start + len(raw.rstrip())
        if valid_value(kind, line[start:end]):
            yield start, end, kind


def plain_field_emphasis(match):
    text = match[2]
    label = re.split(r"[:：=＝]", text, maxsplit=1)[0].strip()
    if field_kind(label):
        padding = " " * len(match[1])
        return padding + text + padding
    return match[0]


def text_spans(text, *, allow_loose=True, suffix=".txt", ocr=False):
    offset = 0
    for line in text.splitlines(keepends=True):
        scan = line.rstrip("\r\n").translate(_WIDTH)
        if suffix in (".md", ".markdown"):
            scan = re.sub(r"(\*\*|__)([^*_\n]{1,180}?)\1", plain_field_emphasis, scan)
        if ocr:
            # Windows Chinese OCR can read the dash between telephone groups as 一.
            scan = re.sub(r"(?<=[0-9])一(?=[0-9])", "-", scan)
        for start, end, kind in line_spans(scan, allow_loose, suffix):
            yield offset + start, offset + end, kind
        offset += len(line)


def ocr_fields(words):
    """Join split Chinese labels, but never join the value to the next field."""
    compact = "".join(w.text for w in words)
    group = offset = end_of_label = 0
    for i, word in enumerate(words):
        if offset >= end_of_label:
            label = FIELD.match(compact[offset:offset + 128])
            if label:
                name = label["key"] or label["natural"]
                if field_kind(name) or canonical(name) in ORDINARY_HEADERS or FIELD.match(word.text):
                    if i > group:
                        yield words[group:i]
                    group = i
                    end_of_label = offset + label.end()
        offset += len(word.text)
    if group < len(words):
        yield words[group:]


def worksheet_labels(fields):
    """Scope column labels to their sheet and contiguous block of populated rows."""
    rows = {}
    for key, value in fields.items():
        sheet, address = key.split("!")
        col = address.rstrip("0123456789")
        row = int(address[len(col):])
        rows.setdefault((sheet, row), {})[col] = (key, value)
    labels = {}
    previous_sheet, previous_row = None, 0
    headers = {}
    for (sheet, row), cells in sorted(rows.items()):
        first = sheet != previous_sheet or row != previous_row + 1
        previous_sheet, previous_row = sheet, row
        if first:
            headers = {}
        known = {col: value for col, (_, value) in cells.items() if field_kind(value)}
        header_like = all(col in known or canonical(value) in ORDINARY_HEADERS
                          for col, (_, value) in cells.items())
        following = rows.get((sheet, row + 1), {})
        has_data_below = any(
            canonical(value) not in ORDINARY_HEADERS and not field_kind(value) and structured_span(known[col], value)
            for col, (_, value) in following.items() if col in known
        ) if not headers and known and not header_like else False
        if header_like or len(known) >= 2 or has_data_below:
            headers = known
            continue
        for col, (key, _) in cells.items():
            if col in headers:
                labels[key] = headers[col]
    return labels
