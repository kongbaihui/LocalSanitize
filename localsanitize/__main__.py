"""Run the local review window with python -m localsanitize."""

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .engine import Document, Hit, ReviewError, TEXT_SUFFIXES, detect, export, merged, output_directory, read_utf8, replace
from .media import EXTENSIONS, open_pages


class ReviewWindow:
    def __init__(self, root):
        self.root = root
        root.title("LocalSanitize · 本地脱敏")
        root.geometry("860x640")
        root.minsize(650, 500)
        self.document = None
        self.hits = {}
        self.kept = set()
        self.keys = []
        self.mode = tk.StringVar(value="原文")
        self.strategy = tk.StringVar(value="掩码")
        self.status = tk.StringVar(value="选择 UTF-8 文本或一层字符串键值型 JSON 配置。")

        frame = ttk.Frame(root, padding=14)
        frame.pack(fill="both", expand=True)
        bar = ttk.Frame(frame)
        bar.pack(fill="x")
        ttk.Button(bar, text="打开文件…", command=self.open_file).pack(side="left")
        ttk.Button(bar, text="导入词典…", command=self.load_words).pack(side="left", padx=6)
        ttk.Label(bar, text="处理方式").pack(side="left", padx=(12, 3))
        strategy = ttk.Combobox(bar, textvariable=self.strategy, values=("掩码", "删除"), state="readonly", width=6)
        strategy.pack(side="left")
        strategy.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        ttk.Button(bar, text="复检并导出…", command=self.save).pack(side="right")
        self.file_label = ttk.Label(frame, text="尚未打开文件")
        self.file_label.pack(anchor="w", pady=(8, 0))

        selector = ttk.Frame(frame)
        selector.pack(fill="x", pady=(14, 4))
        ttk.Label(selector, text="字段").pack(side="left")
        self.field = ttk.Combobox(selector, state="readonly")
        self.field.pack(side="left", fill="x", expand=True, padx=6)
        self.field.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        for label in ("原文", "副本预览"):
            ttk.Radiobutton(selector, text=label, variable=self.mode, value=label, command=self.refresh).pack(side="left")

        content = ttk.Frame(frame)
        content.pack(fill="both", expand=True)
        self.source = tk.Text(content, height=10, wrap="char", exportselection=False, undo=False, state="disabled")
        self.source.tag_configure("marked", background="#ffe2a6", foreground="#222222")
        scroll = ttk.Scrollbar(content, command=self.source.yview)
        self.source.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.source.pack(side="left", fill="both", expand=True)

        review = ttk.Frame(frame)
        review.pack(fill="x", pady=(8, 4))
        ttk.Label(review, text="当前字段命中").pack(side="left")
        ttk.Button(review, text="补选原文选区", command=self.mark_selection).pack(side="right")
        ttk.Button(review, text="切换处理 / 保留", command=self.toggle).pack(side="right", padx=6)
        table = ttk.Frame(frame)
        table.pack(fill="x")
        self.rows = ttk.Treeview(table, columns=("decision", "reason", "offset"), show="headings", height=6)
        for col, title in (("decision", "决定"), ("reason", "识别依据"), ("offset", "字符位置（从 1 起）")):
            self.rows.heading(col, text=title)
            self.rows.column(col, width=140)
        row_scroll = ttk.Scrollbar(table, command=self.rows.yview)
        self.rows.configure(yscrollcommand=row_scroll.set)
        row_scroll.pack(side="right", fill="y")
        self.rows.pack(side="left", fill="x", expand=True)
        self.rows.bind("<<TreeviewSelect>>", self.locate)
        ttk.Label(frame, textvariable=self.status, wraplength=610).pack(anchor="w", pady=(8, 0))

    @property
    def key(self):
        index = self.field.current()
        return self.keys[index] if index >= 0 else None

    @property
    def replacement(self):
        return "[已遮除]" if self.strategy.get() == "掩码" else ""

    def selected(self, key):
        return [hit for hit in self.hits[key] if (key, hit) not in self.kept]

    def open_file(self):
        path = filedialog.askopenfilename(filetypes=[("支持的文件", " ".join("*"+s for s in (*TEXT_SUFFIXES, ".json", ".docx", ".xlsx", *EXTENSIONS)))])
        if not path:
            return
        self.open_path(Path(path))

    def open_path(self, path):
        self.document = None
        self.hits = {}
        self.kept.clear()
        self.keys = []
        self.field.set("")
        self.field.configure(values=())
        self.file_label.configure(text="尚未打开文件")
        self.status.set("正在打开文件。")
        self.refresh()
        if path.suffix.lower() in EXTENSIONS:
            from .page_review import PageReview
            pages = open_pages(path)
            self.status.set(f"已打开 {len(pages)} 页供逐页复核。")
            PageReview(self.root, path, pages, self.media_saved)
            return
        document = Document.open(path)
        self.hits = detect(document)
        self.document = document
        self.keys = list(document.fields)
        self.file_label.configure(text=f"正在复核原件 · {Path(path).name}")
        self.field.configure(values=[f"{i}. {key}" for i, key in enumerate(self.keys, 1)])
        if self.keys:
            self.field.current(0)
        self.mode.set("原文")
        self.refresh()

    def media_saved(self, target, handled, kept, manual):
        self.status.set(f"复检通过 · {target.name}。已处理 {handled} 处，保留 {kept} 处。仅人工复核 {manual} 页。")

    def load_words(self):
        if self.document is None:
            raise ReviewError("请先打开待处理文件。")
        path = filedialog.askopenfilename(filetypes=[("UTF-8 词典（每行一个词）", "*.txt")])
        if not path:
            return
        text, _ = read_utf8(path)
        words = {word.strip() for word in text.splitlines() if word.strip()}
        if not words:
            raise ReviewError("词典中没有可识别的词。")
        dictionary_hits = detect(self.document, words)
        for key in self.keys:
            self.hits[key] = merged(self.hits[key] + dictionary_hits[key])
        self.kept.intersection_update((key, hit) for key in self.keys for hit in self.hits[key])
        self.refresh()

    def refresh(self):
        key = self.key
        self.rows.delete(*self.rows.get_children())
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        if key is not None:
            value = self.document.fields[key]
            selected = self.selected(key)
            if self.mode.get() == "原文":
                cursor = 0
                for hit in selected:
                    self.source.insert("end", value[cursor:hit.start], ())
                    self.source.insert("end", value[hit.start:hit.end], "marked")
                    cursor = hit.end
                self.source.insert("end", value[cursor:], ())
            else:
                self.source.insert("end", replace(value, selected, self.replacement))
            for i, hit in enumerate(self.hits[key]):
                decision = "保留" if (key, hit) in self.kept else "处理"
                self.rows.insert("", "end", iid=str(i), values=(decision, hit.reason, f"{hit.start + 1}–{hit.end}"))
        self.source.configure(state="disabled")
        if self.document is not None:
            count = sum(map(len, self.hits.values()))
            self.status.set(f"共 {len(self.keys)} 个字段，待处理 {count - len(self.kept)} 处，保留 {len(self.kept)} 处。"
                            "请人工检查漏检内容。JSON 字段名仅供查看。")

    def locate(self, _event):
        rows = self.rows.selection()
        if rows and self.key is not None and self.mode.get() == "原文":
            hit = self.hits[self.key][int(rows[0])]
            self.source.see(f"1.0 + {hit.start} chars")

    def toggle(self):
        for row in self.rows.selection():
            item = (self.key, self.hits[self.key][int(row)])
            self.kept.symmetric_difference_update((item,))
        self.refresh()

    def mark_selection(self):
        if self.key is None or self.mode.get() != "原文" or not self.source.tag_ranges("sel"):
            raise ReviewError("请在原文中选中要处理的字符。")
        start = len(self.source.get("1.0", "sel.first"))
        end = min(len(self.source.get("1.0", "sel.last")), len(self.document.fields[self.key]))
        if end <= start:
            raise ReviewError("选区为空。")
        hit = Hit(start, end, "人工补选")
        key = self.key
        self.kept.difference_update([(k, h) for k, h in self.kept if k == key and h.start < end and h.end > start])
        self.hits[key] = merged([*self.hits[key], hit])
        self.refresh()

    def save(self):
        if self.document is None:
            raise ReviewError("请先打开待处理文件。")
        selected = {key: self.selected(key) for key in self.keys}
        count = sum(map(len, selected.values()))
        if not count and self.document.layout is None:
            raise ReviewError("请先选择至少一处要处理的内容。")
        folder = filedialog.askdirectory(title="选择仅本机使用的非同步目录", mustexist=True)
        if not folder:
            return
        output_directory(folder)
        detail = {
            ".docx": "将创建纯正文 Word 副本。仅保留预览中的段落文字，表格转为段落。样式、修订、域、图像、页眉页脚、批注及附件均会丢弃。",
            ".xlsx": "将重建 Excel。只保留已显示的单元格原始值和坐标，工作表重命名。隐藏行列或工作表、公式与缓存、格式、图表、批注和链接均会丢弃。",
        }.get(self.document.suffix, "")
        if not messagebox.askokcancel("确认导出", f"将处理 {count} 处，保留 {len(self.kept)} 处。\n{detail}\n"
                                      "请确认已复核各字段，目标目录未启用同步或共享。"):
            return
        target = export(self.document, selected, self.replacement, Path(folder))
        self.status.set(f"复检通过 · 已生成 {target.name}。已处理 {count} 处，保留 {len(self.kept)} 处。"
                        "选中原值残留 0 处，请继续审阅上下文。")


def main():
    root = tk.Tk()

    def show_error(kind, exc, _traceback):
        if isinstance(exc, ReviewError):
            detail = str(exc)
        elif isinstance(exc, OSError):
            detail = "文件操作失败，请检查权限、可用空间和所选本地目录。"
        else:
            detail = "操作失败。请重新打开文件并复核。"
        window.status.set(f"操作未完成 · {detail}")
        messagebox.showerror("操作未完成", detail, parent=root)

    root.report_callback_exception = show_error
    window = ReviewWindow(root)
    root.mainloop()


if __name__ == "__main__":
    main()
