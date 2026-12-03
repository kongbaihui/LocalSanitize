"""Run optional Chinese POS-based entity detection in a short-lived CPU worker."""

import json
from pathlib import Path
import subprocess
import sys


def entities(document):
    from .engine import Hit, ReviewError
    values = list(document.fields.values())
    if sum(map(len, values)) > 1_000_000:
        raise ReviewError("本地实体识别每次最多处理 100 万字符。")
    try:
        run = subprocess.run(
            [sys.executable, "-I", "-B", str(Path(__file__).resolve())],
            input=json.dumps(values, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ReviewError("本地实体识别进程未完成，可继续规则复核。") from None
    if run.returncode == 2:
        raise ReviewError("缺少可选中文识别组件，请按 README 安装 ner。规则复核仍可使用。")
    if run.returncode:
        raise ReviewError("中文识别未完成或候选过多，可继续规则复核。")
    rows = json.loads(run.stdout)
    return {key: [Hit(*item) for item in items] for key, items in zip(document.fields, rows, strict=True)}


def worker():
    try:
        import jieba
        from jieba import posseg
    except ImportError:
        return 2
    # Use only the dictionary shipped with the locked package. Do not read or
    # populate jieba's shared TEMP cache. Worker exit releases dictionaries.
    tokenizer = jieba.Tokenizer()
    tokenizer.FREQ, tokenizer.total = tokenizer.gen_pfdict(tokenizer.get_dict_file())
    tokenizer.initialized = True
    tagger = posseg.POSTokenizer(tokenizer)
    labels = {"nr":"人名", "ns":"地名", "nt":"机构名"}
    rows = []
    total = 0
    for value in json.loads(sys.stdin.buffer.read()):
        found = []
        cursor = 0
        for token, pos in tagger.cut(value, HMM=True):
            end = cursor + len(token)
            if value[cursor:end] != token:
                return 1
            label = labels.get(pos[:2])
            if label and len(token) > 1:
                total += 1
                if total > 5000:
                    return 1
                found.append((cursor, end, label))
            cursor = end
        if cursor != len(value):
            return 1
        rows.append(found)
    sys.stdout.buffer.write(json.dumps(rows).encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(worker())
