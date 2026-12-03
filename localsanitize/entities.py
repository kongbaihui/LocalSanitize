"""Run bundled Chinese named-entity recognition in a short-lived CPU worker."""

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
            [sys.executable, "-I", "-S", "-B", str(Path(__file__).with_name("ner_model.py").resolve())],
            input=json.dumps(values, ensure_ascii=False).encode("utf-8"),
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ReviewError("本地实体识别进程未完成，可继续规则复核。") from None
    if run.returncode == 2:
        raise ReviewError("内置中文模型资源缺失或校验失败，请从同一版本补齐模型文件。可继续使用规则复核。")
    if run.returncode:
        raise ReviewError("中文识别未完成或候选过多，可继续规则复核。")
    rows = json.loads(run.stdout)
    return {key: [Hit(*item) for item in items] for key, items in zip(document.fields, rows, strict=True)}
