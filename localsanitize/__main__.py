"""Run the local review window with python -m localsanitize."""

from pathlib import Path
from itertools import islice
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import ocr, ui

from .engine import (Document, Hit, ReviewError, TEXT_SUFFIXES, detect, export, literal_occurrences,
                     mask_middle, merged, output_directory, read_utf8, replace)
from .media import EXTENSIONS, open_pages
from .batch import Aliases, Batch
from .entities import entities

FILE_TYPES = [("支持的文件", " ".join("*"+s for s in (*TEXT_SUFFIXES, ".json", ".docx", ".xlsx", *EXTENSIONS)))]
MANUAL = "人工补选"


class ReviewWindow:
    def __init__(self, root):
        self.root = root
        root.title("LocalSanitize · 本地脱敏")
        ui.window_size(root, 980, 680)
        self.batch = None
        self.active = None
        self.aliases = Aliases()
        self.document = None
        self.media = None
        self.batch_running = False
        self.hits = {}
        self.manual = {}  # Field -> {manual hit: addition number}, including multi-field additions.
        self.addition = 0
        self.row_hits = []
        self.kept = set()
        self.keys = []
        self.mode = tk.StringVar(value="原文")
        self.comparison = None
        self.strategy = tk.StringVar(value="掩码")
        self.status = tk.StringVar()
        ui.style_window(root)
        root.columnconfigure(1, weight=1)
        root.rowconfigure(2, weight=1)

        bar = ttk.Frame(root, padding=(20, 10))
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        ui.wordmark(bar)
        ttk.Frame(bar, width=1, height=19, style="Rule.TFrame").pack(side="left", padx=13)
        ttk.Label(bar, text="本地脱敏", style="Quiet.TLabel").pack(side="left")
        self.file_actions = ttk.Frame(bar)
        ttk.Button(self.file_actions, text="打开文件", command=self.open_file).pack(side="left")
        ttk.Button(self.file_actions, text="批量打开", command=self.start_batch).pack(side="left", padx=(6, 0))
        self.save_button = ttk.Button(self.file_actions, text="复检并导出", command=self.save, style="Primary.TButton")
        ttk.Frame(root, height=1, style="Rule.TFrame").grid(row=1, column=0, columnspan=2, sticky="ew")

        self.sidebar = ttk.Frame(root, padding=(14, 18, 0, 12))
        ttk.Label(self.sidebar, text="批次文件", style="Title.TLabel").pack(anchor="w")
        queue_frame = ttk.Frame(self.sidebar)
        queue_frame.pack(fill="both", expand=True, pady=8)
        self.queue = tk.Listbox(queue_frame, width=19, exportselection=False, relief="flat",
                                highlightthickness=1, highlightbackground=ui.LINE, highlightcolor=ui.GREEN)
        scroll = ttk.Scrollbar(queue_frame, command=self.queue.yview)
        self.queue.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.queue.pack(side="left", fill="both", expand=True)
        self.queue.bind("<Return>", lambda _: self.choose_item())
        self.queue.bind("<Double-Button-1>", lambda _: self.choose_item())
        self.batch_button = ttk.Button(self.sidebar, text="整批脱敏并导出", style="Primary.TButton", command=self.run_batch)
        self.batch_button.pack(fill="x", pady=(0, 5))
        for label, action in (("打开或重试", self.choose_item), ("跳过当前文件", self.skip),
                              ("保存摘要", self.report), ("结束批次", self.end_batch)):
            ttk.Button(self.sidebar, text=label, command=action).pack(fill="x", pady=2)

        self.frame = ttk.Frame(root, padding=(18, 12))
        self.frame.grid(row=2, column=1, sticky="nsew")
        self.frame.rowconfigure(0, weight=1)
        self.frame.columnconfigure(0, weight=1)
        self.build_welcome()
        self.build_workspace()

        footer = ttk.Frame(root, padding=(18, 6))
        footer.grid(row=3, column=0, columnspan=2, sticky="ew")
        footer.columnconfigure(0, weight=1)
        status = ttk.Label(footer, textvariable=self.status, style="Quiet.TLabel", anchor="w")
        status.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        status.bind("<Configure>", lambda event: status.configure(wraplength=max(1, event.width)))
        ttk.Label(footer, text="本机处理  ·  原件只读", style="Quiet.TLabel").grid(row=0, column=1)
        root.bind("<Control-o>", lambda _: self.open_file() if not root.grab_current() else "break")
        root.bind("<Control-z>", self.undo_current)
        self.refresh()
        self.first_open.focus_set()

    def build_welcome(self):
        self.welcome = ttk.Frame(self.frame)
        card = tk.Frame(self.welcome, background=ui.WHITE, highlightbackground=ui.LINE, highlightthickness=1)
        card.place(relx=.5, rely=.48, anchor="center")
        inside = ttk.Frame(card, style="Surface.TFrame", padding=(32, 32))
        inside.pack(fill="x")
        self.illustration = ui.document_illustration(inside)
        copy = ttk.Frame(inside, style="Surface.TFrame")
        copy.pack(side="left", fill="x", expand=True)
        self.welcome_title = ttk.Label(copy, text="开始文件复核", style="Title.Surface.TLabel")
        self.welcome_title.pack(anchor="w")
        self.welcome_note = ttk.Label(copy, style="Note.Surface.TLabel", wraplength=355, justify="left")
        self.welcome_note.pack(anchor="w", pady=(7, 18))
        self.open_choices = ttk.Frame(copy, style="Surface.TFrame")
        self.first_open = ttk.Button(self.open_choices, text="打开文件", style="Hero.Primary.TButton", command=self.open_file)
        self.first_open.pack(side="left")
        ttk.Button(self.open_choices, text="批量打开", command=self.start_batch).pack(side="left", padx=(8, 0))
        ttk.Frame(card, height=1, style="Rule.TFrame").pack(fill="x")
        formats = ttk.Frame(card, style="Surface.TFrame", padding=(32, 12))
        formats.pack(fill="x")
        ttk.Label(formats, text="支持格式", style="Note.Surface.TLabel").pack(side="left", padx=(0, 16))
        ttk.Label(formats, text="文本与配置  /  Word、Excel  /  PDF  /  图像", style="Surface.TLabel").pack(side="left")

        scale = ui.display_scale(self.welcome)
        def resize(event):
            width = min(round(836 * scale), max(1, event.width - 32))
            card.place_configure(width=width)
            if width >= 680 * scale:
                self.illustration.pack(side="right", padx=(18, 0))
            else:
                self.illustration.pack_forget()
        self.welcome.bind("<Configure>", resize)

    def build_workspace(self):
        self.workspace = ttk.Frame(self.frame)
        self.workspace.columnconfigure(0, weight=1)
        self.workspace.rowconfigure(1, weight=1)
        title = ttk.Frame(self.workspace)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        title.columnconfigure(0, weight=1)
        self.file_label = ttk.Label(title, style="Title.TLabel", anchor="w", width=1)
        self.file_label.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(title, text="左右对比", command=self.compare).grid(row=0, column=1, padx=(0, 10))
        ttk.Label(title, text="处理方式", style="Quiet.TLabel").grid(row=0, column=2, padx=(0, 6))
        strategy = ttk.Combobox(title, textvariable=self.strategy, values=("掩码", "删除", "一致替换"),
                                state="readonly", width=8)
        strategy.grid(row=0, column=3)
        strategy.bind("<<ComboboxSelected>>", lambda _: self.refresh())

        body = ttk.Frame(self.workspace)
        body.grid(row=1, column=0, sticky="nsew")
        editor = ttk.Frame(body, padding=12, style="Surface.TFrame")
        editor.columnconfigure(0, weight=1)
        editor.rowconfigure(2, weight=1)
        tabs = ttk.Frame(editor, style="Surface.TFrame")
        tabs.grid(row=0, column=0, columnspan=2, sticky="ew")
        for label in ("原文", "副本预览"):
            ttk.Radiobutton(tabs, text=label, variable=self.mode, value=label, style="Tab.Toolbutton",
                            command=self.refresh).pack(side="left")
        self.mark_button = ttk.Button(tabs, text="补选文字", command=self.mark_selection)
        self.mark_button.pack(side="right")
        self.remove_button = ttk.Button(tabs, text="移除补选", command=self.remove_selected_marks)
        self.remove_button.pack(side="right", padx=(0, 4))
        self.selector = ttk.Frame(editor, style="Surface.TFrame")
        self.selector.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(self.selector, text="字段", style="Note.Surface.TLabel").pack(side="left", padx=(0, 8))
        self.field = ttk.Combobox(self.selector, state="readonly", width=8)
        self.field.pack(side="left", fill="x", expand=True)
        self.field.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        self.source = tk.Text(editor, width=1, height=2, wrap="char", exportselection=False, undo=False,
                              state="disabled", font=(ui.BODY, 11), foreground=ui.INK, background=ui.WHITE,
                              selectbackground=ui.GREEN, selectforeground=ui.WHITE, relief="flat",
                              highlightthickness=1, highlightbackground=ui.LINE, highlightcolor=ui.GREEN,
                              padx=10, pady=8, spacing3=4)
        self.source.tag_configure("marked", background=ui.MARK, foreground=ui.INK)
        scroll = ttk.Scrollbar(editor, command=self.source.yview)
        self.source.configure(yscrollcommand=scroll.set)
        self.source.grid(row=2, column=0, sticky="nsew", pady=(10, 0))
        scroll.grid(row=2, column=1, sticky="ns", pady=(10, 0))

        results = ttk.Frame(body, style="Surface.TFrame", padding=12)
        results.columnconfigure(0, weight=1)
        results.rowconfigure(1, weight=1)
        top = ttk.Frame(results, style="Surface.TFrame")
        top.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.result_title = ttk.Label(top, text="识别结果", style="Section.Surface.TLabel")
        self.result_title.pack(side="left")
        self.toggle_button = ttk.Button(top, text="保留所选", command=self.toggle)
        self.toggle_button.pack(side="right")

        table = self.table = ttk.Frame(results, style="Surface.TFrame")
        table.grid(row=1, column=0, sticky="nsew")
        self.rows = ttk.Treeview(table, columns=("decision", "reason", "offset"), show="headings", height=3)
        for col, label, width in (("decision", "决定", 52), ("reason", "识别依据", 98), ("offset", "字符位置", 72)):
            self.rows.heading(col, text=label, anchor="w")
            self.rows.column(col, width=width, minwidth=40, anchor="w")
        row_scroll = ttk.Scrollbar(table, command=self.rows.yview)
        self.rows.configure(yscrollcommand=row_scroll.set)
        row_scroll.pack(side="right", fill="y")
        self.rows.pack(side="left", fill="both", expand=True)
        self.rows.bind("<<TreeviewSelect>>", self.locate)
        self.rows.bind("<Delete>", self.remove_selected_marks)
        self.no_hits = ttk.Label(results, text="当前字段未检出敏感项", style="Note.Surface.TLabel", anchor="center")
        tools = ttk.Frame(results, style="Surface.TFrame")
        tools.grid(row=2, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(tools, text="导入词典", command=self.load_words).pack(side="left")
        ttk.Button(tools, text="识别中文实体", command=self.tag_entities).pack(side="left", padx=(6, 0))

        wide_layout = None
        scale = ui.display_scale(body)
        def arrange(event):
            nonlocal wide_layout
            wide = event.width >= 790 * scale
            if wide == wide_layout:
                return
            wide_layout = wide
            body.columnconfigure(0, weight=3 if wide else 1)
            body.columnconfigure(1, weight=1 if wide else 0)
            body.rowconfigure(0, weight=3)
            body.rowconfigure(1, weight=0 if wide else 1)
            editor.grid(row=0, column=0, sticky="nsew", padx=(0, 10 if wide else 0))
            results.grid(row=0 if wide else 1, column=1 if wide else 0, sticky="nsew",
                         pady=(0 if wide else 8, 0))
            if wide:
                tools.pack_forget()
                tools.grid(row=2, column=0, sticky="ew", pady=(10, 0))
            else:
                tools.grid_remove()
                tools.pack(in_=top, side="right", padx=(4, 8))
            self.rows.configure(height=3 if wide else 2)
        body.bind("<Configure>", arrange)

    @property
    def key(self):
        index = self.field.current()
        return self.keys[index] if index >= 0 else None

    @property
    def replacement(self):
        if self.strategy.get() == "一致替换":
            return self.batch.aliases if self.batch else self.aliases
        return mask_middle if self.strategy.get() == "掩码" else ""

    def selected(self, key):
        # Decisions belong to individual candidates. Merge only the spans that
        # actually go into the preview and export.
        return merged(hit for hit in (*self.hits[key], *self.manual.get(key, ())) if (key, hit) not in self.kept)

    def compare(self):
        if self.comparison is None:
            from .comparison import TextComparison
            self.comparison = TextComparison(self)
        else:
            self.comparison.win.lift()
            self.comparison.win.focus_set()

    def undo_current(self, event):
        if not self.root.grab_current():
            return self.media.undo_box(event) if self.media else self.undo_mark(event)
        return "break"

    def open_file(self):
        path = filedialog.askopenfilename(filetypes=FILE_TYPES)
        if not path or (self.batch and not self.end_batch()):
            return
        self.open_path(Path(path))

    def clear_document(self):
        if self.media:
            self.media.frame.destroy()
            self.media = None
        self.document = None
        self.hits = {}
        self.manual.clear()
        self.addition = 0
        self.kept.clear()
        self.keys = []
        self.field.set("")
        self.field.configure(values=())
        self.file_label.configure(text="")
        self.refresh()

    def open_path(self, path):
        self.clear_document()
        self.aliases = Aliases()
        self.status.set("正在打开文件。")
        if path.suffix.lower() in EXTENSIONS:
            from .page_review import PageReview
            pages = open_pages(path)
            self.media = PageReview(self.frame, path, pages, self.media_saved, self.save_failed, self.status)
            self.refresh()
            return
        document = Document.open(path)
        self.hits = detect(document)
        self.document = document
        self.keys = list(document.fields)
        self.file_label.configure(text=Path(path).name)
        self.field.configure(values=[f"{i}. {key}" for i, key in enumerate(self.keys, 1)])
        if self.keys:
            self.field.current(0)
        self.mode.set("原文")
        self.refresh()

    def media_saved(self, target, handled, kept, manual):
        self.status.set(f"复检通过 · {target.name}。已处理 {handled} 处，保留 {kept} 处。仅人工复核 {manual} 页。")
        self.export_completed(target, handled, kept, manual)

    def start_batch(self):
        paths = filedialog.askopenfilenames(filetypes=FILE_TYPES)
        if not paths or (self.batch and not self.end_batch()):
            return
        self.batch = Batch(paths)
        self.active = None
        self.clear_document()
        self.sidebar.grid(row=2, column=0, sticky="ns")
        self.sync_queue()
        self.status.set(f"已选择 {len(self.batch.items)} 个文件。可整批导出，也可双击文件复核。")

    def run_batch(self):
        if not self.batch or self.batch_running or (self.media and self.media.bulk_running):
            return
        batch = self.batch
        indices = [i for i, item in enumerate(batch.items) if item.state not in ("已导出", "已跳过", "无待处理项")]
        if not indices:
            self.status.set("本批次没有待处理的文件。")
            return
        folder = filedialog.askdirectory(parent=self.root, title="选择整批副本的本地输出目录", mustexist=True)
        if not folder:
            return
        folder = output_directory(folder)
        detail = f"将处理 {len(indices)} 个文件的全部页面或字段。复检通过后保存到\n{folder}\n\n"
        kinds = {batch.items[i].path.suffix.lower() for i in indices}
        if kinds.intersection(EXTENSIONS):
            detail += "图片导出为 PNG，多页文件及 PDF 导出为图像 PDF。PDF 文字层、链接及附件将移除。签名、人脸等需手工框选。\n"
        if kinds.difference(EXTENSIONS):
            detail += f"文本与 Office 字段使用「{self.strategy.get()}」。\n"
        if kinds.intersection((".docx", ".xlsx")):
            detail += "Word 仅保留正文，表格转为段落；Excel 仅保留可见单元格的值。样式、公式、图片和附件将移除。\n"
        if not messagebox.askokcancel("整批脱敏并导出", detail + "需人工复核的文件会留在队列中。", parent=self.root):
            return
        installed = ocr.languages()
        language = next((v for v in installed if v.startswith("zh")), next(iter(installed), ""))
        current = {}
        if self.media:
            language = self.media.language.get()
            current = dict(pages=self.media.pages, words=self.media.words)
        elif self.document:
            kept = {}
            for key, hit in self.kept:
                kept.setdefault(key, []).append(hit)
            current = dict(text_review=(self.document, {k: self.selected(k) for k in self.keys}, kept))
        replacement, active = self.replacement, self.active
        self.batch_running = True
        def work(progress):
            return batch.process(indices, folder, replacement, language, progress, active, current)
        def update_queue(event):
            index, result = event
            if result is not None:
                batch.items[index] = result
            self.sync_queue(processing=index if result is None else None)
        def finished(job, cancelled):
            self.batch_running = False
            results = job.result()
            if active in results and results[active].state in ("已导出", "无待处理项"):
                self.active = None
                self.clear_document()
            self.sync_queue()
            saved = sum(item.state == "已导出" for item in results.values())
            empty = sum(item.state == "无待处理项" for item in results.values())
            pending = len(results) - saved - empty
            summary = f"已导出 {saved} 个，需复核或失败 {pending} 个，无待处理项 {empty} 个。"
            if cancelled:
                summary += f" 本次未处理 {len(indices) - len(results)} 个。"
            self.status.set(summary)
            title = "整批处理已停止" if cancelled else "整批处理完成" if pending or not saved else "导出成功"
            messagebox.showinfo(title, f"{summary}\n\n输出目录\n{folder}", parent=self.root)
        ui.run_task(self.frame, "整批脱敏并导出", work, finished, update_queue)

    def sync_queue(self, processing=None):
        self.queue.delete(0, "end")
        for i, item in enumerate(self.batch.items):
            state = "处理中" if i == processing else item.state
            self.queue.insert("end", f"{i+1}. {state}  {item.path.name}")
        index = self.active if processing is None else processing
        if index is not None:
            self.queue.selection_set(index)
            self.queue.see(index)

    def activate(self, index):
        self.active = index
        item = self.batch.items[index]
        item.state = "复核中"
        self.sync_queue()
        try:
            self.open_path(item.path)
            if self.media and item.page_index is not None:
                self.media.redact_all(focus_page=item.page_index)
            if item.note:
                self.status.set(item.note)
        except (OSError, ReviewError):
            item.state = "读取失败"
            self.sync_queue()
            raise

    def choose_item(self):
        selected = self.queue.curselection()
        if not selected or not self.batch:
            return
        index = selected[0]
        if self.batch.items[index].state == "已导出":
            self.status.set("该文件已经导出。")
            return
        if self.active == index and (self.document or self.media):
            item = self.batch.items[index]
            if self.media and item.page_index is not None:
                self.media.redact_all(focus_page=item.page_index)
            if item.note:
                self.status.set(item.note)
            return
        if self.active is not None and (self.document or self.media):
            if not messagebox.askokcancel("重新打开文件", "当前尚未导出的复核决定会清除。继续吗？"):
                return
            if self.batch.items[self.active].state == "复核中":
                self.batch.items[self.active].state = "待复核"
        self.activate(index)

    def advance(self):
        self.active = None
        self.clear_document()
        self.sync_queue()
        for i, item in enumerate(self.batch.items):
            if item.state == "待处理":
                self.activate(i)
                return
        self.status.set("批次已遍历。可重试未完成文件，或保存仅含状态和计数的摘要。")

    def skip(self):
        if self.active is not None:
            self.batch.items[self.active].state = "已跳过"
            self.advance()

    def save_failed(self):
        if self.batch and self.active is not None:
            self.batch.items[self.active].state = "导出失败"
            self.sync_queue()

    def show_export_success(self, target):
        messagebox.showinfo("导出成功", f"文件已保存到\n{target}", parent=self.root)

    def export_completed(self, target, handled, kept, manual):
        self.show_export_success(target)
        if self.batch and self.active is not None:
            item = self.batch.items[self.active]
            item.state, item.handled, item.kept, item.manual_pages = "已导出", handled, kept, manual
            self.advance()

    def report(self):
        folder = filedialog.askdirectory(title="保存批次摘要到本机非同步目录", mustexist=True)
        if folder:
            path = self.batch.report(folder)
            self.status.set(f"已保存批次摘要 · {path.name}")
            self.show_export_success(path)

    def end_batch(self):
        if not messagebox.askokcancel("结束批次", "结束后将释放替换映射和复核记录。需要留存计数时请先保存摘要。"):
            return False
        self.batch = self.active = None
        self.clear_document()
        self.queue.delete(0, "end")
        self.sidebar.grid_remove()
        self.status.set("批次已结束。")
        return True

    def tag_entities(self):
        if self.document is None:
            raise ReviewError("请先打开文本或 Office 文件。")
        self.status.set("正在本机识别中文实体…")
        self.root.update_idletasks()
        try:
            candidates = entities(self.document)
        except ReviewError:
            self.status.set("中文实体识别未完成，仍可复核已有结果。")
            raise
        self.add_hits(candidates)
        count = sum(map(len, candidates.values()))
        self.status.set(f"内置模型找到 {count} 处人名、机构名或地名候选。请逐项复核，也可手工补选。")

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
        self.add_hits(detect(self.document, words))

    def add_hits(self, candidates):
        kept_spans = {(key, hit.start, hit.end) for key, hit in self.kept if hit.reason != MANUAL}
        kept = {(key, hit) for key, hit in self.kept if hit.reason == MANUAL}
        for key in self.keys:
            self.hits[key] = merged(self.hits[key] + candidates[key])
            for hit in self.hits[key]:
                if (key, hit.start, hit.end) in kept_spans or any((key, a, b) in kept_spans for a, b in hit.parts):
                    kept.add((key, hit))
        self.kept = kept
        self.refresh()

    def refresh(self):
        key = self.key
        if self.document is not None or self.media or self.batch:
            self.file_actions.pack(side="right")
        else:
            self.file_actions.pack_forget()
        if self.media:
            self.workspace.grid_remove()
            self.welcome.grid_remove()
            self.save_button.pack_forget()
        elif self.document is not None:
            self.welcome.grid_remove()
            self.workspace.grid(row=0, column=0, sticky="nsew")
            self.save_button.pack(side="left", padx=(10, 0))
        else:
            self.workspace.grid_remove()
            self.save_button.pack_forget()
            self.welcome.grid(row=0, column=0, sticky="nsew")
            if self.batch:
                self.welcome_title.configure(text="批次复核")
                self.welcome_note.configure(text="点击左侧「整批脱敏并导出」处理全部文件，或双击一个文件复核。")
                self.open_choices.pack_forget()
            else:
                self.welcome_title.configure(text="开始文件复核")
                self.welcome_note.configure(text="检查文件中的敏感信息，确认后导出脱敏副本。")
                self.open_choices.pack(anchor="w")
        if self.document is not None and (self.document.suffix in (".json", ".xlsx") or len(self.keys) > 1):
            self.selector.grid()
        else:
            self.selector.grid_remove()
        self.mark_button.state(["!disabled" if key is not None and self.mode.get() == "原文" else "disabled"])
        self.rows.delete(*self.rows.get_children())
        self.row_hits = sorted((*self.hits.get(key, ()), *self.manual.get(key, ())))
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
            for i, hit in enumerate(self.row_hits):
                decision = "保留" if (key, hit) in self.kept else "处理"
                self.rows.insert("", "end", iid=str(i), values=(decision, hit.reason, f"{hit.start + 1}–{hit.end}"))
        self.source.configure(state="disabled")
        self.result_title.configure(text=f"识别结果 · {len(self.row_hits)} 项")
        if self.row_hits:
            self.no_hits.grid_remove()
            self.table.grid()
        else:
            self.table.grid_remove()
            self.no_hits.configure(text="当前字段未检出敏感项" if key is not None else "文件没有可复核的字段")
            self.no_hits.grid(row=1, column=0, sticky="nsew")
        self.update_toggle_button()
        if self.comparison is not None:
            self.comparison.refresh()
        if self.document is not None:
            count = sum(map(len, self.hits.values())) + sum(map(len, self.manual.values()))
            self.status.set(f"全文待处理 {count - len(self.kept)} 项，保留 {len(self.kept)} 项。请核对是否有遗漏。"
                            + ("JSON 字段名只读。" if self.document.suffix == ".json" else ""))

    def update_toggle_button(self):
        hits = [self.row_hits[int(row)] for row in self.rows.selection()]
        self.remove_button.state(["!disabled" if any(hit.reason == MANUAL for hit in hits) else "disabled"])
        decisions = {(self.key, hit) in self.kept for hit in hits}
        label = "改为处理" if decisions == {True} else "切换决定" if len(decisions) > 1 else "保留所选"
        self.toggle_button.configure(text=label)
        self.toggle_button.state(["!disabled" if decisions else "disabled"])

    def locate(self, _event):
        self.update_toggle_button()
        rows = self.rows.selection()
        if rows and self.key is not None and self.mode.get() == "原文":
            hit = self.row_hits[int(rows[0])]
            self.source.see(f"1.0 + {hit.start} chars")

    def toggle(self):
        selected = self.rows.selection()
        for row in selected:
            item = (self.key, self.row_hits[int(row)])
            self.kept.symmetric_difference_update((item,))
        self.refresh()
        self.rows.selection_set(selected)
        self.update_toggle_button()

    def mark_selection(self):
        if self.key is None or self.mode.get() != "原文" or not self.source.tag_ranges("sel"):
            raise ReviewError("请在原文中选中要处理的字符。")
        start = len(self.source.get("1.0", "sel.first"))
        end = min(len(self.source.get("1.0", "sel.last")), len(self.document.fields[self.key]))
        if end <= start:
            raise ReviewError("选区为空。")
        term = self.document.fields[self.key][start:end]
        locations = list(islice(((k, a, b) for k, value in self.document.fields.items()
                                 for a, b in literal_occurrences(value, term)), 5001))
        chosen = [(self.key, start, end)]
        if len(locations) > 5000:
            if not messagebox.askokcancel("相同文字过多", "全文有超过 5000 处相同文字。只补选当前这一处吗？",
                                          parent=self.root):
                return
        elif len(locations) > 1:
            all_copies = messagebox.askyesnocancel("补选相同文字", f"当前文件有 {len(locations)} 处完全相同的文字。"
                                                   "一起标为处理吗？选择“否”只补选当前一处。", parent=self.root)
            if all_copies is None:
                return
            if all_copies:
                chosen = locations
        group = self.addition + 1
        added = 0
        for key, a, b in chosen:
            hit = Hit(a, b, MANUAL)
            marks = self.manual.setdefault(key, {})
            if hit not in marks:
                marks[hit] = group
                added += 1
        if added:
            self.addition = group
        current = Hit(start, end, MANUAL)
        self.refresh()
        row = str(self.row_hits.index(current))
        self.rows.selection_set(row)
        self.rows.see(row)
        self.rows.focus_set()
        self.update_toggle_button()
        self.status.set(f"已补选 {added} 处。Ctrl+Z 可撤销本次补选。" if added else
                        "此处已在补选列表中，可调整处理决定或移除。")

    def remove_marks(self, items):
        for key, hit in items:
            del self.manual[key][hit]
            self.kept.discard((key, hit))
        self.refresh()

    def remove_selected_marks(self, _event=None):
        items = [(self.key, self.row_hits[int(row)]) for row in self.rows.selection()]
        manual = [(key, hit) for key, hit in items if hit.reason == MANUAL]
        if manual:
            self.remove_marks(manual)
        return "break"

    def undo_mark(self, _event=None):
        latest = max((group for marks in self.manual.values() for group in marks.values()), default=None)
        if latest is not None:
            self.remove_marks([(key, hit) for key, marks in self.manual.items()
                               for hit, group in marks.items() if group == latest])
        return "break"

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
        try:
            target = export(self.document, selected, self.replacement, Path(folder))
        except (OSError, ReviewError):
            self.save_failed()
            raise
        self.status.set(f"复检通过 · 已生成 {target.name}。已处理 {count} 处，保留 {len(self.kept)} 处。"
                        "选中原值残留 0 处，请继续审阅上下文。")
        self.export_completed(target, count, len(self.kept), 0)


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
