from __future__ import annotations

import os
import queue
import re
import threading
import tkinter as tk
from collections import Counter
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from subtitle_core import APPROXIMATE_RELEASE, DOWNLOADED, EXISTING, FAILED, NOT_REVIEWED, NO, UNKNOWN, YES, Record
from subtitle_core import inspect_folder, search_and_download
from subtitle_credentials import CredentialStore
from subtitle_recycle import find_subtitles, recycle_subtitles
from subtitle_providers import SubDL, Subf2m, SubSource
from subtitle_report import export_report


BACKGROUND = "#101c2d"
PANEL = "#192a3d"
EDGE = "#34485e"
INK = "#f3f7fc"
MUTED = "#afc0d3"
TEAL = "#63e1c0"
AMBER = "#ffd18b"
RED = "#ffaaa8"
FONT = "Tahoma"
SITES = ("SubSource", "SubDL", "Subf2m")
KEY_FIELDS = {"SubSource": "SUBSOURCE_API_KEY", "SubDL": "SUBDL_API_KEY"}


class SubtitleApp:
    def __init__(self, window: tk.Tk):
        self.window = window
        self.window.title("زیرنویس فارسی فیلم و سریال")
        self.window.geometry("1120x830")
        self.window.minsize(870, 660)
        self.window.configure(background=BACKGROUND)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.busy = False
        self.scan_complete = False
        self.scanned_root: Path | None = None
        self.report_ready = False
        self.report_window: tk.Toplevel | None = None
        self.records: dict[str, Record] = {}
        self.states: dict[str, tuple] = {}
        self.counts = Counter()
        self.path = tk.StringVar()
        self.key_store = None
        self.key_save_job: str | None = None
        self.changed_keys: set[str] = set()
        self.keys = {name: tk.StringVar() for name in KEY_FIELDS}
        key_status = self.load_keys()
        self.configure_styles()
        self.build()
        self.key_status.configure(text=key_status)
        for name, field in self.keys.items():
            field.trace_add("write", lambda *_args, name=name: self.schedule_key_save(name))
        self.path.trace_add("write", self.recheck_actions)
        self.window.after(60, self.read_events)

    def load_keys(self) -> str:
        load_error = False
        try:
            self.key_store = CredentialStore()
        except OSError:
            load_error = True
        for name, env in KEY_FIELDS.items():
            key = None
            if self.key_store is not None:
                try:
                    key = self.key_store.read(name)
                except (OSError, ValueError):
                    load_error = True
            self.keys[name].set(key if key is not None else os.environ.get(env, ""))
        return ("دسترسی به کلیدهای ذخیره‌شده ممکن نبود" if load_error
                else "کلیدهای واردشده در حساب ویندوز ذخیره می‌شوند")

    def schedule_key_save(self, name: str):
        self.changed_keys.add(name)
        if self.key_save_job is not None:
            self.window.after_cancel(self.key_save_job)
        self.key_save_job = self.window.after(550, self.save_keys)

    def save_keys(self):
        if self.key_save_job is not None:
            self.window.after_cancel(self.key_save_job)
            self.key_save_job = None
        if not self.changed_keys:
            return
        if self.key_store is not None:
            for name in tuple(self.changed_keys):
                try:
                    self.key_store.save(name, self.keys[name].get().strip())
                except (OSError, ValueError):
                    continue
                self.changed_keys.remove(name)
        if self.changed_keys:
            self.key_status.configure(text="ذخیره در حساب ویندوز ممکن نبود؛ کلیدها در این اجرا قابل استفاده‌اند", fg=AMBER)
        else:
            self.key_status.configure(text="تغییرات کلیدها در حساب ویندوز ثبت شد", fg=TEAL)

    def paste_api_key(self, field: ttk.Entry, *, replace: bool = False) -> str:
        try:
            key = field.clipboard_get().strip()
        except tk.TclError:
            key = ""
        if not key:
            self.key_status.configure(text="متنی برای چسباندن در کلیپ‌بورد نیست", fg=AMBER)
            return "break"
        if replace:
            field.delete(0, tk.END)
        elif field.selection_present():
            field.delete(tk.SEL_FIRST, tk.SEL_LAST)
        field.insert(tk.INSERT, key)
        return "break"

    def configure_styles(self):
        style = ttk.Style(self.window)
        style.theme_use("clam")
        style.configure("TButton", font=(FONT, 10, "bold"), padding=(13, 7), background="#314961",
                        foreground=INK, bordercolor=EDGE, focuscolor=TEAL)
        style.map("TButton", background=[("active", "#405e78"), ("disabled", "#253548")],
                  foreground=[("disabled", "#889aaf")])
        style.configure("Primary.TButton", background=TEAL, foreground="#102934")
        style.map("Primary.TButton", background=[("active", "#8ae9d1"), ("disabled", "#253548")],
                  foreground=[("disabled", "#889aaf")])
        style.configure("TEntry", font=(FONT, 10), fieldbackground="#101e30", foreground=INK,
                        bordercolor=EDGE, insertcolor=INK, padding=(7, 5))
        style.configure("Run.Horizontal.TProgressbar", troughcolor="#101e30", background=TEAL,
                        bordercolor=EDGE, lightcolor=TEAL, darkcolor=TEAL, thickness=12)
        style.configure("Treeview", background="#17283a", fieldbackground="#17283a", foreground=INK,
                        rowheight=30, font=(FONT, 9), bordercolor=EDGE)
        style.configure("Treeview.Heading", background="#2a435b", foreground=INK,
                        font=(FONT, 9, "bold"), padding=(6, 6))
        style.map("Treeview", background=[("selected", "#385a77")], foreground=[("selected", INK)])
        style.map("Treeview.Heading", background=[("active", "#365674")])

    def label(self, parent, text, *, color=INK, background=PANEL, size=10, bold=False):
        return tk.Label(parent, text=text, bg=background, fg=color,
                        font=(FONT, size, "bold" if bold else "normal"), anchor="e")

    def panel(self, parent):
        return tk.Frame(parent, bg=PANEL, highlightthickness=1, highlightbackground=EDGE, padx=14, pady=9)

    def build(self):
        body = tk.Frame(self.window, bg=BACKGROUND, padx=22, pady=15)
        body.pack(fill="both", expand=True)
        self.label(body, "زیرنویس فارسی فیلم و سریال", background=BACKGROUND,
                   size=21, bold=True).pack(fill="x", pady=(0, 10))
        inputs = self.panel(body)
        inputs.pack(fill="x")
        inputs.columnconfigure(1, weight=1)
        self.label(inputs, "پوشهٔ فیلم و سریال", bold=True).grid(row=0, column=2, sticky="e", padx=(12, 0))
        self.path_input = ttk.Entry(inputs, textvariable=self.path, font=(FONT, 10))
        self.path_input.grid(row=0, column=1, sticky="ew")
        self.browse_button = ttk.Button(inputs, text="انتخاب پوشه", command=self.browse)
        self.browse_button.grid(row=0, column=0, padx=(0, 8))
        keybar = tk.Frame(inputs, bg=PANEL)
        keybar.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(7, 0))
        for column in (0, 3):
            keybar.columnconfigure(column, weight=1)
        for column, name in ((0, "SubDL"), (3, "SubSource")):
            field = ttk.Entry(keybar, textvariable=self.keys[name], show="•", font=(FONT, 10))
            field.grid(row=0, column=column, sticky="ew")
            for sequence in ("<<Paste>>", "<Control-v>", "<Control-V>", "<Shift-Insert>"):
                field.bind(sequence, lambda event: self.paste_api_key(event.widget))
            paste_button = ttk.Button(keybar, text="چسباندن",
                                      command=lambda field=field: self.paste_api_key(field, replace=True))
            paste_button.grid(row=0, column=column + 1, padx=(5, 0))
            self.label(keybar, f"کلید {name}", color=MUTED).grid(row=0, column=column + 2, padx=(8, 14))
        self.key_status = self.label(inputs, "", color=MUTED, size=9)
        self.key_status.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(4, 0))

        controls = tk.Frame(body, bg=BACKGROUND)
        controls.pack(fill="x", pady=(10, 9))
        self.scan_button = ttk.Button(controls, text="اسکن", style="Primary.TButton", command=self.scan)
        self.scan_button.pack(side="right")
        self.download_button = ttk.Button(controls, text="دریافت زیرنویس", command=self.download, state="disabled")
        self.download_button.pack(side="right", padx=8)
        self.recycle_button = ttk.Button(controls, text="حذف زیرنویس‌ها", command=self.preview_recycle, state="disabled")
        self.recycle_button.pack(side="right", padx=(0, 8))
        self.stop_button = ttk.Button(controls, text="توقف", command=self.cancel, state="disabled")
        self.stop_button.pack(side="right")
        self.export_button = ttk.Button(controls, text="خروجی اکسل", command=self.export, state="disabled")
        self.export_button.pack(side="left")
        self.download_report_button = ttk.Button(controls, text="گزارش دریافت",
                                                 command=self.show_download_report, state="disabled")
        self.download_report_button.pack(side="left", padx=8)

        overview = tk.Frame(body, bg=BACKGROUND)
        overview.pack(fill="x", pady=(0, 9))
        self.cards = {}
        for title, color in (("ویدئوهای بررسی‌شده", INK), ("فارسی دارد", TEAL),
                             ("فارسی ندارد", RED), ("نامشخص", AMBER), ("دانلودشده", TEAL)):
            card = self.panel(overview)
            card.pack(side="right", fill="x", expand=True, padx=(4, 0))
            self.label(card, title, color=MUTED, size=9).pack(anchor="e")
            number = self.label(card, "۰", color=color, size=19, bold=True)
            number.pack(anchor="e")
            self.cards[title] = number

        activity = self.panel(body)
        activity.pack(fill="x", pady=(0, 9))
        self.phase = self.label(activity, "آماده برای اسکن", bold=True)
        self.phase.pack(fill="x")
        self.progress = ttk.Progressbar(activity, style="Run.Horizontal.TProgressbar", mode="determinate")
        self.progress.pack(fill="x", pady=(5, 5))
        self.current = self.label(activity, "", color=MUTED, size=9)
        self.current.pack(fill="x")
        site_labels = tk.Frame(activity, bg=PANEL)
        site_labels.pack(fill="x", pady=(5, 0))
        self.site_labels = {}
        for name in SITES:
            tag = self.label(site_labels, f"{name}   —", color=MUTED)
            tag.configure(highlightthickness=1, highlightbackground=EDGE, padx=8, pady=4)
            tag.pack(side="right", expand=True, fill="x", padx=(6, 0))
            self.site_labels[name] = tag

        results = tk.Frame(body, bg=BACKGROUND)
        results.pack(fill="both", expand=True)
        results.columnconfigure(0, weight=1)
        results.rowconfigure(0, weight=1)
        columns = ("result", "persian", "any", "episode", "file")
        self.table = ttk.Treeview(results, columns=columns, show="headings", selectmode="browse", height=5)
        for key, title, width in zip(columns, ("نتیجه", "فارسی", "هر زیرنویس", "قسمت", "نام فایل"),
                                     (235, 88, 94, 82, 430)):
            self.table.heading(key, text=title, anchor="e")
            self.table.column(key, width=width, minwidth=66, stretch=key in {"result", "file"}, anchor="e")
        scrollbar = ttk.Scrollbar(results, orient="vertical", command=self.table.yview)
        self.table.configure(yscrollcommand=scrollbar.set)
        self.table.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        for key, color in ((YES, TEAL), (NO, RED), (UNKNOWN, AMBER)):
            self.table.tag_configure(key, foreground=color)
        self.table.bind("<<TreeviewSelect>>", self.show_record)
        self.label(body, "رویدادها", background=BACKGROUND, color=MUTED, size=9,
                   bold=True).pack(fill="x", pady=(7, 2))
        self.log = tk.Text(body, height=3, bg=PANEL, fg=MUTED, font=(FONT, 9), wrap="word",
                           relief="flat", padx=8, pady=4, state="disabled", takefocus=False)
        self.log.tag_configure("rtl", justify="right")
        self.log.pack(fill="x")

    def browse(self):
        chosen = filedialog.askdirectory(parent=self.window, title="پوشهٔ فیلم و سریال", mustexist=True)
        if chosen:
            self.path.set(chosen)

    def selected_root(self) -> Path | None:
        value = self.path.get().strip().strip('"')
        if not value:
            return None
        if os.name == "nt":
            value = re.sub(r"^([a-zA-Z]);(?=[/\\])", r"\1:", value)
        return Path(value).expanduser().resolve()

    def recheck_actions(self, *_):
        try:
            current = self.selected_root()
        except (OSError, RuntimeError, ValueError):
            current = None
        ready = not self.busy and self.scanned_root is not None and self.scanned_root == current
        self.export_button.configure(state="normal" if ready else "disabled")
        self.download_button.configure(state="normal" if ready and self.scan_complete and self.records else "disabled")
        self.download_report_button.configure(state="normal" if ready and self.report_ready else "disabled")
        self.recycle_button.configure(state="normal" if not self.busy and current is not None else "disabled")

    def set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        for widget in (self.path_input, self.browse_button, self.scan_button):
            widget.configure(state=state)
        self.stop_button.configure(state="normal" if busy else "disabled")
        self.recheck_actions()

    def require_folder(self) -> Path | None:
        try:
            root = self.selected_root()
            if root is not None and root.is_dir():
                return root
        except (OSError, RuntimeError, ValueError):
            pass
        messagebox.showwarning("انتخاب پوشه", "یک پوشهٔ معتبر را انتخاب کن.", parent=self.window)
        return None

    def scan(self):
        if self.busy:
            return
        root = self.require_folder()
        if root is None:
            return
        self.close_download_report()
        self.report_ready = False
        self.records.clear()
        self.states.clear()
        self.counts.clear()
        self.update_cards()
        self.table.delete(*self.table.get_children())
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.scanned_root = None
        self.scan_complete = False
        self.begin_operation(root, "در حال پیدا کردن ویدئوها در پوشه و زیرپوشه‌ها")
        threading.Thread(target=self.run_job, args=("scan", root), daemon=True).start()

    def preview_recycle(self):
        if self.busy:
            return
        root = self.require_folder()
        if root is None:
            return
        self.begin_operation(root, "در حال پیدا کردن فایل‌های زیرنویس")
        threading.Thread(target=self.run_recycle, args=(root,), daemon=True).start()

    def run_recycle(self, root: Path, files: dict[Path, os.stat_result] | None = None):
        if files is None:
            try:
                found = find_subtitles(root, self.stop, lambda *event: self.events.put(event))
                self.events.put(("recycle_preview", root, found, ""))
            except OSError as error:
                self.events.put(("recycle_preview", root, {}, str(error)))
        else:
            recycled, failed = recycle_subtitles(root, files, self.stop, lambda *event: self.events.put(event))
            self.events.put(("recycle_done", root, len(files), recycled, failed))

    def confirm_recycle(self, root: Path, files: dict[Path, os.stat_result], error: str):
        if error:
            self.append_log(error)
            self.finish_recycle(root, error)
            return
        if self.stop.is_set():
            self.finish_recycle(root, "بررسی فایل‌های زیرنویس متوقف شد")
            return
        if not files:
            self.finish_recycle(root, "فایل زیرنویسی در پوشه و زیرپوشه‌ها پیدا نشد")
            return
        examples = "\n".join(str(path.relative_to(root)) for path in list(files)[:5])
        confirmed = messagebox.askyesno(
            "حذف زیرنویس‌ها",
            f"{len(files):,} فایل زیرنویس از این پوشه و زیرپوشه‌های آن به سطل بازیافت ویندوز منتقل شوند؟\n\n"
            f"{root}\n\n{examples}",
            parent=self.window, icon="warning", default=messagebox.NO,
        )
        if not confirmed or self.stop.is_set():
            self.finish_recycle(root, "حذف زیرنویس‌ها لغو شد")
            return
        threading.Thread(target=self.run_recycle, args=(root, files), daemon=True).start()

    def recycle_done(self, root: Path, total: int, recycled: set[Path], failed: int):
        if recycled and root == self.scanned_root:
            changed = False
            for record in self.records.values():
                remaining = [(path, lang) for path, lang in record.external if path not in recycled]
                if len(remaining) == len(record.external):
                    continue
                changed = True
                record.external = remaining
                if record.downloaded in recycled:
                    record.downloaded = None
                    record.source = ""
                    record.approximate_release = False
                    record.result = ""
                    record.download_reason = ""
                    record.sites.clear()
                elif record.result == EXISTING and not record.has_persian:
                    record.result = ""
                    record.download_reason = ""
                    record.sites.clear()
                self.record_event(record)
            if changed:
                self.close_download_report()
                self.report_ready = any(record.result for record in self.records.values())
        skipped = total - len(recycled) - failed
        summary = f"منتقل به سطل بازیافت   {len(recycled):,}    خطا   {failed:,}    انجام‌نشده   {skipped:,}"
        self.append_log(summary)
        self.finish_recycle(root, summary, completed=not skipped and not failed)

    def finish_recycle(self, root: Path, phase: str, *, completed: bool = False):
        self.progress.stop()
        self.progress.configure(mode="determinate", maximum=1, value=int(completed))
        self.set_busy(False)
        self.phase.configure(text=phase)
        self.current.configure(text=str(root))

    def download(self):
        if self.download_button.instate(["disabled"]) or self.scanned_root is None:
            return
        root = self.scanned_root
        records = list(self.records.values())
        credentials = {name: value.get().strip() for name, value in self.keys.items()}
        if any(not record.has_persian for record in records) and not all(credentials.values()):
            messagebox.showwarning("کلیدهای API",
                                   "برای دریافت زیرنویس از هر سه سایت، کلیدهای SubSource و SubDL را وارد کن.",
                                   parent=self.window)
            return
        self.save_keys()
        self.close_download_report()
        self.report_ready = False
        self.begin_operation(root, "آماده‌سازی دریافت برای فهرست اسکن‌شده")
        threading.Thread(target=self.run_job, args=("download", root, records, credentials), daemon=True).start()

    def begin_operation(self, root: Path, phase: str):
        self.stop.clear()
        self.set_busy(True)
        self.phase.configure(text=phase)
        self.current.configure(text=str(root))
        self.progress.configure(mode="indeterminate", value=0)
        self.progress.start(14)
        self.reset_sites()

    def run_job(self, operation: str, root: Path, records=(), credentials=None):
        def progress(*event):
            self.events.put(event)

        error = ""
        try:
            if operation == "scan":
                inspect_folder(root, self.stop, progress)
            else:
                providers = [SubSource(credentials["SubSource"]), SubDL(credentials["SubDL"]), Subf2m()]
                search_and_download(records, providers, self.stop, progress)
        except Exception as exc:
            error = f"{type(exc).__name__}   {exc}"
        progress("done", operation, root, self.stop.is_set(), error)

    def cancel(self):
        self.stop.set()
        self.stop_button.configure(state="disabled")
        self.phase.configure(text="در حال توقف پس از پایان کار جاری")

    def set_progress(self, current: int, total: int, text: str, filename: str):
        if self.progress.cget("mode") != "determinate":
            self.progress.stop()
            self.progress.configure(mode="determinate")
        self.progress.configure(maximum=max(total, 1), value=current)
        if not self.stop.is_set():
            self.phase.configure(text=f"{text}   {current:,} از {total:,}")
        self.current.configure(text=filename)

    def reset_sites(self):
        for name, widget in self.site_labels.items():
            widget.configure(text=f"{name}   —", fg=MUTED)

    def append_log(self, value: str):
        self.log.configure(state="normal")
        self.log.insert("end", value + "\n", "rtl")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 600:
            self.log.delete("1.0", "101.0")
        self.log.see("end")
        self.log.configure(state="disabled")

    def update_cards(self):
        values = (len(self.records), self.counts[YES], self.counts[NO], self.counts[UNKNOWN], self.counts["downloads"])
        for card, value in zip(self.cards.values(), values):
            card.configure(text=f"{value:,}")

    def record_event(self, record: Record):
        key = str(record.media.path)
        state = (record.persian_status, record.downloaded is not None)
        previous = self.states.get(key)
        if previous is not None:
            self.counts[previous[0]] -= 1
            self.counts["downloads"] -= previous[1]
        self.counts[state[0]] += 1
        self.counts["downloads"] += state[1]
        self.states[key] = state
        self.records[key] = record
        result = record.result or ("از قبل فارسی دارد" if record.has_persian else "")
        items = (result, record.persian_status, record.any_status, record.media.episode_code, record.media.path.name)
        if self.table.exists(key):
            self.table.item(key, values=items, tags=(record.persian_status,))
        else:
            self.table.insert("", "end", iid=key, values=items, tags=(record.persian_status,))

    def read_events(self):
        for _ in range(220):
            try:
                kind, *data = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "discover":
                folders, count, folder = data
                if not self.stop.is_set():
                    self.phase.configure(text=f"جست‌وجوی پوشه‌ها   {folders:,} پوشه و {count:,} ویدئو")
                self.current.configure(text=folder)
            elif kind == "discover_subtitles":
                folders, count, folder = data
                if not self.stop.is_set():
                    self.phase.configure(text=f"جست‌وجوی زیرنویس‌ها   {folders:,} پوشه و {count:,} فایل")
                self.current.configure(text=folder)
            elif kind == "recycle_preview":
                self.progress.stop()
                self.confirm_recycle(*data)
            elif kind == "recycle":
                index, total, filename = data
                self.set_progress(index, total, "انتقال زیرنویس‌ها به سطل بازیافت", filename)
            elif kind == "recycle_done":
                self.recycle_done(*data)
            elif kind == "inspect":
                index, total, filename = data
                self.set_progress(index, total, "بررسی زیرنویس‌های موجود", filename)
            elif kind == "search":
                index, total, filename = data
                self.reset_sites()
                self.set_progress(index, total, "جست‌وجوی زیرنویس فارسی", filename)
            elif kind == "site":
                name, status = data
                color = RED if status.startswith("خطا:") else TEAL if "گزینهٔ فارسی" in status and "پیدا نشد" not in status else AMBER
                if status.startswith("خطا:"):
                    status = status.split(":", 1)[1].strip()
                self.site_labels[name].configure(text=f"{name}   {status}", fg=color)
            elif kind == "download":
                site, filename = data
                self.phase.configure(text=f"دریافت و بررسی فایل از {site}")
                self.current.configure(text=filename)
            elif kind == "log":
                self.append_log(data[0])
            elif kind == "record":
                self.record_event(data[0])
            elif kind == "done":
                operation, root, stopped, error = data
                completed = not stopped and not error
                if operation == "scan":
                    self.scanned_root = root
                    self.scan_complete = completed
                else:
                    self.report_ready = any(record.result for record in self.records.values())
                self.progress.stop()
                self.progress.configure(mode="determinate", maximum=1, value=int(completed))
                self.set_busy(False)
                action = "اسکن" if operation == "scan" else "دریافت زیرنویس"
                if stopped:
                    phase = f"{action} متوقف شد"
                elif error:
                    phase = f"{action} با خطا پایان یافت"
                else:
                    phase = f"{action} پایان یافت"
                self.phase.configure(text=phase)
                self.current.configure(text=str(root))
                if error:
                    self.append_log(error)
                if operation == "download" and self.report_ready:
                    self.show_download_report()
        self.update_cards()
        self.window.after(65, self.read_events)

    def show_record(self, _event):
        selection = self.table.selection()
        if self.busy or not selection:
            return
        record = self.records.get(selection[0])
        if record is None:
            return
        self.current.configure(text=str(record.media.path))
        self.reset_sites()
        for name, status in record.sites.items():
            self.site_labels[name].configure(text=f"{name}   {status}", fg=RED if status.startswith("خطا:") else TEAL)

    def close_download_report(self):
        if self.report_window is not None:
            self.report_window.destroy()
            self.report_window = None

    def show_download_report(self):
        if self.scanned_root is None or not self.report_ready:
            return
        if self.report_window is not None:
            self.report_window.lift()
            return
        window = tk.Toplevel(self.window)
        self.report_window = window
        window.title("گزارش دریافت زیرنویس فارسی")
        window.geometry("1030x590")
        window.minsize(770, 430)
        window.configure(background=BACKGROUND)
        window.transient(self.window)
        window.protocol("WM_DELETE_WINDOW", self.close_download_report)

        body = tk.Frame(window, bg=BACKGROUND, padx=16, pady=13)
        body.pack(fill="both", expand=True)
        records = [record for record in self.records.values() if record.result]
        counts = Counter(record.result for record in records)
        summary = tk.Frame(body, bg=BACKGROUND)
        summary.pack(fill="x", pady=(0, 8))
        colors = {DOWNLOADED: TEAL, FAILED: RED, EXISTING: MUTED, NOT_REVIEWED: AMBER}
        for status, color in colors.items():
            card = self.panel(summary)
            card.pack(side="right", fill="x", expand=True, padx=(4, 0))
            self.label(card, status, color=color, bold=True).pack(anchor="e")
            self.label(card, f"{counts[status]:,}", size=16, bold=True).pack(anchor="e")

        actions = tk.Frame(body, bg=BACKGROUND)
        actions.pack(fill="x", pady=(0, 8))
        ttk.Button(actions, text="خروجی اکسل", command=self.export).pack(side="left")
        choices = ("همهٔ ویدئوها", *colors)
        initial_filter = FAILED if counts[FAILED] else NOT_REVIEWED if counts[NOT_REVIEWED] else choices[0]
        filter_box = ttk.Combobox(actions, values=choices, state="readonly", justify="right", width=20)
        filter_box.set(initial_filter)
        filter_box.pack(side="right")

        table_frame = tk.Frame(body, bg=BACKGROUND)
        table_frame.pack(fill="both", expand=True)
        columns = ("detail", "status", "video")
        table = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        for key, heading, width in zip(columns, ("دلیل یا منبع دریافت", "نتیجه", "فایل ویدئو"), (400, 140, 440)):
            table.heading(key, text=heading, anchor="e")
            table.column(key, width=width, minwidth=105, anchor="e", stretch=key != "status")
        for status, color in colors.items():
            table.tag_configure(status, foreground=color)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        ttk.Label(body, text="جزئیات مورد انتخاب‌شده", background=BACKGROUND, foreground=MUTED,
                  anchor="e", padding=(0, 8, 0, 3)).pack(fill="x")
        details = tk.Text(body, height=6, wrap="word", bg=PANEL, fg=INK, font=(FONT, 9),
                          relief="flat", padx=8, pady=4, state="disabled")
        details.tag_configure("right", justify="right")
        details.pack(fill="x")
        by_path = {str(record.media.path): record for record in records}

        def show_detail(_event=None):
            selection = table.selection()
            details.configure(state="normal")
            details.delete("1.0", "end")
            if selection:
                record = by_path[selection[0]]
                lines = [str(record.media.path), record.result]
                if record.download_reason:
                    lines.append(record.download_reason)
                if record.result == DOWNLOADED and record.downloaded:
                    lines.extend((f"منبع دریافت   {record.source}", f"زیرنویس   {record.downloaded}"))
                    if record.approximate_release:
                        lines.append(f"{APPROXIMATE_RELEASE}   زمان‌بندی ممکن است با ویدئو فرق داشته باشد.")
                lines.extend(f"{name}   {status}" for name, status in record.sites.items())
                details.insert("1.0", "\n".join(lines), "right")
            details.configure(state="disabled")

        def show_rows(_event=None):
            table.delete(*table.get_children())
            for key, record in by_path.items():
                if filter_box.get() not in (choices[0], record.result):
                    continue
                reason = record.download_reason.split("\n", 1)[0]
                if record.result == DOWNLOADED:
                    reason = f"{APPROXIMATE_RELEASE}   {record.source}" if record.approximate_release else record.source
                path = str(record.media.path.relative_to(self.scanned_root))
                table.insert("", "end", iid=key, values=(reason, record.result, path), tags=(record.result,))
            if rows := table.get_children():
                table.selection_set(rows[0])
            show_detail()

        table.bind("<<TreeviewSelect>>", show_detail)
        filter_box.bind("<<ComboboxSelected>>", show_rows)
        show_rows()

    def export(self):
        if self.scanned_root is None:
            return
        destination = filedialog.asksaveasfilename(
            parent=self.window, title="ذخیرهٔ گزارش اکسل", defaultextension=".xlsx",
            initialfile=f"Subtitle-report-{datetime.now():%Y%m%d-%H%M}.xlsx",
            filetypes=[("Excel Workbook", "*.xlsx")],
        )
        if not destination:
            return
        try:
            export_report(Path(destination), self.scanned_root, list(self.records.values()), self.scan_complete)
        except ImportError:
            messagebox.showerror("خروجی اکسل", "برای ساخت گزارش، بستهٔ openpyxl را نصب کن.", parent=self.window)
        except (OSError, ValueError) as error:
            messagebox.showerror("خروجی اکسل", f"ذخیرهٔ گزارش ممکن نشد.\n{error}", parent=self.window)
        else:
            self.append_log(f"گزارش اکسل ذخیره شد   {destination}")
            self.phase.configure(text="گزارش اکسل ذخیره شد")
            self.current.configure(text=destination)

    def close(self):
        self.save_keys()
        if self.busy:
            self.cancel()
            return
        self.window.destroy()


if __name__ == "__main__":
    window = tk.Tk()
    SubtitleApp(window)
    window.mainloop()
