"""Read-only Jiagu Chinese NER inference. Upstream notice in models/jiagu/LICENSE.txt."""

import gzip
import hashlib
import json
from math import log
from pathlib import Path
import re
import sys


ASSETS = Path(__file__).resolve().parent / "models" / "jiagu"
HASHES = {
    "ner.json.gz": "f9248e67fc81868f08ed972fac5d293d5034fdb287254517c13c61cba91ec751",
    "vocab.tsv.gz": "d258725f049f2e8475068081e6b8f7546ca1d8ea1c9f4e19163c48a58e9df7b2",
}
NAMES = {"PER": "人名", "LOC": "地名", "ORG": "机构名"}
LABELS = sorted(["O", *(f"{prefix}-{name}" for name in NAMES for prefix in ("B", "I"))], reverse=True)
HAN = re.compile(r"[\u3400-\u9fff]")
WORD_BLOCK = re.compile(r"[\u4e00-\u9fd5a-zA-Z0-9+#&._%\-]+|.", re.DOTALL)
SENTENCE = re.compile(r"[^。！？；\r\n<>|]{1,4096}")


def resource(name):
    data = (ASSETS / name).read_bytes()
    if hashlib.sha256(data).hexdigest() != HASHES[name]:
        raise ValueError("model checksum mismatch")
    return gzip.decompress(data)


class ChineseNER:
    def __init__(self):
        self.weights = json.loads(resource("ner.json.gz"))
        rows = resource("vocab.tsv.gz").decode("utf-8").splitlines()
        frequencies = {word: int(count) for word, count in (row.split("\t") for row in rows if row)}
        self.unknown = -log(sum(frequencies.values()))
        self.scores = {word: log(count) + self.unknown for word, count in frequencies.items()}
        self.max_word = max(map(len, frequencies))

    def cut(self, text):
        """Jiagu's maximum-probability dictionary segmentation, preserving offsets."""
        for match in WORD_BLOCK.finditer(text):
            block = match[0]
            if len(block) == 1 or not HAN.search(block):
                yield block
                continue
            n = len(block)
            best = [0.0] * (n + 1)
            after = [0] * n
            for i in reversed(range(n)):
                after[i] = i + 1
                best[i] = self.scores.get(block[i], self.unknown) + best[i + 1]
                for j in range(i + 2, min(i + self.max_word, n) + 1):
                    score = self.scores.get(block[i:j])
                    if score is not None and score + best[j] >= best[i]:
                        after[i], best[i] = j, score + best[j]
            i = 0
            while i < n:
                j = after[i]
                if j == i + 1 and block[i].isascii() and block[i].isalnum():
                    while j < n and after[j] == j + 1 and block[j].isascii() and block[j].isalnum():
                        j += 1
                yield block[i:j]
                i = j

    def tag(self, words):
        prev, prev2 = "-START-", "-START2-"
        context = [prev, prev2, *words, "-END-", "-END2-"]
        for i, word in enumerate(words, 2):
            features = (
                "bias", "i suffix " + word[-3:], "i pref1 " + word[0],
                "i-1 tag " + prev, "i-2 tag " + prev2, f"i tag+i-2 tag {prev} {prev2}",
                "i word " + word, f"i-1 tag+i word {prev} {word}",
                "i-1 word " + context[i-1], "i-1 suffix " + context[i-1][-3:],
                "i-2 word " + context[i-2], "i+1 word " + context[i+1],
                "i+1 suffix " + context[i+1][-3:], "i+2 word " + context[i+2],
            )
            scores = dict.fromkeys(LABELS, 0.0)
            for feature in features:
                vector = self.weights.get(feature)
                if vector:
                    for label, weight in vector.items():
                        scores[label] += weight
            prev2, prev = prev, max(LABELS, key=scores.__getitem__)
            yield prev

    def spans(self, value):
        for sentence in SENTENCE.finditer(value):
            if not HAN.search(sentence[0]):
                continue
            words = list(self.cut(sentence[0]))
            cursor = sentence.start()
            start, kind = cursor, ""
            for word, tag in zip(words, self.tag(words), strict=True):
                prefix, _, category = tag.partition("-")
                if prefix != "I" or category != kind:
                    if kind and cursor - start >= 2 and HAN.search(value, start, cursor):
                        yield start, cursor, NAMES[kind]
                    start, kind = cursor, category if prefix == "B" else ""
                cursor += len(word)
            if kind and cursor - start >= 2 and HAN.search(value, start, cursor):
                yield start, cursor, NAMES[kind]


def worker():
    try:
        model = ChineseNER()
    except (OSError, ValueError, EOFError):
        return 2
    rows = []
    total = 0
    for value in json.loads(sys.stdin.buffer.read()):
        hits = []
        for hit in model.spans(value):
            total += 1
            if total > 5000:
                return 1
            hits.append(hit)
        rows.append(hits)
    sys.stdout.buffer.write(json.dumps(rows).encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(worker())
