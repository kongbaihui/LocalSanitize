"""Windows OCR reads pixels in memory and uses only installed language packs."""

from dataclasses import dataclass
from math import ceil, cos, floor, radians, sin

from .engine import ReviewError


@dataclass(frozen=True)
class Word:
    text: str
    box: tuple[int, int, int, int]


def languages():
    try:
        from winrt.windows.media.ocr import OcrEngine
        return [lang.language_tag for lang in OcrEngine.available_recognizer_languages]
    except (ImportError, OSError, RuntimeError):
        return []


def recognize(image, language):
    if language not in languages():
        raise ReviewError("缺少所选的本地 OCR 语言或组件。可逐页手工框选。")
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    if max(image.size) > OcrEngine.max_image_dimension:
        raise ReviewError("本页尺寸超出系统 OCR 上限，请手工复核本页。")
    try:
        engine = OcrEngine.try_create_from_language(Language(language))
        with DataWriter() as writer:
            writer.write_bytes(image.convert("L").tobytes())
            with SoftwareBitmap.create_copy_from_buffer(
                writer.detach_buffer(), BitmapPixelFormat.GRAY8, *image.size
            ) as bitmap:
                result = engine.recognize_async(bitmap).get()
        # Windows OCR gives deskewed rectangles. Rotate each corner about the
        # original image center before calculating the enclosing pixel region.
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
        raise ReviewError("本页 OCR 失败，可重试或手工复核。") from exc
