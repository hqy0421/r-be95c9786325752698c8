"""Tk workbench for reviewing, signing and releasing imposed signatures."""

import argparse
import json
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from .imposition import Stock, placement_fits
from .job import Job
from .manuscript import Page
from .output import export_job, preflight
from .press import CLAMP_SIDES, PRESS_KINDS, PRESS_OPPOSITE_CLAMP, Press, resolve_back_click

SAMPLES = Path(__file__).resolve().parent.parent / "samples"
INK = "#23352d"
PAPER = "#fffdf7"
WASH = "#e6eee7"
BAND = "#355c4d"


class Workbench:
    def __init__(self, root, path, job):
        self.root, self.path, self.job = root, path, job
        self.archived = None
        self.dirty = False
        self.signature = tk.IntVar(value=1)
        self.sheet = tk.IntVar(value=1)
        self.mode = tk.StringVar(value="Front")
        self.feed_view = tk.BooleanVar(value=False)
        self.status = tk.StringVar()
        self.caption = tk.StringVar()

        root.geometry("1110x720")
        root.minsize(870, 500)
        root.protocol("WM_DELETE_WINDOW", self.close)
        style = ttk.Style(root)
        style.configure("Title.TLabel", font=("TkDefaultFont", 17, "bold"))

        commands = ttk.Frame(root, padding=(12, 10))
        commands.pack(fill="x")
        for title, command in (
            ("Open project", self.open_project), ("Save as", self.save),
            ("Paper & fold", self.configure), ("Press & back feed", self.configure_press),
            ("Sign signature", self.sign),
            ("Proof history", self.show_history), ("Preflight", self.inspect),
            ("Export press package", self.export),
        ):
            ttk.Button(commands, text=title, command=lambda action=command: self.run(action)).pack(side="left", padx=(0, 4))

        body = ttk.Panedwindow(root, orient="horizontal")
        body.pack(fill="both", expand=True, padx=12)
        rail, workspace = ttk.Frame(body, padding=(0, 8, 8, 8)), ttk.Frame(body, padding=(8, 8, 0, 8))
        body.add(rail, weight=0)
        body.add(workspace, weight=1)

        ttk.Label(rail, text="Approved manuscript", style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        listing = ttk.Frame(rail)
        listing.pack(fill="both", expand=True)
        self.pages = ttk.Treeview(listing, columns=("position", "title", "revision"), show="headings", selectmode="browse")
        for column, label, width in (("position", "Page", 52), ("title", "Artwork", 188), ("revision", "Rev", 54)):
            self.pages.heading(column, text=label)
            self.pages.column(column, width=width, minwidth=40, stretch=column == "title")
        page_scroll = ttk.Scrollbar(listing, orient="vertical", command=self.pages.yview)
        self.pages.configure(yscrollcommand=page_scroll.set)
        self.pages.pack(side="left", fill="both", expand=True)
        page_scroll.pack(side="right", fill="y")
        self.pages.bind("<<TreeviewSelect>>", self.page_selected)
        ttk.Button(rail, text="Replace selected page", command=lambda: self.run(self.replace)).pack(fill="x", pady=(8, 0))

        ttk.Label(workspace, textvariable=self.caption, style="Title.TLabel").pack(anchor="w", pady=(0, 8))
        selectors = ttk.Frame(workspace)
        selectors.pack(fill="x")
        ttk.Label(selectors, text="Signature").pack(side="left")
        self.signature_box = ttk.Combobox(selectors, textvariable=self.signature, width=4, state="readonly")
        self.signature_box.pack(side="left", padx=(4, 12))
        self.signature_box.bind("<<ComboboxSelected>>", self.select_signature)
        ttk.Label(selectors, text="Sheet").pack(side="left")
        self.sheet_box = ttk.Combobox(selectors, textvariable=self.sheet, width=4, state="readonly")
        self.sheet_box.pack(side="left", padx=(4, 12))
        self.sheet_box.bind("<<ComboboxSelected>>", self.draw)
        for mode in ("Front", "Back", "Folded"):
            ttk.Radiobutton(selectors, text=mode, variable=self.mode, value=mode, command=self.draw).pack(side="left")
        self.feed_toggle = ttk.Checkbutton(
            selectors, text="Back preflight (press coords)", variable=self.feed_view, command=self.draw
        )
        self.feed_toggle.pack(side="left", padx=(12, 0))
        ttk.Button(selectors, text="Current layout", command=self.show_current).pack(side="right")

        self.canvas = tk.Canvas(workspace, background=WASH, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True, pady=(10, 0))
        self.canvas.bind("<Configure>", self.draw)
        self.canvas.bind("<Button-1>", self.canvas_clicked)
        ttk.Label(root, textvariable=self.status, padding=(12, 8)).pack(fill="x")
        self.refresh()

    def run(self, action):
        try:
            action()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("FolioImpose", str(exc), parent=self.root)

    def confirm_discard(self):
        return not self.dirty or messagebox.askyesno(
            "Unsaved project", "Discard unsaved project changes?", parent=self.root
        )

    def close(self):
        if self.confirm_discard():
            self.root.destroy()

    def open_project(self):
        if not self.confirm_discard():
            return
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[("FolioImpose project", "*.json")])
        if selected:
            job = Job.read(selected)
            self.job, self.path = job, Path(selected)
            self.archived, self.dirty = None, False
            self.pages.selection_remove(*self.pages.selection())
            self.signature.set(1)
            self.sheet.set(1)
            self.refresh()

    def save(self):
        selected = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".json", initialfile=self.path.name,
            filetypes=[("FolioImpose project", "*.json")],
        )
        if selected:
            self.job.save(selected)
            self.path, self.dirty = Path(selected), False
            self.refresh()

    def require_current(self):
        if self.archived is not None:
            raise ValueError("Switch to Current layout to change or export the project")

    def replace(self):
        self.require_current()
        selected = self.pages.selection()
        if not selected:
            raise ValueError("Select a logical page first")
        path = filedialog.askopenfilename(
            parent=self.root, initialdir=SAMPLES, filetypes=[("Approved page", "*.json")]
        )
        if path:
            page = Page.read(json.loads(Path(path).read_text(encoding="utf-8-sig")))
            self.job.replace_page(selected[0], page)
            self.dirty = True
            self.refresh()
            self.pages.selection_set(page.id)

    def configure(self):
        self.require_current()
        dialog = tk.Toplevel(self.root)
        dialog.title("Paper and fold")
        dialog.transient(self.root)
        dialog.grab_set()
        values = {}
        for i, (field, label, value) in enumerate((
            ("name", "Stock name", self.job.stock.name),
            ("width", "Width (mm)", self.job.stock.width),
            ("height", "Height (mm)", self.job.stock.height),
            ("margin", "Edge allowance (mm)", self.job.stock.margin),
            ("turn", "Turnover", self.job.stock.turn),
            ("capacity", "Pages per signature", self.job.capacity),
        )):
            ttk.Label(dialog, text=label, padding=(12, 6)).grid(row=i, column=0, sticky="w")
            values[field] = tk.StringVar(value=value)
            if field in ("turn", "capacity"):
                options = ("long", "short") if field == "turn" else (4, 8, 12, 16)
                widget = ttk.Combobox(dialog, textvariable=values[field], values=options, state="readonly")
            else:
                widget = ttk.Entry(dialog, textvariable=values[field])
            widget.grid(row=i, column=1, padx=(0, 12), sticky="ew")

        def apply():
            try:
                stock = Stock.read({
                    key: int(values[key].get()) if key in ("width", "height", "margin") else values[key].get()
                    for key in ("name", "width", "height", "margin", "turn")
                })
                self.job.configure(stock, int(values["capacity"].get()))
            except ValueError as exc:
                messagebox.showerror("Paper and fold", str(exc), parent=dialog)
                return
            self.dirty = True
            dialog.destroy()
            self.refresh()

        ttk.Button(dialog, text="Reimpose", command=apply).grid(row=len(values), column=1, padx=12, pady=12, sticky="e")
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def configure_press(self):
        self.require_current()
        dialog = tk.Toplevel(self.root)
        dialog.title("Press and back feed")
        dialog.transient(self.root)
        dialog.grab_set()
        current = self.job.press
        kind_var = tk.StringVar(value=current.kind)
        side_var = tk.StringVar(value=current.clamp_side)
        shift_var = tk.StringVar(value=str(current.clamp_shift))
        summary = tk.StringVar()

        ttk.Label(dialog, text="Press machine", padding=(12, 6)).grid(row=0, column=0, sticky="w")
        kind_box = ttk.Combobox(
            dialog, textvariable=kind_var, state="readonly", width=34,
            values=(PRESS_KINDS[0], PRESS_KINDS[1]),
        )
        kind_box.grid(row=0, column=1, padx=(0, 12), pady=6, sticky="ew")
        ttk.Label(dialog, text="Opposite-side clamp rotates the back 180° relative to the face and shifts it toward the clamp edge. The proofreading view keeps the unfolded orientation; only production back coordinates change.",
                  padding=(12, 0), wraplength=430, justify="left").grid(row=1, column=0, columnspan=2, sticky="w")
        ttk.Label(dialog, text="Back clamp side", padding=(12, 6)).grid(row=2, column=0, sticky="w")
        side_box = ttk.Combobox(dialog, textvariable=side_var, state="readonly", width=12, values=CLAMP_SIDES)
        side_box.grid(row=2, column=1, padx=(0, 12), pady=6, sticky="w")
        ttk.Label(dialog, text="Clamp translation (mm)", padding=(12, 6)).grid(row=3, column=0, sticky="w")
        shift_entry = ttk.Entry(dialog, textvariable=shift_var, width=12)
        shift_entry.grid(row=3, column=1, padx=(0, 12), pady=6, sticky="w")
        ttk.Label(dialog, textvariable=summary, padding=(12, 6), wraplength=430, justify="left",
                  foreground=BAND).grid(row=4, column=0, columnspan=2, sticky="w")
        ttk.Label(dialog, text="Changing back-feed parameters changes the signature fingerprint; previously signed proofs stop releasing until the signature is signed again.",
                  padding=(12, 0), wraplength=430, justify="left", foreground="#9e3f22").grid(
            row=5, column=0, columnspan=2, sticky="w")

        def update_summary(*_args):
            try:
                press = Press.read({
                    "kind": kind_var.get(), "clamp_side": side_var.get(),
                    "clamp_shift": shift_var.get(),
                })
                block = press.transform_for(self.job.stock).descriptor()
                off = block["offset_mm"]
                summary.set(
                    f"Back map: {block['forward_map_plate_to_feed']['x']} and "
                    f"{block['forward_map_plate_to_feed']['y']}  ·  offset ({off['x']:g}, {off['y']:g}) mm\n"
                    f"Manifest records this map and its inverse for coordinate restoration."
                )
                state = "normal" if press.kind == PRESS_OPPOSITE_CLAMP else "disabled"
                side_box.configure(state="readonly" if state == "normal" else "disabled")
                shift_entry.configure(state="normal" if state == "normal" else "disabled")
            except ValueError as exc:
                summary.set(str(exc))

        kind_box.bind("<<ComboboxSelected>>", update_summary)
        side_box.bind("<<ComboboxSelected>>", update_summary)
        shift_var.trace_add("write", update_summary)
        update_summary()

        def apply():
            try:
                press = Press.read({
                    "kind": kind_var.get(), "clamp_side": side_var.get(),
                    "clamp_shift": int(shift_var.get()),
                })
                self.job.configure_press(press)
            except ValueError as exc:
                messagebox.showerror("Press and back feed", str(exc), parent=dialog)
                return
            self.dirty = True
            self.feed_view.set(False)
            dialog.destroy()
            self.refresh()
            self.status.set(f"Press set to {press.label}; signatures need fresh proofs")

        ttk.Button(dialog, text="Apply press", command=apply).grid(row=6, column=1, padx=12, pady=12, sticky="e")
        dialog.bind("<Escape>", lambda _: dialog.destroy())

    def sign(self):
        self.require_current()
        signer = simpledialog.askstring("Sign proof", "Proofreader name", parent=self.root)
        if signer is not None:
            self.job.sign(self.signature.get(), signer.strip())
            self.dirty = True
            self.refresh()

    def show_history(self):
        if not self.job.history:
            messagebox.showinfo("Proof history", "This project has no signed proofs.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Proof history")
        dialog.transient(self.root)
        rows = tk.Listbox(dialog, width=72, height=min(len(self.job.history), 12), exportselection=False)
        rows.pack(fill="both", expand=True, padx=12, pady=12)
        history = tuple(reversed(self.job.history))
        for approval in history:
            layout = approval.signature
            rows.insert("end", f"Signature {layout.number}  |  {approval.signer}  |  {layout.stock.name}  |  {approval.digest[:12]}")
        rows.selection_set(0)

        def choose(_=None):
            selected = rows.curselection()
            if selected:
                self.archived = history[selected[0]]
                self.signature.set(self.archived.signature.number)
                self.sheet.set(1)
                dialog.destroy()
                self.refresh()

        rows.bind("<Double-Button-1>", choose)
        rows.bind("<Return>", choose)
        ttk.Button(dialog, text="Review selected proof", command=choose).pack(anchor="e", padx=12, pady=(0, 12))

    def show_current(self):
        self.archived = None
        self.refresh()

    def inspect(self):
        self.require_current()
        issues = preflight(self.job)
        if not issues:
            messagebox.showinfo("Preflight", "All signatures are signed and fit the stock.", parent=self.root)
            return
        dialog = tk.Toplevel(self.root)
        dialog.title("Preflight findings")
        rows = tk.Listbox(dialog, width=86, height=min(14, len(issues)), exportselection=False)
        rows.pack(fill="both", expand=True, padx=12, pady=12)
        for issue in issues:
            rows.insert("end", f"Signature {issue.signature}  |  {issue.message}")

        def focus(_event=None):
            selection = rows.curselection()
            if selection:
                self.focus_issue(issues[selection[0]], dialog)

        rows.bind("<Double-Button-1>", focus)
        rows.bind("<Return>", focus)
        ttk.Button(dialog, text="Go to selected finding", command=focus).pack(
            anchor="e", padx=12, pady=(0, 12))

    def focus_issue(self, issue, dialog=None):
        """Navigate the workbench to the signature/sheet/side/page of a finding."""
        self.signature.set(issue.signature)
        self.select_signature()
        if issue.sheet is not None:
            self.sheet.set(issue.sheet)
        if issue.side in ("front", "back"):
            self.mode.set(issue.side.capitalize())
        self.feed_view.set(bool(
            issue.side == "back" and issue.page_id is not None
            and not self.current_signature().press.is_standard
            and issue.feed_coordinates is not None
        ))
        if dialog is not None:
            dialog.destroy()
        self.update_sheet_options()
        self.draw()
        if issue.page_id:
            self.focus_page(issue.page_id)

    def export(self):
        self.require_current()
        if preflight(self.job):
            self.inspect()
            return
        selected = filedialog.asksaveasfilename(
            parent=self.root, defaultextension=".zip", filetypes=[("Press package", "*.zip")]
        )
        if selected:
            path = export_job(self.job, selected)
            self.status.set(f"Exported {path.name}")

    def current_signature(self):
        if self.archived is not None:
            return self.archived.signature
        return self.job.layout[self.signature.get() - 1]

    def refresh(self):
        self.root.title(f"FolioImpose   |   {self.job.name}{' *' if self.dirty else ''}")
        if self.archived:
            archived_pages = [(slot.number, slot.page) for slot in self.archived.signature.slots if slot.page]
            display_pages = archived_pages
            allowed = (self.archived.signature.number,)
        else:
            display_pages = list(enumerate(self.job.pages, 1))
            allowed = tuple(item.number for item in self.job.layout)
        self.signature_box.configure(values=allowed)
        if self.signature.get() not in allowed:
            self.signature.set(allowed[0])
        children = self.pages.get_children()
        desired = tuple(page.id for _, page in display_pages)
        if children != desired:
            if children:
                self.pages.delete(*children)
            for page_id in desired:
                self.pages.insert("", "end", iid=page_id)
        for position, page in display_pages:
            self.pages.item(page.id, values=(position, page.title, page.revision))
        self.update_sheet_options()
        self.draw()

    def update_sheet_options(self):
        sheets = tuple(sheet.number for sheet in self.current_signature().sheets)
        self.sheet_box.configure(values=sheets)
        if self.sheet.get() not in sheets:
            self.sheet.set(1)

    def select_signature(self, _=None):
        self.sheet.set(1)
        self.update_sheet_options()
        self.draw()

    def page_selected(self, _):
        selected = self.pages.selection()
        if selected and self.archived is None:
            page_number = int(self.pages.item(selected[0], "values")[0])
            self.signature.set((page_number - 1) // self.job.capacity + 1)
            signature = self.current_signature()
            for sheet in signature.sheets:
                for mode, placements in (("Front", sheet.front), ("Back", sheet.back)):
                    if any(p.slot.page is not None and p.slot.page.id == selected[0] for p in placements):
                        self.sheet.set(sheet.number)
                        if self.mode.get() != "Folded":
                            self.mode.set(mode)
        self.update_sheet_options()
        self.draw()

    def view_geometry(self, stock):
        """Canvas pixels-per-mm scale and stock top-left origin for the sheet view."""
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        scale = max(0.05, min((width - 44) / stock.width, (height - 62) / stock.height))
        x = (width - stock.width * scale) / 2
        y = (height - stock.height * scale) / 2
        return scale, x, y

    def draw(self, _=None):
        self.canvas.delete("all")
        signature = self.current_signature()
        approval = self.archived or self.job.approval_for(signature)
        view = "Archived proof" if self.archived else "Signature"
        press_note = ""
        if not signature.press.is_standard:
            press_note = f"   ·   {signature.press.label}"
        self.caption.set(f"{view} {signature.number}   ·   {signature.stock.name}{press_note}")
        state = f"Signed by {approval.signer}   ·   {approval.digest[:12]}" if approval else "Proof required"
        self.status.set(f"{state}   ·   {signature.capacity} binding slots   ·   click a panel to select its page")
        feed_active = (
            self.mode.get() == "Back" and self.feed_view.get() and not signature.press.is_standard
        )
        self.feed_toggle.configure(
            state="normal" if self.mode.get() == "Back" and not signature.press.is_standard else "disabled"
        )
        if self.mode.get() == "Folded":
            self.draw_folded(signature)
        elif feed_active:
            self.draw_back_feed(signature)
        else:
            self.draw_sheet(signature)

    def sheet_view_context(self, signature):
        """Return (sheet, side, press, transform, feed_mode) for the canvas."""
        sheet = signature.sheets[self.sheet.get() - 1]
        side = self.mode.get().lower()
        feed_mode = (
            side == "back" and self.feed_view.get() and not signature.press.is_standard
        )
        transform = signature.press.transform_for(signature.stock) if feed_mode else None
        return sheet, side, signature.press, transform, feed_mode

    def draw_sheet(self, signature):
        canvas, stock = self.canvas, signature.stock
        scale, x, y = self.view_geometry(stock)
        right, bottom = x + stock.width * scale, y + stock.height * scale
        canvas.create_rectangle(x, y, right, bottom, fill=PAPER, outline=INK)
        allowance = stock.margin * scale
        canvas.create_rectangle(x + allowance, y + allowance, right - allowance, bottom - allowance,
                                outline="#89998e", dash=(4, 3))
        fold = (x + right) / 2
        canvas.create_line(fold, y, fold, bottom, fill=INK, dash=(3, 3))
        sheet = signature.sheets[self.sheet.get() - 1]
        side = self.mode.get().lower()
        canvas.create_text(x, y - 12, anchor="w", fill=INK,
                           text=f"Sheet {sheet.number}  ·  {side}  ·  {stock.width} × {stock.height} mm  ·  proof plate orientation")
        selected = self.pages.selection()
        press_for_check = signature.press if side == "back" else None
        for placement in getattr(sheet, side):
            slot, rect = placement.slot, placement.trim
            center = (x + fold) / 2 if placement.panel == "left" else (fold + right) / 2
            if rect is None:
                canvas.create_text(center, (y + bottom) / 2, text=f"Padding · slot {slot.binding}", fill=INK)
                continue
            x0, y0 = x + rect.x * scale, y + rect.y * scale
            x1, y1 = x0 + rect.width * scale, y0 + rect.height * scale
            active = bool(selected and slot.page.id == selected[0])
            fits = placement_fits(placement, stock, press_for_check)
            outline = "#9e3f22" if not fits else BAND
            canvas.create_rectangle(x0, y0, x1, y1, fill="#f0f3eb", outline=outline, width=3 if active else 1)
            mirrored = placement.rotation == 180
            band_height = (y1 - y0) * 0.18
            band_top, band_bottom = (y1 - band_height, y1) if mirrored else (y0, y0 + band_height)
            canvas.create_rectangle(x0, band_top, x1, band_bottom, fill=BAND, width=0)
            canvas.create_text((x0 + x1) / 2, (band_top + band_bottom) / 2,
                               text=f"{slot.number} · {slot.page.title}", width=max(1, x1 - x0 - 8),
                               angle=placement.rotation, justify="center", fill="white")
            if y1 - y0 > 80:
                canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2,
                                   text="\n".join(slot.page.lines), width=max(1, x1 - x0 - 14),
                                   angle=placement.rotation, justify="center", fill=INK)

    def draw_back_feed(self, signature):
        """Render the back side in the press's transformed feed coordinates.

        This is the press-coordinate precheck view (opt-in).  The main Back
        proofreading view always stays in the unfolded plate orientation.
        """
        canvas, stock = self.canvas, signature.stock
        scale, x, y = self.view_geometry(stock)
        right, bottom = x + stock.width * scale, y + stock.height * scale
        press = signature.press
        transform = press.transform_for(stock)
        canvas.create_rectangle(x, y, right, bottom, fill=PAPER, outline=INK)

        def px(mx):
            return x + mx * scale

        def py(my):
            return y + my * scale

        printable = transform.map_rect(type("R", (), {
            "x": stock.margin, "y": stock.margin,
            "width": stock.width - 2 * stock.margin, "height": stock.height - 2 * stock.margin,
        })())
        canvas.create_rectangle(px(printable.x), py(printable.y),
                                px(printable.x + printable.width), py(printable.y + printable.height),
                                outline="#89998e", dash=(4, 3))
        fold_a = transform.map_point(stock.width / 2, 0)
        fold_b = transform.map_point(stock.width / 2, stock.height)
        canvas.create_line(px(fold_a[0]), py(fold_a[1]), px(fold_b[0]), py(fold_b[1]),
                           fill=INK, dash=(3, 3))
        sheet = signature.sheets[self.sheet.get() - 1]
        selected = self.pages.selection()
        canvas.create_text(
            x, y - 12, anchor="w", fill=INK,
            text=f"Sheet {sheet.number} · back · PRESS FEED coordinates · {press.kind} "
                 f"({press.clamp_side} clamp, {press.clamp_shift} mm shift, 180°) · click a panel",
        )
        for placement in sheet.back:
            slot = placement.slot
            if placement.trim is None:
                cx_mm = (stock.margin + stock.width / 2) / 2 if placement.panel == "left" \
                    else (stock.width / 2 + stock.width - stock.margin) / 2
                fx, fy = transform.map_point(cx_mm, stock.height / 2)
                canvas.create_text(px(fx), py(fy), text=f"Padding · slot {slot.binding}", fill=INK)
                continue
            feed_rect = transform.map_rect(placement.trim)
            x0, y0 = px(feed_rect.x), py(feed_rect.y)
            x1, y1 = px(feed_rect.x + feed_rect.width), py(feed_rect.y + feed_rect.height)
            active = bool(selected and slot.page.id == selected[0])
            fits = placement_fits(placement, stock, press)
            outline = "#9e3f22" if not fits else BAND
            canvas.create_rectangle(x0, y0, x1, y1, fill="#f0f3eb", outline=outline, width=3 if active else 1)
            feed_rotation = (placement.rotation + transform.rotation) % 360
            mirrored = feed_rotation == 180
            band_height = (y1 - y0) * 0.18
            band_top, band_bottom = (y1 - band_height, y1) if mirrored else (y0, y0 + band_height)
            canvas.create_rectangle(x0, band_top, x1, band_bottom, fill=BAND, width=0)
            canvas.create_text((x0 + x1) / 2, (band_top + band_bottom) / 2,
                               text=f"{slot.number} · {slot.page.title}", width=max(1, x1 - x0 - 8),
                               angle=feed_rotation, justify="center", fill="white")
            if y1 - y0 > 80:
                canvas.create_text((x0 + x1) / 2, (y0 + y1) / 2,
                                   text="\n".join(slot.page.lines), width=max(1, x1 - x0 - 14),
                                   angle=feed_rotation, justify="center", fill=INK)

    def canvas_clicked(self, event):
        if self.mode.get() == "Folded":
            return
        signature = self.current_signature()
        sheet, side, press, transform, feed_mode = self.sheet_view_context(signature)
        stock = signature.stock
        scale, origin_x, origin_y = self.view_geometry(stock)
        point_mm = ((event.x - origin_x) / scale, (event.y - origin_y) / scale)
        if feed_mode:
            violating = {
                p.slot.page.id for p in sheet.back
                if p.slot.page is not None and not placement_fits(p, stock, press)
            }
            owner = resolve_back_click(sheet.back, transform, point_mm[0], point_mm[1], violating)
        else:
            from .press import hit_plate_placements
            owner = hit_plate_placements(getattr(sheet, side), point_mm[0], point_mm[1])
        if owner is not None and owner.slot.page is not None:
            self.focus_page(owner.slot.page.id)

    def draw_folded(self, signature):
        canvas = self.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        columns = 4
        rows = (signature.capacity + columns - 1) // columns
        cell_width, cell_height = max(1, (width - 32) / columns), max(1, (height - 52) / rows)
        canvas.create_text(16, 18, anchor="w", fill=INK, text="Folded reading order")
        sources = {
            placement.slot.binding: (sheet.number, side, placement.panel)
            for sheet in signature.sheets
            for side in ("front", "back")
            for placement in getattr(sheet, side)
        }
        selected = self.pages.selection()
        for i, slot in enumerate(signature.slots):
            x = 16 + i % columns * cell_width
            y = 34 + i // columns * cell_height
            right, bottom = x + cell_width - 5, y + cell_height - 5
            tag = f"binding-{slot.binding}"
            active = bool(slot.page and selected and slot.page.id == selected[0])
            canvas.create_rectangle(x, y, right, bottom, fill=PAPER if slot.page else WASH,
                                    outline=BAND, width=3 if active else 1, tags=(tag,))
            label = f"{slot.number}\n{slot.page.title}" if slot.page else "Padding"
            sheet, side, panel = sources[slot.binding]
            canvas.create_text((x + right) / 2, (y + bottom) / 2, justify="center", fill=INK,
                               width=max(1, cell_width - 12),
                               text=f"{label}\nSheet {sheet} · {side} {panel}", tags=(tag,))
            if slot.page is not None:
                canvas.tag_bind(tag, "<Button-1>", lambda _, page_id=slot.page.id: self.focus_page(page_id))

    def focus_page(self, page_id):
        self.pages.selection_set(page_id)
        self.pages.see(page_id)


def main():
    parser = argparse.ArgumentParser(description="Open the FolioImpose desktop workbench")
    parser.add_argument("project", type=Path, nargs="?", default=SAMPLES / "field-notes.json")
    args = parser.parse_args()
    job = Job.read(args.project)
    root = tk.Tk()
    Workbench(root, args.project, job)
    root.mainloop()
