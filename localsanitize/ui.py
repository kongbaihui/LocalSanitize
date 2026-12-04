"""Typography, colors and illustrations for the local review windows."""

import tkinter as tk
from tkinter import font, ttk
from concurrent.futures import CancelledError, ThreadPoolExecutor
from queue import Empty, SimpleQueue
from threading import Event


PAPER = "#f5f4ee"
WHITE = "#fffefa"
INK = "#202e2a"
MUTED = "#53665e"
LINE = "#ccd4c8"
GREEN = "#175441"
PALE = "#e3ecdf"
MARK = "#ffe0a2"
BODY = "Microsoft YaHei UI"


def run_task(parent, title, work, finished, on_event=None):
    """Keep the workspace responsive. Only the UI thread touches Tk widgets."""
    pane = ttk.Frame(parent, padding=20)
    pane.place(x=0, y=0, relwidth=1, relheight=1)
    pane.lift()
    box = ttk.Frame(pane)
    box.place(relx=.5, rely=.45, anchor="center")
    ttk.Label(box, text=title, style="Title.TLabel").pack()
    detail = ttk.Label(box, text="准备中…", wraplength=420)
    detail.pack(pady=10)
    cancelled = Event()
    updates = SimpleQueue()
    def cancel():
        cancelled.set()
        detail.configure(text="正在停止，已保存的副本会保留。")
    button = ttk.Button(box, text="取消处理", command=cancel)
    button.pack()
    button.bind("<Tab>", lambda _: "break")
    button.bind("<Shift-Tab>", lambda _: "break")
    pane.update_idletasks()
    button.focus_set()
    pane.grab_set()
    root = parent.winfo_toplevel()
    original_close = root.protocol("WM_DELETE_WINDOW")
    root.protocol("WM_DELETE_WINDOW", pane.register(cancel))
    def progress(text, event=None):
        if text is not None and cancelled.is_set():
            raise CancelledError()
        updates.put((text, event))
    pool = ThreadPoolExecutor(max_workers=1)
    job = pool.submit(work, progress)
    def poll():
        done = job.done()
        latest = None
        try:
            while True:
                text, event = updates.get_nowait()
                if text is not None:
                    latest = text
                if event is not None and on_event:
                    on_event(event)
        except Empty:
            pass
        if not done:
            if latest is not None and not cancelled.is_set():
                detail.configure(text=latest)
            pane.after(80, poll)
            return
        pool.shutdown(wait=False)
        root.protocol("WM_DELETE_WINDOW", original_close)
        pane.destroy()
        finished(job, cancelled.is_set())
    pane.after(40, poll)


def display_scale(widget):
    return widget.winfo_fpixels("1i") / 96


def window_size(win, width, height):
    scale = display_scale(win)
    available_w = max(480, win.winfo_screenwidth() - 24)
    available_h = max(360, win.winfo_screenheight() - 80)
    win.minsize(min(available_w, round(760 * scale)), min(available_h, round(540 * scale)))
    win.geometry(f"{min(available_w, round(width * scale))}x{min(available_h, round(height * scale))}")


def style_window(root):
    style = ttk.Style(root)
    style.theme_use("clam")
    root.configure(background=PAPER)
    for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont"):
        font.nametofont(name, root=root).configure(family=BODY, size=10)
    style.configure(".", font=(BODY, 10), background=PAPER, foreground=INK,
                    troughcolor=PAPER, bordercolor=LINE, focuscolor=GREEN)
    style.configure("Surface.TFrame", background=WHITE)
    style.configure("Rule.TFrame", background=LINE)
    style.configure("TLabel", background=PAPER)
    style.configure("Surface.TLabel", background=WHITE)
    style.configure("Quiet.TLabel", foreground=MUTED, font=(BODY, 9))
    style.configure("Note.Surface.TLabel", foreground=MUTED, font=(BODY, 10))
    style.configure("Title.Surface.TLabel", foreground=INK, font=(BODY, 26, "bold"))
    style.configure("Title.TLabel", font=(BODY, 16, "bold"))
    style.configure("Section.Surface.TLabel", font=(BODY, 12, "bold"))
    style.configure("Brand.TLabel", font=("Georgia", 16, "bold"))
    style.configure("TButton", background=WHITE, padding=(10, 5), borderwidth=1, width=0,
                    lightcolor=WHITE, darkcolor=WHITE, relief="raised")
    style.map("TButton", background=[("disabled", PAPER), ("pressed", LINE), ("active", PALE)],
              foreground=[("disabled", "#66736a")], bordercolor=[("focus", GREEN), ("active", GREEN)])
    style.configure("Primary.TButton", background=GREEN, foreground=WHITE, bordercolor=GREEN,
                    lightcolor=GREEN, darkcolor=GREEN, focuscolor="white")
    style.map("Primary.TButton", background=[("disabled", LINE), ("pressed", "#123e31"), ("active", "#21694f")],
              foreground=[("disabled", MUTED), ("!disabled", WHITE)])
    style.configure("Hero.Primary.TButton", padding=(20, 7))
    style.configure("Tab.Toolbutton", font=(BODY, 10), padding=(10, 4), background=WHITE, foreground=MUTED)
    style.map("Tab.Toolbutton", background=[("selected", PALE), ("active", PAPER)],
              foreground=[("selected", GREEN)], relief=[("selected", "flat")])
    style.configure("TCombobox", padding=3, arrowsize=12)
    style.map("TCombobox", fieldbackground=[("readonly", WHITE)], foreground=[("readonly", INK)],
              selectbackground=[("readonly", WHITE)], selectforeground=[("readonly", INK)])
    style.configure("Treeview", background=WHITE, fieldbackground=WHITE, foreground=INK,
                    rowheight=font.nametofont("TkDefaultFont", root=root).metrics("linespace") + 10, borderwidth=0)
    style.configure("Treeview.Heading", background=PALE, foreground=MUTED, font=(BODY, 9),
                    padding=(4, 5), relief="flat")
    style.map("Treeview", background=[("selected", GREEN)], foreground=[("selected", WHITE)])
    style.configure("TScrollbar", arrowsize=10, width=11, background=LINE, borderwidth=0,
                    troughcolor=WHITE, gripcount=0)
    root.option_add("*Listbox.background", WHITE)
    root.option_add("*Listbox.foreground", INK)
    root.option_add("*Listbox.font", "TkDefaultFont")
    root.option_add("*Listbox.selectBackground", GREEN)
    root.option_add("*Listbox.selectForeground", WHITE)


def wordmark(parent):
    icon = tk.PhotoImage(master=parent, width=32, height=32)
    icon.put(GREEN, to=(0, 0, 32, 32))
    for y, end in ((9, 25), (15, 20), (21, 25)):
        icon.put(WHITE, to=(7, y, end, y + 2))
    parent.winfo_toplevel().iconphoto(True, icon)
    mark = ttk.Label(parent, image=icon)
    mark.image = icon
    mark.pack(side="left", padx=(0, 9))
    ttk.Label(parent, text="LocalSanitize", style="Brand.TLabel").pack(side="left")


def document_illustration(parent):
    """A synthetic page with redaction marks, drawn entirely on the device."""
    scale = display_scale(parent)
    canvas = tk.Canvas(parent, width=round(216 * scale), height=round(176 * scale),
                       background=PALE, highlightthickness=0, takefocus=0)
    canvas.create_rectangle(66, 25, 166, 159, fill="#bfd1bd", outline="")
    canvas.create_rectangle(58, 18, 158, 151, fill=WHITE, outline=GREEN)
    canvas.create_rectangle(70, 32, 95, 36, fill=GREEN, outline="")
    canvas.create_line(70, 44, 145, 44, fill=LINE)
    for y, line_end, block in ((59, 140, 110), (72, 128, None), (92, 142, 93), (105, 134, 117), (125, 118, None)):
        canvas.create_line(71, y, line_end, y, fill="#92a49a", width=2)
        if block is not None:
            canvas.create_rectangle(block, y - 3, line_end, y + 3, fill=GREEN, outline="")
    canvas.scale("all", 0, 0, scale, scale)
    return canvas
