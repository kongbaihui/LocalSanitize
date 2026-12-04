"""Prepare reviewable whole-document pixel redactions without publishing a file."""

from dataclasses import replace

from . import ocr
from .engine import Document, ReviewError, detect
from .entities import entities
from .field_rules import ocr_fields
from .media import Region, ocr_targets, ocr_terms, selected_terms


def _overlaps(box, others):
    x, y, r, b = box
    return any(x < right and left < r and y < bottom and top < b for left, top, right, bottom in others)


def _repeat_ocr(page, terms, kept):
    words = [r for r in page.regions if r.origin == "OCR"]
    conflict = False
    for term, start, end in ocr.matching_words((r.label for r in words), terms):
        for region in words[start:end]:
            if _overlaps(region.box, kept):
                conflict = True
            else:
                region.selected = True
                if terms[term] not in region.terms:
                    region.terms += (terms[term],)
    return conflict


def _cover_preview_residuals(page, languages, terms, progress, index):
    kept = [r.box for r in page.regions if r.decided and not r.selected]
    # Re-reading masked pixels can change segmentation. Always check the last repair.
    for attempt in range(4):
        progress(index, "复查遮盖后的页面")
        image = page.preview()
        boxes = ocr.residual_boxes(image, languages, terms)
        if not boxes:
            return
        fixable = [box for box in boxes if not _overlaps(box, kept) and image.crop(box).getbbox()]
        if not fixable or attempt == 3:
            page.ocr_review_boxes = tuple(boxes)
            raise ReviewError("OCR 仍匹配已选文字，请核对红框及保留决定")
        page.regions.extend(Region(box, "OCR 复检补遮", origin="OCR 补遮") for box in fixable)


def prepare_pages(originals, language, words, progress):
    # Work on copies so cancellation and exceptions cannot replace a user's decisions.
    pages = [replace(p, reviewed=False, auto_ready=False, bulk_note="", ocr_review_boxes=(),
                     regions=[replace(r) for r in p.regions if r.origin not in ("全文同文", "OCR 补遮") or r.decided])
             for p in originals]
    problems = [[] for _ in pages]
    ner_counts = [None] * len(pages)
    for first in range(0, len(pages), 8):
        # Share a single isolated NER worker across each small batch of pages.
        fields, scans = {}, {}
        for i in range(first, min(first + 8, len(pages))):
            page = pages[i]
            progress(i, "读取文字")
            if page.text.strip():
                fields[i, -1] = page.text
                try:
                    hits = detect(Document({"正文": page.text}, ".txt", False), words)["正文"]
                    _, missing = page.add_text_hits(hits, require_all_glyphs=True)
                    if missing:
                        problems[i].append("部分规则命中缺少字框")
                except ReviewError as exc:
                    problems[i].append(str(exc))
            if page.has_images or not page.text.strip() or page.language or page.scan_failed:
                lang = page.language or language
                try:
                    if not lang:
                        raise ReviewError("缺少本地 OCR 语言")
                    lines = ocr.recognize(page.image, lang)
                    groups = [group for line in lines for group in ocr_fields(line)]
                    if not groups:
                        raise ReviewError("OCR 未读出文字")
                except ReviewError as exc:
                    page.scan_failed = True
                    problems[i].append(str(exc))
                    continue
                scans[i] = lang, groups
                for n, group in enumerate(groups):
                    fields[i, n] = "".join(w.text for w in group)

        progress(first, "运行本地 Jiagu NER")
        predictions = {}
        if fields:
            try:
                predictions = entities(Document(fields, ".txt", False))
            except ReviewError as exc:
                for i in {k[0] for k in fields}:
                    problems[i].append(str(exc))
        for i in range(first, min(first + 8, len(pages))):
            page = pages[i]
            progress(i, "定位遮盖区域")
            if (i, -1) in predictions:
                hits = predictions[i, -1]
                ner_counts[i] = len(hits)
                _, missing = page.add_text_hits(hits, require_all_glyphs=True)
                if missing:
                    problems[i].append("部分实体缺少字框")
            if i in scans:
                lang, groups = scans[i]
                by_line = {n: predictions[i, n] for n in range(len(groups)) if (i, n) in predictions}
                if by_line:
                    ner_counts[i] = (ner_counts[i] or 0) + sum(map(len, by_line.values()))
                decisions = {(r.box, r.label): r for r in page.regions if r.origin == "OCR" and r.decided}
                try:
                    page.apply_ocr(groups, lang, words, by_line)
                except ReviewError as exc:
                    page.scan_failed = True
                    problems[i].append(str(exc))
                    continue
                for r in page.regions:
                    if r.origin != "OCR":
                        continue
                    prior = decisions.pop((r.box, r.label), None)
                    if prior:
                        r.decided, r.selected = True, prior.selected
                        r.terms = tuple(dict.fromkeys((*r.terms, *prior.terms)))
                    elif r.terms:
                        # Bulk mode covers the whole word box even for a partial match.
                        r.selected = True
                        r.partial_word = False
                if decisions:
                    page.regions.extend(decisions.values())
                    problems[i].append("OCR 词框已变化，请核对之前的决定")
            kept = [r.box for r in page.regions if r.decided and not r.selected]
            for r in page.regions:
                if r.origin == "文本层" and not r.decided:
                    r.selected = True
                if r.selected and _overlaps(r.box, kept):
                    if not r.decided and r.origin != "手工":
                        r.selected = False
                    problems[i].append("选区与已保留的区域重叠")

    terms = ocr_terms(pages, selected_terms(pages))
    compact = {ocr.compact(t): t for t in sorted(terms) if t.strip()}
    for i, page in enumerate(pages):
        progress(i, "检查全文件重复文字")
        kept = [r.box for r in page.regions if r.decided and not r.selected]
        conflict = _repeat_ocr(page, compact, kept) if page.language else False
        if page.text and terms:
            visible, missing = page.check_text_coverage(page.preview(), terms)
            if missing:
                problems[i].append("重复文字缺少字框")
            for box in visible:
                if _overlaps(box, kept):
                    conflict = True
                else:
                    page.regions.append(Region(box, "全文同文", origin="全文同文"))
        if conflict:
            problems[i].append("已保留的位置含有其他选区正在遮除的文字")

    languages = {p.language for p in pages if p.language}
    targets = ocr_targets(pages, selected_terms(pages))
    for i, page in enumerate(pages):
        if languages and targets and not problems[i]:
            try:
                _cover_preview_residuals(page, languages, targets, progress, i)
            except ReviewError as exc:
                problems[i].append(str(exc))
        note = "NER 未完成" if ner_counts[i] is None else f"Jiagu NER 已运行，找到 {ner_counts[i]} 处候选"
        page.bulk_note = "。".join(dict.fromkeys([note, *problems[i]]))
        page.auto_ready = not problems[i] and ner_counts[i] is not None
    return pages
