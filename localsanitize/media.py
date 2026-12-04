"""Render pages to RGB, redact pixels, and publish only newly encoded content."""

from dataclasses import dataclass, field
from contextlib import closing
from io import BytesIO
from math import ceil
from pathlib import Path

from . import ocr
from .engine import Document, ReviewError, detect, literal_occurrences, local_path, publish
from .field_rules import ocr_fields

EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp", ".gif")
MAX_PIXELS = 40_000_000


class PageCheckError(ReviewError):
    def __init__(self, page_index, detail):
        self.page_index = page_index
        super().__init__(f"第 {page_index + 1} 页{detail}")


class UncoveredGlyphs(PageCheckError):
    def __init__(self, page_index, boxes):
        self.boxes = boxes
        super().__init__(page_index, f"有 {len(boxes)} 个与已选文字匹配的字框未完全遮盖。")


class UncoveredOCR(PageCheckError):
    def __init__(self, page_index, boxes):
        self.boxes = boxes
        super().__init__(page_index, f" OCR 复检仍有 {len(boxes)} 个词框匹配已选文字。")


def selected_terms(pages):
    return {term for page in pages for region in page.regions if region.selected
            for term in region.terms if term}


def ocr_terms(pages, native_terms):
    return native_terms | {r.label for p in pages for r in p.regions
                           if r.origin == "OCR" and r.selected and r.decided and r.label}


def ocr_targets(pages, native_terms):
    return {ocr.compact(t) for t in ocr_terms(pages, native_terms) if t.strip()}


@dataclass
class Region:
    box: tuple[int, int, int, int]
    label: str
    selected: bool = True
    terms: tuple[str, ...] = ()
    origin: str = "手工"
    decided: bool = False
    partial_word: bool = False

    @property
    def candidate(self):
        return self.origin != "OCR" or bool(self.terms) or self.decided


@dataclass
class Page:
    image: object
    regions: list[Region] = field(default_factory=list)
    language: str = ""
    reviewed: bool = False
    scan_failed: bool = False
    text: str = ""
    glyphs: list = field(default_factory=list)
    has_images: bool = False
    auto_ready: bool = False
    bulk_note: str = ""
    ocr_review_boxes: tuple = ()

    @property
    def ready(self):
        return self.reviewed or self.auto_ready

    def invalidate(self):
        self.reviewed = self.auto_ready = False
        self.bulk_note = ""
        self.ocr_review_boxes = ()

    def match_text(self, words=()):
        hits = detect(Document({"正文": self.text}, ".txt", False), words)["正文"]
        self.add_text_hits(hits)
        self.invalidate()

    def match_entities(self):
        from .entities import entities
        if not self.text.strip():
            raise ReviewError("本页没有可定位的 PDF 文字层。可使用本地 OCR 或手工框选。")
        hits = entities(Document({"正文": self.text}, ".txt", False))["正文"]
        return self.add_text_hits(hits, require_all_glyphs=True)

    def add_text_hits(self, hits, *, require_all_glyphs=False):
        existing = {r.box: r for r in self.regions if r.origin == "文本层"}
        kept = [r.box for r in existing.values() if r.decided and not r.selected]
        added = missing = 0
        for hit in hits:
            term = self.text[hit.start:hit.end]
            glyphs = self.glyphs[hit.start:hit.end]
            if require_all_glyphs and any(not box and not char.isspace() for char, box in zip(term, glyphs, strict=True)):
                missing += 1
                continue
            boxes = [b for b in glyphs if b]
            if boxes:
                box = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                       max(b[2] for b in boxes), max(b[3] for b in boxes))
                if box in existing:
                    continue
                region = Region(box, f"{hit.reason} · {term}", True, (term,), "文本层")
                if any(x < box[2] and box[0] < r and y < box[3] and box[1] < b for x, y, r, b in kept):
                    region.selected = False
                self.regions.append(region)
                existing[box] = region
                added += 1
            else:
                missing += 1
        if added or missing:
            self.invalidate()
        return added, missing

    def scan(self, language, words=()):
        self.invalidate()
        self.scan_failed = True
        lines = ocr.recognize(self.image, language)
        self.apply_ocr([group for line in lines for group in ocr_fields(line)], language, words)

    def apply_ocr(self, groups, language, words, entity_hits=None):
        regions = []
        for n, line in enumerate(groups):
            labels = [[] for _ in line]
            covered = [False] * len(line)
            for separator in (" ", ""):
                text = separator.join(word.text for word in line)
                hits = detect(Document({"行": text}, ".txt", False), words, ocr=True)["行"]
                if separator == "" and entity_hits is not None:
                    hits.extend(entity_hits.get(n, ()))
                cursor = 0
                for i, word in enumerate(line):
                    end = cursor + len(word.text)
                    for hit in hits:
                        if hit.start < end and cursor < hit.end:
                            labels[i].append(text[hit.start:hit.end])
                            if hit.start <= cursor and end <= hit.end:
                                covered[i] = True
                    cursor = end + len(separator)
            for word, terms, full in zip(line, labels, covered):
                regions.append(Region(word.box, word.text, full, tuple(dict.fromkeys(terms)), "OCR",
                                      partial_word=bool(terms) and not full))
        self.regions = [r for r in self.regions if r.origin != "OCR"] + regions
        self.language = language
        self.scan_failed = False

    def preview(self):
        image = self.image.copy()
        for region in self.regions:
            if region.selected:
                x1, y1, x2, y2 = region.box
                if not (0 <= x1 < x2 <= image.width and 0 <= y1 < y2 <= image.height):
                    raise ReviewError("有选区超出本页，请重新框选。")
                image.paste((0, 0, 0), region.box)
        return image

    def check_text_coverage(self, image, terms):
        """Locate visible matching glyphs and report matches with missing positions."""
        boxes = set()
        missing = False
        for term in terms:
            for start, end in literal_occurrences(self.text, term):
                for char, box in zip(term, self.glyphs[start:end], strict=True):
                    if box:
                        boxes.add(box)
                    elif not char.isspace():
                        missing = True
        visible = (box for box in boxes if image.crop(box).getbbox() is not None)
        return sorted(visible, key=lambda b: (b[1], b[0], b[3], b[2])), missing

    def uncovered_glyphs(self, image, terms):
        visible, _ = self.check_text_coverage(image, terms)
        return visible


def _budget(width, height, count, total):
    total += width * height
    if min(width, height) < 1 or total > MAX_PIXELS or count > 150:
        raise ReviewError("文件超出单次复核上限（150 页、总计 4000 万像素）。")
    return total


def _render_pdf(data, scale, *, read_text=False):
    import pypdfium2 as pdfium
    pages = []
    total = 0
    characters = 0
    with pdfium.PdfDocument(data) as pdf:
        if pdfium.raw.FPDF_GetSecurityHandlerRevision(pdf) >= 0:
            raise ReviewError("加密 PDF 无法完整复核，请选择未加密的本地副本。")
        for i in range(len(pdf)):
            with closing(pdf[i]) as page:
                w, h = page.get_size()
                total = _budget(ceil(w * scale), ceil(h * scale), i + 1, total)
                with closing(page.render(scale=scale, draw_annots=True)) as bitmap:
                    review = Page(bitmap.to_pil().convert("RGB"))
                    if read_text:
                        review.has_images = next(page.get_objects(filter=[pdfium.raw.FPDF_PAGEOBJ_IMAGE]), None) is not None
                        with closing(page.get_textpage()) as textpage:
                            count = textpage.count_chars()
                            characters += count
                            if characters > 200_000:
                                raise ReviewError("PDF 文字超过 20 万字符，无法逐字定位。")
                            converter = bitmap.get_posconv(page)
                            chars = []
                            for j in range(count):
                                code = pdfium.raw.FPDFText_GetUnicode(textpage, j)
                                char = chr(code) if 0 < code <= 0x10ffff and not 0xd800 <= code <= 0xdfff else "�"
                                chars.append(char)
                                box = None
                                if not char.isspace():
                                    l, b, r, t = textpage.get_charbox(j)
                                    x, y = converter.to_bitmap(l, b)
                                    a, z = converter.to_bitmap(r, t)
                                    rect = (max(0,min(x,a)-2), max(0,min(y,z)-2),
                                            min(bitmap.width,max(x,a)+2), min(bitmap.height,max(y,z)+2))
                                    if rect[0] < rect[2] and rect[1] < rect[3]:
                                        box = rect
                                review.glyphs.append(box)
                            review.text = "".join(chars)
                            review.match_text()
                    pages.append(review)
    return pages


def open_pages(path):
    path = local_path(path)
    if path.stat().st_size > 64 * 1024 * 1024:
        raise ReviewError("图像与 PDF 单文件上限为 64 MiB。")
    try:
        from PIL import Image, ImageOps
        if path.suffix.lower() == ".pdf":
            pages = _render_pdf(path.read_bytes(), 2, read_text=True)
        else:
            pages = []
            total = 0
            with Image.open(path, formats=("PNG", "JPEG", "TIFF", "WEBP", "BMP", "GIF")) as image:
                for i in range(getattr(image, "n_frames", 1)):
                    image.seek(i)
                    total = _budget(*image.size, i + 1, total)
                    rgba = ImageOps.exif_transpose(image).convert("RGBA")
                    # Composite transparency before export to discard invisible RGB.
                    clean = Image.new("RGB", rgba.size, "white")
                    clean.paste(rgba, mask=rgba.getchannel("A"))
                    pages.append(Page(clean))
        if not pages:
            raise ReviewError("文件没有可显示的页面。")
        return pages
    except ImportError:
        raise ReviewError("缺少图像或 PDF 组件，请按 README 准备离线环境。") from None
    except ReviewError:
        raise
    except Exception:
        raise ReviewError("图像或 PDF 解析失败，请检查格式、密码和文件完整性。") from None


def _pdf_bytes(images):
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
    writer = PdfWriter()
    writer.metadata = None
    for image in images:
        width, height = image.size
        page = writer.add_blank_page(width / 2, height / 2)
        pixels = DecodedStreamObject()
        pixels.set_data(image.tobytes())
        stream = pixels.flate_encode()
        stream.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                       NameObject("/Width"): NumberObject(width), NameObject("/Height"): NumberObject(height),
                       NameObject("/ColorSpace"): NameObject("/DeviceRGB"), NameObject("/BitsPerComponent"): NumberObject(8)})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/XObject"): DictionaryObject({
            NameObject("/PageImage"): writer._add_object(stream)})})
        content = DecodedStreamObject()
        content.set_data(f"q {width / 2} 0 0 {height / 2} 0 0 cm /PageImage Do Q".encode("ascii"))
        page.replace_contents(content)
    buf = BytesIO()
    writer.write(buf)
    return buf.getvalue()


def export_pages(source, pages, folder):
    from PIL import Image
    source = Path(source)
    if not pages or not all(p.ready for p in pages):
        raise ReviewError("仍有待复核页面，请先运行全文一键脱敏或确认待复核页。")
    images = [p.preview() for p in pages]
    use_pdf = source.suffix.lower() == ".pdf" or len(pages) > 1
    if use_pdf:
        data = _pdf_bytes(images)
    else:
        buf = BytesIO()
        images[0].save(buf, format="PNG")
        data = buf.getvalue()
    native_terms = selected_terms(pages)
    terms = ocr_targets(pages, native_terms)
    scan_languages = {p.language for p in pages if p.language}

    def verify(saved):
        if use_pdf:
            from pypdf import PdfReader
            pdf = PdfReader(BytesIO(saved), strict=True)
            if len(pdf.pages) != len(pages) or pdf.attachments or pdf.metadata or pdf.xmp_metadata:
                raise ReviewError("PDF 结构复检失败。")
            for page in pdf.pages:
                if page.extract_text() or "/Annots" in page or len(page.images) != 1:
                    raise ReviewError("PDF 检出额外内容层。")
            decoded = [p.image for p in _render_pdf(saved, 2)]
        else:
            with Image.open(BytesIO(saved)) as result:
                if result.format != "PNG" or result.n_frames != 1 or result.info:
                    raise ReviewError("图像结构或元数据复检失败。")
                decoded = [result.copy()]
        for i, (actual, expected, page) in enumerate(zip(decoded, images, pages, strict=True), 1):
            if actual.size != expected.size or actual.tobytes() != expected.tobytes():
                raise ReviewError(f"第 {i} 页像素复检失败。")
            uncovered, missing = page.check_text_coverage(actual, native_terms)
            if uncovered:
                raise UncoveredGlyphs(i - 1, uncovered)
            if missing and page.auto_ready:
                raise PageCheckError(i - 1, "有已选文字缺少字框，请在原图检查并补选。")
            # A value selected on one page can also occur on an unscanned page.
            languages = scan_languages if terms else ([page.language] if page.language else [])
            try:
                boxes = ocr.residual_boxes(actual, languages, terms)
            except ReviewError as exc:
                raise PageCheckError(i - 1, f"导出复检未完成。{exc}") from None
            if boxes:
                raise UncoveredOCR(i - 1, boxes)
    return publish(data, ".pdf" if use_pdf else ".png", folder, source, verify)
