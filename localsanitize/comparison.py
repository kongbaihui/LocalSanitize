"""Read-only side-by-side views of the original and the current redacted copy."""

from difflib import SequenceMatcher
import tkinter as tk
from tkinter import ttk

from . import markdown_view, ui
from .engine import mask_middle, replacement_runs


def highlight_rendered(left, right):
    """Compare visible lines, including links and cells after Markdown formatting."""
    original = left.get("1.0", "end-1c").split("\n")
    copy = right.get("1.0", "end-1c").split("\n")
    for action, a, b, c, d in SequenceMatcher(None, original, copy).get_opcodes():
        if action == "equal":
            continue
        if b - a != d - c:
            if a < b:
                left.tag_add("change", f"{a + 1}.0", f"{b}.end")
            if c < d:
                right.tag_add("change", f"{c + 1}.0", f"{d}.end")
            continue
        for i, j in zip(range(a, b), range(c, d)):
            old, new = original[i], copy[j]
            head = 0
            limit = min(len(old), len(new))
            while head < limit and old[head] == new[head]:
                head += 1
            tail = 0
            while tail < limit - head and old[-1 - tail] == new[-1 - tail]:
                tail += 1
            for view, row, size in ((left, i, len(old)), (right, j, len(new))):
                view.tag_add("change", f"{row + 1}.0 + {head} chars", f"{row + 1}.0 + {size - tail} chars")
    for view in (left, right):
        view.tag_raise("change")
        view.tag_raise("sel")


def window(parent, title):
    win = tk.Toplevel(parent)
    win.title(title)
    win.configure(background=ui.PAPER)
    ui.window_size(win, 1180, 700)
    win.transient(parent)
    win.bind("<Escape>", lambda _: win.destroy())
    bar = ttk.Frame(win, padding=(16, 10))
    bar.pack(fill="x")
    body = ttk.Frame(win, padding=(12, 0, 12, 12))
    body.pack(fill="both", expand=True)
    body.rowconfigure(0, weight=1)
    panes = []
    for i, label in enumerate(("原件", "脱敏副本")):
        body.columnconfigure(i, weight=1, uniform="pane")
        pane = ttk.Frame(body, padding=9, style="Surface.TFrame")
        pane.grid(row=0, column=i, sticky="nsew", padx=(0, 4) if i == 0 else (4, 0))
        pane.columnconfigure(0, weight=1)
        pane.rowconfigure(1, weight=1)
        ttk.Label(pane, text=label, style="Section.Surface.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 6))
        panes.append(pane)
    return win, bar, panes


class TextComparison:
    def __init__(self, owner):
        self.owner = owner
        self.win, bar, panes = window(owner.root, "左右对比 · LocalSanitize")
        source_format = owner.document.suffix in (".md", ".markdown", ".html", ".htm")
        self.format = tk.StringVar(self.win, value="Markdown 预览" if source_format else "源码")
        for name in ("源码", "Markdown 预览"):
            ttk.Radiobutton(bar, text=name, value=name, variable=self.format, style="Tab.Toolbutton",
                            command=self.refresh).pack(side="left")
        self.sync = tk.BooleanVar(self.win, value=True)
        ttk.Checkbutton(bar, text="同步滚动", variable=self.sync).pack(side="right")
        self.context = ttk.Label(bar, style="Quiet.TLabel")
        self.context.pack(side="left", padx=12)
        self.views = []
        self.key = None
        for i, pane in enumerate(panes):
            view = tk.Text(pane, font=(ui.BODY, 10), width=1, height=1, wrap="char", relief="flat",
                           background=ui.WHITE, foreground=ui.INK, highlightbackground=ui.LINE,
                           highlightthickness=1, padx=9, pady=8, spacing3=3, undo=False)
            self.views.append(view)
            view.grid(row=1, column=0, sticky="nsew")
            scroll = ttk.Scrollbar(pane, command=lambda *args, n=i: self.scroll(n, *args))
            scroll.grid(row=1, column=1, sticky="ns")
            view.configure(yscrollcommand=scroll.set)
            view.bind("<MouseWheel>", lambda e, n=i: self.wheel(e, n))
            view.bind("<KeyRelease>", lambda e, n=i: self.align(n))
            horizontal = ttk.Scrollbar(pane, orient="horizontal", command=view.xview)
            horizontal.grid(row=2, column=0, sticky="ew")
            view.configure(xscrollcommand=horizontal.set)
            view.tag_configure("change", background=ui.PALE if i else ui.MARK, foreground=ui.INK)
        self.win.bind("<Destroy>", self.closed)
        self.refresh()

    def closed(self, event):
        if event.widget == self.win:
            self.owner.comparison = None

    def align(self, index):
        if self.sync.get():
            self.views[1 - index].yview_moveto(self.views[index].yview()[0])

    def scroll(self, index, *args):
        self.views[index].yview(*args)
        self.align(index)

    def wheel(self, event, index):
        steps = max(1, abs(event.delta) // 120)
        self.scroll(index, "scroll", -steps if event.delta > 0 else steps, "units")
        return "break"

    def refresh(self):
        owner = self.owner
        key = owner.key
        if owner.document is None:
            self.win.destroy()
            return
        name = owner.file_label.cget("text")
        self.context.configure(text=f"{name} · {key}" if key else name)
        runs = list(replacement_runs(owner.document.fields[key], owner.selected(key), owner.replacement)) if key else []
        for i, view in enumerate(self.views):
            position = view.yview()[0] if self.key == key else 0
            view.configure(state="normal")
            view.delete("1.0", "end")
            try:
                if self.format.get() == "Markdown 预览":
                    content = "".join(run[i] for run in runs)
                    formatted = content
                    if i and owner.replacement is mask_middle:
                        # NUL is excluded from reviewable input. Protect generated stars
                        # from Markdown emphasis and horizontal-rule parsing in this view.
                        formatted = "".join(new.replace("*", "\x00") if changed else new
                                            for _, new, changed in runs)
                    try:
                        markdown_view.render(view, formatted, html_source=owner.document.suffix in (".html", ".htm"))
                    except (AssertionError, ValueError):
                        view.delete("1.0", "end")
                        view.insert("end", "标记无法解析，以下为源码。\n\n" + content)
                else:
                    for old, new, changed in runs:
                        view.insert("end", new if i else old, ("change",) if changed else ())
            finally:
                view.configure(state="disabled")
            view.yview_moveto(position)
        if self.format.get() == "Markdown 预览":
            highlight_rendered(*self.views)
        self.key = key


def compare_page(parent, page, number):
    from PIL import ImageTk
    preview = page.preview()
    win, bar, panes = window(parent, "页面左右对比 · LocalSanitize")
    ttk.Label(bar, text=f"第 {number} 页", style="Title.TLabel").pack(side="left")
    ttk.Button(bar, text="返回复核", command=win.destroy).pack(side="right")
    for pane, image in zip(panes, (page.image, preview)):
        canvas = tk.Canvas(pane, background=ui.PAPER, width=1, height=1, highlightthickness=0)
        canvas.grid(row=1, column=0, sticky="nsew")
        def fit(event, view=canvas, source=image):
            scale = min(1, event.width / source.width, event.height / source.height)
            size = max(1, round(source.width * scale)), max(1, round(source.height * scale))
            view.photo = ImageTk.PhotoImage(source.resize(size), master=view)
            view.delete("all")
            view.create_image(event.width // 2, event.height // 2, image=view.photo)
        canvas.bind("<Configure>", fit)
    # The editor owns a local grab. Return it after dismissing this read-only view.
    win.grab_set()
    def restore(event):
        if event.widget == win and parent.winfo_exists():
            parent.grab_set()
    win.bind("<Destroy>", restore)
