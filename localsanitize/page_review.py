"""Pixel review workspace shared by photographs, scans and PDF pages."""

from concurrent.futures import CancelledError, ThreadPoolExecutor
from math import ceil, floor
from queue import Empty, SimpleQueue
from threading import Event
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import ocr, ui
from .engine import ReviewError, read_utf8
from .media import PageCheckError, Region, UncoveredGlyphs, UncoveredOCR, export_pages, ocr_targets, selected_terms


class PageReview:
    def __init__(self, parent, source, pages, on_saved, on_failed, on_cancelled):
        from PIL import ImageTk
        self.photo_type = ImageTk.PhotoImage
        self.source, self.pages, self.on_saved = source, pages, on_saved
        self.on_failed, self.on_cancelled = on_failed, on_cancelled
        self.win = tk.Toplevel(parent)
        self.win.configure(background=ui.PAPER)
        self.win.title(f"逐页复核 · {source.name}")
        ui.window_size(self.win, 1000, 680)
        self.win.transient(parent)
        self.win.grab_set()
        self.words = ()
        self.preview = tk.BooleanVar()
        self.zoom = tk.StringVar(value="适合窗口")
        self.language = tk.StringVar()
        self.status = tk.StringVar()
        self.show_all = tk.BooleanVar()
        self.visible = []
        self.uncovered = []
        self.drag = None
        self.photo = None
        self.bulk_running = False
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        bar = ttk.Frame(self.win, padding=10)
        bar.pack(fill="x")
        self.selector = ttk.Combobox(bar, state="readonly", width=16)
        self.selector.pack(side="left")
        self.selector.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        zoom = ttk.Combobox(bar, state="readonly", width=9, values=("适合窗口", "100%", "200%"), textvariable=self.zoom)
        zoom.pack(side="left", padx=5)
        zoom.bind("<<ComboboxSelected>>", lambda _: self.draw())
        for label, preview in (("原图", False), ("副本预览", True)):
            ttk.Radiobutton(bar, text=label, variable=self.preview, value=preview, style="Tab.Toolbutton",
                            command=self.draw).pack(side="left")
        ttk.Button(bar, text="左右对比", command=self.compare).pack(side="left", padx=4)
        ttk.Button(bar, text="复检并导出", command=self.save, style="Primary.TButton").pack(side="right")
        ttk.Button(bar, text="确认本页", command=self.confirm).pack(side="right", padx=5)
        self.bulk_button = ttk.Button(bar, text="全文一键脱敏", command=self.redact_all)
        self.bulk_button.pack(side="right")
        body = ttk.Panedwindow(self.win, orient="horizontal")
        body.pack(fill="both", expand=True, padx=10)
        view = ttk.Frame(body)
        side = ttk.Frame(body, style="Surface.TFrame", padding=12)
        body.add(view, weight=4)
        body.add(side, weight=1)
        self.canvas = tk.Canvas(view, background="#e2e6dc", highlightthickness=0)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        view.rowconfigure(0, weight=1)
        view.columnconfigure(0, weight=1)
        for orient in ("horizontal", "vertical"):
            horizontal = orient == "horizontal"
            scroll = ttk.Scrollbar(view, orient=orient, command=lambda *a, h=horizontal: self.scroll(h, *a))
            scroll.grid(row=int(horizontal), column=int(not horizontal), sticky="ew" if horizontal else "ns")
            self.canvas.configure(**{("xscrollcommand" if horizontal else "yscrollcommand"): scroll.set})
        self.canvas.bind("<Configure>", lambda _: self.draw())
        self.canvas.bind("<ButtonPress-1>", self.start)
        self.canvas.bind("<B1-Motion>", self.motion)
        self.canvas.bind("<ButtonRelease-1>", self.finish)
        ttk.Label(side, text="本页选区", style="Section.Surface.TLabel").pack(anchor="w", pady=(0, 10))
        ttk.Label(side, text="OCR 语言", style="Note.Surface.TLabel").pack(anchor="w", pady=(0, 4))
        installed = ocr.languages()
        langs = ttk.Combobox(side, values=installed, textvariable=self.language, state="readonly", width=16)
        langs.pack(fill="x")
        if installed:
            self.language.set(next((v for v in installed if v.startswith("zh")), installed[0]))
        ocr_button = ttk.Button(side, text="识别本页文字", command=self.scan)
        ocr_button.pack(fill="x", pady=4)
        if not installed:
            ocr_button.state(["disabled"])
            ttk.Label(side, text="缺少本地 OCR，可手工框选。", style="Note.Surface.TLabel").pack(anchor="w")
        ttk.Button(side, text="加载识别词典…", command=self.dictionary).pack(fill="x")
        self.ner_button = ttk.Button(side, text="识别文字层中文实体", command=self.tag_entities)
        self.ner_button.pack(fill="x", pady=(4, 0))
        ttk.Checkbutton(side, text="显示未命中的 OCR 文字", variable=self.show_all,
                        command=self.refresh).pack(anchor="w", pady=(5, 0))
        results = ttk.Frame(side)
        results.pack(fill="both", expand=True, pady=6)
        self.listing = tk.Listbox(results, width=25, exportselection=False, selectmode="extended",
                                  relief="flat", highlightthickness=1, highlightbackground=ui.LINE, highlightcolor=ui.GREEN)
        scroll = ttk.Scrollbar(results, command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.listing.pack(side="left", fill="both", expand=True)
        self.listing.bind("<Double-Button-1>", lambda _: self.toggle())
        self.listing.bind("<space>", lambda _: self.toggle())
        self.listing.bind("<<ListboxSelect>>", self.select_regions)
        self.listing.bind("<Delete>", self.remove_selected_boxes)
        self.win.bind("<Control-z>", self.undo_box)
        self.remove_button = ttk.Button(side, text="移除手工框", command=self.remove_selected_boxes)
        self.remove_button.pack(side="bottom", fill="x", before=results)
        self.cover_button = ttk.Button(side, text="补遮本页提示位置", command=self.cover_uncovered)
        ttk.Button(side, text="切换遮除 / 保留", command=self.toggle).pack(side="bottom", fill="x", before=results)
        status = ttk.Label(self.win, textvariable=self.status, style="Quiet.TLabel", padding=10)
        status.pack(side="bottom", fill="x", before=body)
        status.bind("<Configure>", lambda event: status.configure(wraplength=max(1, event.width - 20)))
        self.update_selector(0)
        self.refresh()

    @property
    def page(self):
        return self.pages[self.selector.current()]

    def compare(self):
        from .comparison import compare_page
        compare_page(self.win, self.page, self.selector.current() + 1)

    def update_selector(self, index):
        self.selector.configure(values=[f"第 {i} 页 · {'已自动处理' if p.auto_ready else '已人工确认' if p.reviewed else '待复核'}"
                                        for i, p in enumerate(self.pages, 1)])
        self.selector.current(index)

    def refresh(self):
        self.drag = None
        self.uncovered = self.page.ocr_review_boxes
        if self.uncovered:
            self.cover_button.pack(side="bottom", fill="x", before=self.remove_button)
        else:
            self.cover_button.pack_forget()
        self.ner_button.state(["!disabled" if self.page.text.strip() else "disabled"])
        self.update_selector(self.selector.current())
        self.listing.delete(0, "end")
        self.remove_button.state(["disabled"])
        self.visible = [i for i,r in enumerate(self.page.regions) if r.candidate or self.show_all.get()]
        for i in self.visible:
            r = self.page.regions[i]
            decision = "遮除" if r.selected else "保留" if r.candidate else "未命中"
            if r.partial_word and not r.decided:
                decision = "需手工框选"
            self.listing.insert("end", f"{decision}   {r.label}")
        scan = (f"OCR {self.page.language} 识别出 {sum(r.origin == 'OCR' for r in self.page.regions)} 个词，需人工核对"
                if self.page.language else "本页未做 OCR")
        if self.page.scan_failed:
            scan = ("本次 OCR 未完成，已保留上次的识别结果和选区" if self.page.language
                    else "本页 OCR 未完成，请重试或手工复核")
        if self.page.text:
            scan = "已扫描 PDF 文字层。" + scan
        if any(r.partial_word and not r.decided for r in self.page.regions):
            scan += "。有词框同时包含字段值和其他文字，请在原图框选所需部分"
        if self.page.bulk_note:
            self.status.set(f"{scan}。{self.page.bulk_note}。")
        elif self.uncovered:
            self.status.set("OCR 仍匹配已选文字。请核对红框，或点击「补遮本页提示位置」。")
        else:
            self.status.set(f"{scan}。在原图拖动补选区域，检查签名、人脸及二维码后确认本页。")
        self.draw()

    def draw(self):
        index = self.selector.current()
        if index < 0:
            return
        original = self.page.image
        width, height = original.size
        scale = {"100%": 1, "200%": 2}.get(self.zoom.get())
        if scale is None:
            scale = min(1, max(1, self.canvas.winfo_width()-2)/width, max(1, self.canvas.winfo_height()-2)/height)
        size = (max(1, round(width*scale)), max(1, round(height*scale)))
        self.sx, self.sy = size[0]/width, size[1]/height
        # Only create the visible viewport at high zoom to bound display memory.
        self.canvas.configure(scrollregion=(0, 0, *size))
        left = max(0, min(width-1, floor(self.canvas.canvasx(0)/self.sx)))
        top = max(0, min(height-1, floor(self.canvas.canvasy(0)/self.sy)))
        right = min(width, left + ceil((self.canvas.winfo_width()+2)/self.sx))
        bottom = min(height, top + ceil((self.canvas.winfo_height()+2)/self.sy))
        tile = original.crop((left, top, right, bottom))
        if self.preview.get():
            for r in self.page.regions:
                if r.selected:
                    x, y, end, base = r.box
                    tile.paste((0, 0, 0), (x-left, y-top, end-left, base-top))
        self.photo = self.photo_type(tile.resize((max(1, round(tile.width*self.sx)),
                                                 max(1, round(tile.height*self.sy)))), master=self.win)
        self.canvas.delete("all")
        self.canvas.create_image(left*self.sx, top*self.sy, anchor="nw", image=self.photo)
        if not self.preview.get():
            for region in self.page.regions:
                if region.selected:
                    x, y, r, b = region.box
                    self.canvas.create_rectangle(x*self.sx, y*self.sy, r*self.sx, b*self.sy,
                                                 outline="#ad4800", width=2, dash=(5, 2))
            for index in self.listing.curselection():
                x, y, r, b = self.page.regions[self.visible[index]].box
                self.canvas.create_rectangle(x*self.sx, y*self.sy, r*self.sx, b*self.sy,
                                             outline=ui.GREEN, width=3, tags="active_region")
            for x, y, r, b in self.uncovered:
                if x < right and r > left and y < bottom and b > top:
                    self.canvas.create_rectangle(x*self.sx, y*self.sy, r*self.sx, b*self.sy,
                                                 outline="#b52d34", width=3, tags="uncovered")

    def scroll(self, horizontal, *args):
        (self.canvas.xview if horizontal else self.canvas.yview)(*args)
        self.draw()

    def position(self, event):
        return self.canvas.canvasx(event.x), self.canvas.canvasy(event.y)

    def start(self, event):
        self.drag = None if self.preview.get() else self.position(event)

    def motion(self, event):
        if self.drag:
            self.canvas.delete("drag")
            self.canvas.create_rectangle(*self.drag, *self.position(event), tags="drag", outline="#075da3", width=2)

    def finish(self, event):
        if not self.drag:
            return
        x, y = self.position(event)
        left, right = sorted((x, self.drag[0]))
        top, bottom = sorted((y, self.drag[1]))
        self.drag = None
        box = (max(0, floor(left/self.sx)), max(0, floor(top/self.sy)),
               min(self.page.image.width, ceil(right/self.sx)), min(self.page.image.height, ceil(bottom/self.sy)))
        index = None
        if left == right and top == bottom:
            # Pick the most recently drawn manual box at the point of a click.
            for i in reversed(range(len(self.page.regions))):
                region = self.page.regions[i]
                x0, y0, x1, y1 = region.box
                if region.origin == "手工" and x0 <= left/self.sx < x1 and y0 <= top/self.sy < y1:
                    index = i
                    break
        elif right > left and bottom > top and box[2] > box[0] and box[3] > box[1]:
            index = len(self.page.regions)
            self.page.regions.append(Region(box, "手工选区"))
            self.page.invalidate()
        self.refresh()
        if index is not None:
            row = self.visible.index(index)
            self.listing.selection_set(row)
            self.listing.see(row)
            self.listing.focus_set()
            self.select_regions()

    def selected_boxes(self):
        return [self.visible[i] for i in self.listing.curselection()
                if self.page.regions[self.visible[i]].origin == "手工"]

    def select_regions(self, _event=None):
        self.remove_button.state(["!disabled" if self.selected_boxes() else "disabled"])
        self.draw()

    def remove_boxes(self, indices):
        if indices:
            for i in sorted(indices, reverse=True):
                del self.page.regions[i]
            self.page.invalidate()
            self.refresh()

    def remove_selected_boxes(self, _event=None):
        self.remove_boxes(self.selected_boxes())
        return "break"

    def undo_box(self, _event=None):
        for i in reversed(range(len(self.page.regions))):
            if self.page.regions[i].origin == "手工":
                self.remove_boxes([i])
                break
        return "break"

    def dictionary(self):
        path = filedialog.askopenfilename(parent=self.win, filetypes=[("UTF-8 词典", "*.txt")])
        if path:
            text, _ = read_utf8(path)
            self.words = tuple(w.strip() for w in text.splitlines() if w.strip())
            if self.page.text:
                self.page.match_text(self.words)
                self.refresh()
            self.status.set("词典已载入当前页。图像文字可点击「识别本页文字」应用。")

    def tag_entities(self):
        self.status.set("正在本机识别本页文字层的人名、机构名和地名…")
        self.win.update_idletasks()
        try:
            added, missing = self.page.match_entities()
        finally:
            self.refresh()
        note = f" 有 {missing} 处缺少字框，请对照原页手工框选。" if missing else ""
        self.status.set(f"文字层实体识别完成，新增 {added} 个选区。{note}请复核本页。")

    def scan(self):
        if self.page.language and not messagebox.askokcancel("重新识别", "将重新生成本页 OCR 选区，保留手工框选。", parent=self.win):
            return
        self.status.set("正在本机识别本页…")
        self.win.update_idletasks()
        try:
            self.page.scan(self.language.get(), self.words)
        finally:
            self.refresh()

    def toggle(self):
        for i in self.listing.curselection():
            region = self.page.regions[self.visible[i]]
            region.selected = not region.selected
            region.decided = True
            self.page.invalidate()
        self.refresh()

    def confirm(self):
        if self.page.ocr_review_boxes:
            terms = ocr_targets(self.pages, selected_terms(self.pages))
            languages = {p.language for p in self.pages if p.language}
            if terms:
                boxes = ocr.residual_boxes(self.page.preview(), languages, terms)
                if boxes:
                    self.show_uncovered(self.selector.current(), boxes, from_ocr=True)
                    return
        if any(r.partial_word and not r.decided for r in self.page.regions) and not messagebox.askokcancel(
            "确认混合词框", "有 OCR 词框同时包含敏感值和其他文字。已在原图补选敏感部分，或决定保留吗？", parent=self.win
        ):
            return
        if self.page.scan_failed and not messagebox.askokcancel(
            "确认人工复核", "本页 OCR 未完成。已用原图逐项核对并补选全部需遮除区域吗？", parent=self.win
        ):
            return
        if self.page.text:
            terms = selected_terms(self.pages)
            if terms:
                boxes = self.page.uncovered_glyphs(self.page.preview(), terms)
                if boxes:
                    self.show_uncovered(self.selector.current(), boxes)
                    return
        self.page.invalidate()
        self.page.reviewed = True
        for i, page in enumerate(self.pages):
            if not page.ready:
                self.update_selector(i)
                break
        self.refresh()

    def show_uncovered(self, index, boxes, *, from_ocr=False):
        self.pages[index].invalidate()
        if from_ocr:
            self.pages[index].ocr_review_boxes = tuple(boxes)
        self.update_selector(index)
        self.preview.set(False)
        self.refresh()
        self.uncovered = boxes
        self.cover_button.pack(side="bottom", fill="x", before=self.remove_button)
        self.win.update_idletasks()
        x, y, r, b = boxes[0]
        w, h = self.page.image.size
        self.canvas.xview_moveto(max(0, ((x + r)/2 - self.canvas.winfo_width()/(2*self.sx))/w))
        self.canvas.yview_moveto(max(0, ((y + b)/2 - self.canvas.winfo_height()/(2*self.sy))/h))
        self.draw()
        source = "OCR 词框" if from_ocr else "字框"
        self.status.set(f"第 {index + 1} 页有 {len(boxes)} 个{source}匹配已选文字，位置已标红。"
                        "可补遮提示位置，也可调整原来的遮除决定，再确认本页。")

    def cover_uncovered(self):
        if self.uncovered:
            self.page.regions.extend(Region(box, "手工补遮 · 同文") for box in self.uncovered)
            self.page.invalidate()
            self.refresh()
            self.status.set("已补遮提示位置。请查看副本预览，再确认本页。")

    def redact_all(self):
        from .bulk import prepare_pages
        if self.bulk_running:
            return
        dialog = tk.Toplevel(self.win)
        dialog.title("全文一键脱敏")
        dialog.transient(self.win)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=16)
        body.pack()
        label = ttk.Label(body, text="正在本机识别敏感文字…", width=44)
        label.pack(anchor="w")
        updates = SimpleQueue()
        cancelled = Event()
        def cancel():
            cancelled.set()
            label.configure(text="正在取消，将保留开始前的选区。")
        ttk.Button(body, text="取消", command=cancel).pack(anchor="e", pady=(10, 0))
        dialog.protocol("WM_DELETE_WINDOW", cancel)
        self.win.protocol("WM_DELETE_WINDOW", cancel)
        total = len(self.pages)
        def progress(index, stage):
            if cancelled.is_set():
                raise CancelledError()
            updates.put(f"{stage} · 第 {index + 1} / {total} 页")
        self.bulk_running = True
        pool = ThreadPoolExecutor(max_workers=1)
        job = pool.submit(prepare_pages, self.pages, self.language.get(), self.words, progress)
        def poll():
            if not job.done():
                try:
                    while True:
                        message = updates.get_nowait()
                        if not cancelled.is_set():
                            label.configure(text=message)
                except Empty:
                    pass
                dialog.after(100, poll)
                return
            pool.shutdown(wait=False)
            self.bulk_running = False
            dialog.destroy()
            self.win.grab_set()
            self.win.protocol("WM_DELETE_WINDOW", self.close)
            if cancelled.is_set():
                self.status.set("已取消全文脱敏，保留原有选区。")
                return
            try:
                self.pages = job.result()
            except Exception:
                self.status.set("全文脱敏未完成，保留原有选区。")
                raise
            pending = [i for i, page in enumerate(self.pages) if not page.ready]
            self.update_selector(pending[0] if pending else 0)
            self.preview.set(not pending)
            self.refresh()
            if pending:
                self.status.set(f"{total - len(pending)} 页已自动处理，{len(pending)} 页待复核。"
                                f"第 {pending[0] + 1} 页：{self.page.bulk_note}。")
            else:
                self.status.set(f"全部 {total} 页已运行规则和 Jiagu NER，可直接复检并导出。"
                                "签名、人脸、二维码可在原图补选。")
        dialog.after(50, poll)

    def save(self):
        if not all(p.ready for p in self.pages):
            raise ReviewError("仍有待复核页面，请先运行全文一键脱敏或确认待复核页。")
        folder = filedialog.askdirectory(parent=self.win, mustexist=True, title="选择本机非同步目录")
        if not folder:
            return
        automatic = sum(p.auto_ready for p in self.pages)
        if not messagebox.askokcancel("导出像素副本", f"自动处理 {automatic} 页，人工确认 {len(self.pages) - automatic} 页。"
                                      "副本只保留页面像素。PDF 的文字层、表单、附件、链接及元数据将移除。"
                                      "单帧图像导出 PNG，多页内容导出图像 PDF。已选 OCR 原值将使用本次识别语言逐页复查。请确认目录未同步或共享。", parent=self.win):
            return
        try:
            target = export_pages(self.source, self.pages, folder)
        except (UncoveredGlyphs, UncoveredOCR) as exc:
            self.on_failed()
            self.show_uncovered(exc.page_index, exc.boxes, from_ocr=isinstance(exc, UncoveredOCR))
            self.status.set("副本未导出。" + self.status.get())
            return
        except PageCheckError as exc:
            self.on_failed()
            self.pages[exc.page_index].invalidate()
            self.update_selector(exc.page_index)
            self.preview.set(False)
            self.refresh()
            self.status.set(f"副本未导出。{exc}请核对本页并重新确认。")
            raise
        except (OSError, ReviewError):
            self.on_failed()
            self.status.set("副本未交付。请根据错误提示检查选区或输出目录，再次导出。")
            raise
        handled = sum(r.selected for p in self.pages for r in p.regions)
        kept = sum(not r.selected and r.candidate for p in self.pages for r in p.regions)
        manual = sum(not p.language and not p.auto_ready for p in self.pages)
        self.close(saved=True)
        self.on_saved(target, handled, kept, manual)

    def close(self, saved=False):
        self.win.destroy()
        self.photo = None
        self.pages = []
        if not saved:
            self.on_cancelled()
