"""In-memory review queue and a value-free batch summary."""

from dataclasses import dataclass
import json
from pathlib import Path
from secrets import token_hex

from .engine import ReviewError, publish


class Aliases:
    def __init__(self):
        self.scope = token_hex(4)
        self.mapping = {}

    def __call__(self, value):
        if value not in self.mapping:
            self.mapping[value] = f"[实体-{self.scope}-{len(self.mapping)+1:03d}]"
        return self.mapping[value]


@dataclass
class Item:
    path: Path
    state: str = "待处理"
    handled: int = 0
    kept: int = 0
    manual_pages: int = 0


class Batch:
    def __init__(self, paths):
        self.items = [Item(path) for path in dict.fromkeys(map(Path, paths))]
        self.aliases = Aliases()

    def report(self, folder):
        summary = [{"序号": i, "状态": item.state, "已处理": item.handled,
                    "保留": item.kept, "仅人工复核页数": item.manual_pages}
                   for i, item in enumerate(self.items, 1)]
        def verify(data):
            if json.loads(data) != summary:
                raise ReviewError("摘要复检失败。")
        return publish(json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"),
                       ".json", folder, None, verify, stem="summary")
