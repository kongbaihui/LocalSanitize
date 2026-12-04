"""Windows OCR reads pixels in memory and uses only installed language packs."""

from bisect import bisect_left, bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil, cos, floor, radians, sin

from .engine import ReviewError, literal_occurrences


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple[int, int, int, int]


def compact(text):
    return "".join(text.casefold().split())


def matching_words(labels, terms):
    """Map normalized text matches back to slices of the original OCR words."""
    tokens = [compact(label) for label in labels]
    text = "".join(tokens)
    ends = []
    offset = 0
    for token in tokens:
        offset += len(token)
        ends.append(offset)
    for term in terms:
        for start, end in literal_occurrences(text, term):
            yield term, bisect_right(ends, start), bisect_left(ends, end) + 1


def residual_boxes(image, scan_languages, terms):
    boxes = set()
    for language in sorted(scan_languages):
        words = [word for line in recognize(image, language) for word in line]
        for _, start, end in matching_words((w.text for w in words), terms):
            boxes.update(w.box for w in words[start:end])
    return sorted(boxes, key=lambda b: (b[1], b[0], b[3], b[2]))


def languages():
    try:
        from winrt.windows.media.ocr import OcrEngine
        return [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
    except (ImportError, OSError, RuntimeError):
        return []


def recognize(image, language):
    # The Windows file and folder dialogs put the Tk thread in an STA. WinRT's
    # blocking get() works on a fresh worker thread. Only plain Word values leave it.
    with ThreadPoolExecutor(max_workers=1) as worker:
        return worker.submit(_recognize, image, language).result()


def _recognize(image, language):
    if language not in languages():
        raise ReviewError("缺少所选的本地 OCR 语言或组件。可逐页手工框选。")
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    if max(image.size) > OcrEngine.max_image_dimension:
        raise ReviewError("本页尺寸超出系统 OCR 上限，请手工复核本页。")
    stage = "创建识别引擎"
    try:
        engine = OcrEngine.try_create_from_language(Language(language))
        if engine is None:
            raise ReviewError("系统无法启用所选 OCR 语言，请检查本机语言组件。")
        stage = "读取页面像素"
        with DataWriter() as writer:
            writer.write_bytes(image.convert("L").tobytes())
            with SoftwareBitmap.create_copy_from_buffer(
                writer.detach_buffer(), BitmapPixelFormat.GRAY8, *image.size
            ) as bitmap:
                stage = "识别页面文字"
                result = engine.recognize_async(bitmap).get()
        # Windows OCR gives deskewed rectangles. Rotate each corner about the
        # original image center before calculating the enclosing pixel region.
        stage = "定位文字选区"
        angle = radians(result.text_angle or 0)
        c, s = cos(angle), sin(angle)
        cx, cy = image.width / 2, image.height / 2
        lines = []
        for line in result.lines:
            words = []
            for word in line.words:
                r = word.bounding_rect
                corners = [(cx + (x-cx)*c - (y-cy)*s, cy + (x-cx)*s + (y-cy)*c)
                           for x in (r.x, r.x+r.width) for y in (r.y, r.y+r.height)]
                xs, ys = zip(*corners)
                box = (max(0, floor(min(xs)) - 3), max(0, floor(min(ys)) - 3),
                       min(image.width, ceil(max(xs)) + 3), min(image.height, ceil(max(ys)) + 3))
                if box[0] >= box[2] or box[1] >= box[3]:
                    raise ReviewError("OCR 选区落在页外，请手工框选本页。")
                words.append(Word(word.text, box))
            if words:
                lines.append(words)
        return lines
    except (RuntimeError, OSError) as exc:
        code = getattr(exc, "winerror", None)
        detail = f"（0x{code & 0xffffffff:08X}）" if isinstance(code, int) else ""
        raise ReviewError(f"Windows OCR 未能{stage}{detail}。可重试或手工复核本页。") from None
