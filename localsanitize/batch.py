"""In-memory review queue and a value-free batch summary."""

from concurrent.futures import CancelledError
from dataclasses import dataclass, replace
import json
from pathlib import Path
from secrets import token_hex

from .bulk import prepare_pages
from .engine import Document, ReviewError, detect, export, merged, publish
from .entities import entities
from .media import EXTENSIONS, PageCheckError, export_pages, open_pages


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
    note: str = ""
    page_index: int | None = None


def process_item(item, folder, replacement, language, progress, *, pages=None, words=(), text_review=None):
    progress("读取原件")
    media = item.path.suffix.lower() in EXTENSIONS
    if pages is None and text_review is None:
        try:
            if media:
                pages = open_pages(item.path, progress=progress)
            else:
                doc = Document.open(item.path)
        except ReviewError as exc:
            return replace(item, state="读取失败", note=str(exc), page_index=None)
        except OSError:
            return replace(item, state="读取失败", note="请检查文件是否存在以及读取权限。", page_index=None)
    if media:
        total = len(pages)
        pages = prepare_pages(pages, language, words,
                              lambda n, stage: progress(f"第 {n+1}/{total} 页 · {stage}"))
        for n, page in enumerate(pages):
            if not page.ready:
                return replace(item, state="待复核", page_index=n, note=f"第 {n+1} 页：{page.bulk_note}")
        progress(f"复检并导出 {total} 页")
        export_pages(item.path, pages, folder, progress=progress)
        return replace(item, state="已导出", handled=sum(r.selected for p in pages for r in p.regions),
                       kept=sum(r.candidate and not r.selected for p in pages for r in p.regions),
                       note="", page_index=None)

    if text_review is None:
        selected, kept = detect(doc), {}
    else:
        doc, selected, kept = text_review
    progress("识别中文实体")
    predictions = entities(doc)
    hits = {}
    for key in doc.fields:
        retained = kept.get(key, ())
        extra = []
        for hit in predictions[key]:
            if any(k.start <= hit.start and hit.end <= k.end for k in retained):
                continue
            if any(hit.start < k.end and k.start < hit.end for k in retained):
                return replace(item, state="待复核", note="新识别的实体与已保留的文字部分重叠，请核对选区。")
            extra.append(hit)
        hits[key] = merged([*selected[key], *extra])
    count = sum(map(len, hits.values()))
    kept_count = sum(map(len, kept.values()))
    if not count and doc.layout is None:
        return replace(item, state="无待处理项", handled=0, kept=kept_count, note="")
    progress("复检并导出")
    export(doc, hits, replacement, folder)
    return replace(item, state="已导出", handled=count, kept=kept_count, note="")


class Batch:
    def __init__(self, paths):
        self.items = [Item(path) for path in dict.fromkeys(map(Path, paths))]
        self.aliases = Aliases()

    def process(self, indices, folder, replacement, language, progress, active=None, current=None):
        results = {}
        for number, index in enumerate(indices, 1):
            item = self.items[index]
            prefix = f"文件 {number}/{len(indices)} · {item.path.name}\n"
            def update(stage):
                progress(prefix + stage)
            try:
                progress(prefix + "准备处理", (index, None))
                result = process_item(item, folder, replacement, language, update,
                                      **(current if index == active and current else {}))
            except CancelledError:
                break
            except PageCheckError as exc:
                result = replace(item, state="待复核", note=str(exc), page_index=exc.page_index)
            except ReviewError as exc:
                result = replace(item, state="待复核", note=str(exc))
            except OSError:
                result = replace(item, state="处理失败", note="请检查文件、目录权限及可用空间。")
            except Exception:
                result = replace(item, state="处理失败", note="文件处理出现异常，请单独打开重试。")
            results[index] = result
            progress(None, (index, result))
        return results

    def report(self, folder):
        summary = [{"序号": i, "状态": item.state, "已处理": item.handled,
                    "保留": item.kept, "仅人工复核页数": item.manual_pages}
                   for i, item in enumerate(self.items, 1)]
        def verify(data):
            if json.loads(data) != summary:
                raise ReviewError("摘要复检失败。")
        return publish(json.dumps(summary, ensure_ascii=False, indent=2).encode("utf-8"),
                       ".json", folder, None, verify, stem="summary")
