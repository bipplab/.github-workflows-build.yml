"""ScanStudio - offline scan, edit, crop, resize and save as PDF/JPG."""
import io
import json
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageEnhance, ImageOps, ImageTk

import imgtools as T

Image.MAX_IMAGE_PIXELS = None
HANDLE = 7
DPI_VALUES = ["100", "150", "200", "300", "400", "600", "1200"]
ASPECTS = {"Free": None, "Original": "original", "1:1": 1.0, "4:3": 4 / 3, "3:4": 3 / 4, "3:2": 3 / 2,
           "2:3": 2 / 3, "16:9": 16 / 9, "A4 portrait": 210 / 297, "A4 landscape": 297 / 210,
           "Passport 35:45": 35 / 45}


def valid_dpi(value, fallback=200):
    try:
        return max(50, min(1200, int(float(value))))
    except (TypeError, ValueError, OverflowError):
        return fallback


def parse_ratio(text):
    """Return width/height as a float, "original", or None (free)."""
    text = text.strip()
    if text in ASPECTS:
        return ASPECTS[text]
    try:
        w, h = (float(v) for v in text.split(":"))
        return w / h if 0.05 <= w / h <= 20 else None
    except (ValueError, ZeroDivisionError):
        return None


def center_crop(im, ratio):
    w, h = im.size
    if w / h > ratio:
        nw = max(1, round(h * ratio))
        x = (w - nw) // 2
        return im.crop((x, 0, x + nw, h))
    nh = max(1, round(w / ratio))
    y = (h - nh) // 2
    return im.crop((0, y, w, y + nh))


def pdf_bytes(imgs, dpi, quality):
    buf = io.BytesIO()
    imgs[0].save(buf, "PDF", save_all=True, append_images=imgs[1:], resolution=float(dpi), quality=quality)
    return buf.getvalue()


def pdf_within(imgs, dpi, limit):
    """Lower quality, then resolution (page size stays the same), until the whole PDF fits."""
    scale = 1.0
    while True:
        small = imgs if scale == 1.0 else [
            im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), Image.LANCZOS) for im in imgs]
        for quality in (92, 80, 68, 55, 42, 32):
            data = pdf_bytes(small, dpi * scale, quality)
            if len(data) <= limit:
                return data
        if scale < 0.2:
            return data
        scale *= 0.82


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ScanStudio - Offline Scanner & Image Editor")
        self.geometry("1280x780")
        self.minsize(1000, 640)

        self.pages = []          # each: {"orig": PIL, "cur": PIL}
        self.idx = -1
        self.history = []        # undo stack (current page)
        self.mode = "crop"       # crop | erase
        self.crop_box = None     # in canvas coordinates (x0,y0,x1,y1)
        self.drag = None
        self.erase_mask = None   # L mask the size of the original image
        self.brush = tk.IntVar(value=25)
        self.zoom = 1.0
        self.off = (0, 0)
        self.tkimg = None

        self.session = T.ScannerSession()   # a scanner chosen once stays for the whole session
        self.scanners = []                  # [(device_id, name)]
        self.saved_area = None              # crop area kept in a profile, as fractions of the page
        self.settings = self._load_settings()
        self.profiles = self._load_profiles()
        self._build_ui()
        self._bind_keys()
        self.after(300, self.refresh_scanners)

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        top = ttk.Frame(self, padding=4)
        top.pack(fill="x")
        for text, cmd in [
            ("📷 Scan", self.do_scan), ("📂 Open Image", self.do_open),
            ("↶ Undo", self.undo), ("⟲ Reset", self.reset),
            ("🗑 Delete Page", self.del_page),
        ]:
            ttk.Button(top, text=text, command=cmd).pack(side="left", padx=2)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Button(top, text="💾 Save JPG", command=self.save_jpg).pack(side="left", padx=2)
        ttk.Button(top, text="📄 Save PDF (all pages)", command=self.save_pdf).pack(side="left", padx=2)

        body = ttk.Panedwindow(self, orient="horizontal")
        body.pack(fill="both", expand=True)

        # left: page list
        left = ttk.Frame(body, width=150)
        body.add(left, weight=0)
        ttk.Label(left, text="Pages").pack(anchor="w", padx=4)
        self.listbox = tk.Listbox(left, exportselection=False, width=16)
        self.listbox.pack(fill="both", expand=True, padx=4, pady=2)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)
        mv = ttk.Frame(left)
        mv.pack(fill="x", padx=4, pady=2)
        ttk.Button(mv, text="▲", width=4, command=lambda: self.move_page(-1)).pack(side="left")
        ttk.Button(mv, text="▼", width=4, command=lambda: self.move_page(1)).pack(side="left", padx=2)

        # middle: canvas
        mid = ttk.Frame(body)
        body.add(mid, weight=1)
        self.canvas = tk.Canvas(mid, bg="#2b2b2b", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.status = ttk.Label(mid, text="Scan or open an image to begin", anchor="w")
        self.status.pack(fill="x")

        # right: tools
        right = ttk.Frame(body, width=290)
        body.add(right, weight=0)
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, padx=4, pady=4)
        self._tab_scan(nb)
        self._tab_edit(nb)
        self._tab_ai(nb)
        self._tab_resize(nb)

    # ------------------------------------------------------------ scan tab and profiles
    PROFILE_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ScanStudio", "profiles.json")
    SETTINGS_FILE = os.path.join(os.path.dirname(PROFILE_FILE), "settings.json")
    DEFAULT_PROFILES = {
        "Document A4 - B&W": {"color": "Black & White", "dpi": "Default", "paper": "A4", "source": "Flatbed (glass)", "deskew": True, "clean": True},
        "Document A4 - Color": {"color": "Color", "dpi": "Default", "paper": "A4", "source": "Flatbed (glass)", "deskew": True},
        "Photo 4x6 - 300dpi": {"color": "Color", "dpi": 300, "paper": "Photo 4x6", "source": "Flatbed (glass)"},
    }

    def _load_settings(self):
        data = {}
        try:
            with open(self.SETTINGS_FILE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            pass
        if not isinstance(data, dict):
            data = {}
        data["default_dpi"] = valid_dpi(data.get("default_dpi"))
        return data

    def _save_settings(self):
        try:
            os.makedirs(os.path.dirname(self.SETTINGS_FILE), exist_ok=True)
            with open(self.SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, indent=2)
        except Exception as e:
            messagebox.showerror("Error", f"Could not save settings: {e}")

    def _load_profiles(self):
        try:
            with open(self.PROFILE_FILE, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict) and data:
                return data
        except Exception:
            pass
        return json.loads(json.dumps(self.DEFAULT_PROFILES))

    def _save_profiles(self):
        try:
            os.makedirs(os.path.dirname(self.PROFILE_FILE), exist_ok=True)
            with open(self.PROFILE_FILE, "w", encoding="utf-8") as f:
                json.dump(self.profiles, f, ensure_ascii=False, indent=2)
        except Exception as e:
            messagebox.showerror("Error", f"Could not save profile: {e}")

    def _scrollable(self, parent):
        canvas = tk.Canvas(parent, highlightthickness=0, width=300)
        bar = ttk.Scrollbar(parent, orient="vertical", command=canvas.yview)
        inner = ttk.Frame(canvas, padding=8)
        win = canvas.create_window(0, 0, window=inner, anchor="nw")
        inner.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=bar.set)
        bar.pack(side="right", fill="y")
        canvas.pack(side="left", fill="both", expand=True)

        def wheel(e):
            if inner.winfo_reqheight() > canvas.winfo_height():
                canvas.yview_scroll(-1 if (e.delta > 0 or e.num == 4) else 1, "units")

        events = ("<MouseWheel>", "<Button-4>", "<Button-5>")
        parent.bind("<Enter>", lambda e: [self.bind_all(ev, wheel) for ev in events])
        parent.bind("<Leave>", lambda e: [self.unbind_all(ev) for ev in events])
        # the wheel should scroll the panel, not silently change a drop-down value
        for ev in events:
            self.unbind_class("TCombobox", ev)
        return inner

    def _tab_scan(self, nb):
        tab = ttk.Frame(nb)
        nb.add(tab, text="📷 Scan")
        ttk.Button(tab, text="📷  Start Scan", command=self.do_scan).pack(side="bottom", fill="x", padx=8, pady=6, ipady=6)
        holder = ttk.Frame(tab)
        holder.pack(fill="both", expand=True)
        f = self._scrollable(holder)

        def title(text):
            ttk.Separator(f).pack(fill="x", pady=(8, 4))
            ttk.Label(f, text=text, font=("", 10, "bold")).pack(anchor="w")

        def row(label=None):
            r = ttk.Frame(f)
            r.pack(fill="x", pady=1)
            if label:
                ttk.Label(r, text=label, width=11).pack(side="left")
            return r

        def combo(label, var, values, state="readonly"):
            c = ttk.Combobox(row(label), textvariable=var, values=values, state=state, width=12)
            c.pack(side="left", fill="x", expand=True)
            return c

        def check(text, var):
            ttk.Checkbutton(f, text=text, variable=var).pack(anchor="w")

        # --- profile
        ttk.Label(f, text="Profile", font=("", 10, "bold")).pack(anchor="w")
        self.profile_var = tk.StringVar()
        self.profile_cb = ttk.Combobox(f, textvariable=self.profile_var, state="readonly")
        self.profile_cb.pack(fill="x", pady=2)
        self.profile_cb.bind("<<ComboboxSelected>>", self._on_profile)
        r = row()
        for text, cmd in [("💾 Save", self.save_profile), ("✏ Rename", self.rename_profile), ("🗑 Delete", self.delete_profile)]:
            ttk.Button(r, text=text, command=cmd, width=8).pack(side="left", padx=(0, 3))

        # --- scanner and scan settings
        title("Scan")
        self.scanner_var = tk.StringVar()
        self.scanner_cb = combo("Scanner", self.scanner_var, [])
        self.scanner_cb.bind("<<ComboboxSelected>>", self._on_scanner)
        r = row()
        ttk.Button(r, text="🔄 Refresh", command=self.refresh_scanners).pack(side="left")
        self.scanner_lbl = ttk.Label(r, text="", foreground="#0a7d2c")
        self.scanner_lbl.pack(side="left", padx=6)

        self.p_color = tk.StringVar(value="Color")
        self.p_dpi = tk.StringVar(value="Default")
        self.p_paper = tk.StringVar(value="A4")
        self.p_source = tk.StringVar(value="Flatbed (glass)")
        self.p_dialog = tk.BooleanVar(value=False)
        self.p_crop = tk.BooleanVar(value=False)
        self.p_deskew = tk.BooleanVar(value=False)
        self.p_clean = tk.BooleanVar(value=False)
        combo("Color", self.p_color, list(T.COLOR_MODES))
        combo("DPI", self.p_dpi, ["Default"] + DPI_VALUES, "normal")
        self.default_dpi = tk.StringVar(value=str(self.settings["default_dpi"]))
        r = row("Default DPI")
        ttk.Combobox(r, textvariable=self.default_dpi, values=DPI_VALUES, width=6).pack(side="left")
        ttk.Button(r, text="Set", width=5, command=self.set_default_dpi).pack(side="left", padx=4)
        combo("Paper", self.p_paper, list(T.PAPER_INCH))
        combo("Source", self.p_source, list(T.SOURCES))
        check("Use the scanner's own dialog", self.p_dialog)
        check("Auto straighten (Deskew)", self.p_deskew)
        check("Remove shadows / clean", self.p_clean)

        # --- crop
        title("Crop")
        check("Auto document crop after scan", self.p_crop)
        self.p_use_area = tk.BooleanVar(value=False)
        check("Crop to saved area after scan", self.p_use_area)
        r = row()
        ttk.Button(r, text="✂ Crop Now", command=self.apply_crop).pack(side="left")
        ttk.Button(r, text="Clear", command=self.clear_crop).pack(side="left", padx=4)
        r = row()
        ttk.Button(r, text="📌 Remember Area", command=self.remember_area).pack(side="left")
        self.area_lbl = ttk.Label(r, text="", foreground="#666")
        self.area_lbl.pack(side="left", padx=6)

        # --- aspect ratio
        title("Aspect Ratio")
        self.aspect = tk.StringVar(value="Free")
        cb = combo("Ratio (W:H)", self.aspect, list(ASPECTS), "normal")
        cb.bind("<<ComboboxSelected>>", lambda e: self.clear_crop())
        self.p_auto_ratio = tk.BooleanVar(value=False)
        check("Crop to this ratio after scan", self.p_auto_ratio)
        ttk.Button(row(), text="Apply Ratio Now (center)", command=self.apply_ratio).pack(side="left")
        ttk.Label(f, text="Mouse selection follows this ratio. You can type your own, e.g. 5:7",
                  foreground="#666", wraplength=250).pack(anchor="w")

        # --- file size
        title("File Size")
        self.p_limit = tk.BooleanVar(value=False)
        check("Limit size when saving", self.p_limit)
        self.tsize = tk.StringVar(value="500")
        self.tunit = tk.StringVar(value="KB")
        r = row("Max size")
        ttk.Entry(r, textvariable=self.tsize, width=8).pack(side="left")
        ttk.Combobox(r, textvariable=self.tunit, values=["KB", "MB"], width=4, state="readonly").pack(side="left", padx=4)
        self.quality = tk.IntVar(value=92)
        r = row("JPG quality")
        self.qlabel = ttk.Label(r, text="92", width=3)
        self.qlabel.pack(side="right")
        ttk.Scale(r, from_=30, to=100, variable=self.quality).pack(side="left", fill="x", expand=True)
        self.quality.trace_add("write", lambda *a: self.qlabel.config(text=str(self.quality.get())))
        self.pdfsize = tk.StringVar(value="Same as image")
        combo("PDF page", self.pdfsize, ["Same as image", "A4"])
        ttk.Label(f, text="JPG: limit is for the page. PDF: limit is for the whole file.",
                  foreground="#666", wraplength=250).pack(anchor="w")

        last = self.settings.get("last_profile")
        self._refresh_profile_list(select=last if last in self.profiles else next(iter(self.profiles)))

    def _refresh_profile_list(self, select=None):
        self.profile_cb["values"] = list(self.profiles)
        if select and select in self.profiles:
            self.profile_var.set(select)
            self._apply_profile(self.profiles[select])
            if self.settings.get("last_profile") != select:
                self.settings["last_profile"] = select
                self._save_settings()

    def _apply_profile(self, p):
        self.p_color.set(p.get("color", "Color"))
        self.p_dpi.set(str(p.get("dpi", "Default")))
        self.p_paper.set(p.get("paper", "A4"))
        self.p_source.set(p.get("source", "Flatbed (glass)"))
        self.p_dialog.set(bool(p.get("use_dialog", False)))
        self.p_crop.set(bool(p.get("auto_crop", False)))
        self.p_deskew.set(bool(p.get("deskew", False)))
        self.p_clean.set(bool(p.get("clean", False)))
        self.saved_area = p.get("crop_area")
        self.p_use_area.set(bool(p.get("use_area", False)))
        self.area_lbl.config(text="✔ Saved" if self.saved_area else "Not set")
        self.aspect.set(p.get("aspect", "Free"))
        self.p_auto_ratio.set(bool(p.get("auto_ratio", False)))
        self.p_limit.set(bool(p.get("limit", False)))
        self.tsize.set(str(p.get("max_size", "500")))
        self.tunit.set(p.get("unit", "KB"))
        self.quality.set(int(p.get("quality", 92)))
        self.pdfsize.set(p.get("pdf_page", "Same as image"))
        self.clear_crop()

    def _current_profile(self):
        dpi = self.p_dpi.get().strip()
        dpi = valid_dpi(dpi) if dpi.lower() not in ("", "default") else "Default"
        return {"color": self.p_color.get(), "dpi": dpi, "paper": self.p_paper.get(),
                "source": self.p_source.get(), "use_dialog": self.p_dialog.get(),
                "auto_crop": self.p_crop.get(), "deskew": self.p_deskew.get(),
                "clean": self.p_clean.get(), "crop_area": self.saved_area,
                "use_area": self.p_use_area.get(), "aspect": self.aspect.get().strip() or "Free",
                "auto_ratio": self.p_auto_ratio.get(), "limit": self.p_limit.get(),
                "max_size": self.tsize.get().strip(), "unit": self.tunit.get(),
                "quality": self.quality.get(), "pdf_page": self.pdfsize.get()}

    def set_default_dpi(self):
        dpi = valid_dpi(self.default_dpi.get(), self.settings["default_dpi"])
        self.default_dpi.set(str(dpi))
        self.settings["default_dpi"] = dpi
        self._save_settings()
        messagebox.showinfo("Default DPI", f"Default DPI is now {dpi}.\nIt is used when a profile's DPI is 'Default'.")

    def _on_profile(self, _=None):
        self._refresh_profile_list(select=self.profile_var.get())

    def _ask_name(self, title, initial):
        from tkinter import simpledialog
        name = simpledialog.askstring(title, "Profile name:", initialvalue=initial, parent=self)
        return name.strip() if name else ""

    def save_profile(self):
        name = self._ask_name("Save Profile", self.profile_var.get())
        if not name:
            return
        if name in self.profiles and name != self.profile_var.get() and not messagebox.askyesno(
                "Save Profile", f"Replace the existing profile '{name}'?"):
            return
        self.profiles[name] = self._current_profile()
        self._save_profiles()
        self._refresh_profile_list(select=name)

    def rename_profile(self):
        old = self.profile_var.get()
        new = self._ask_name("Rename Profile", old)
        if old not in self.profiles or not new or new == old:
            return
        if new in self.profiles:
            messagebox.showerror("Rename Profile", "A profile with that name already exists.")
            return
        self.profiles = {new if k == old else k: v for k, v in self.profiles.items()}
        self._save_profiles()
        self._refresh_profile_list(select=new)

    def delete_profile(self):
        name = self.profile_var.get()
        if name in self.profiles and messagebox.askyesno("Delete", f"Delete profile '{name}'?"):
            del self.profiles[name]
            if not self.profiles:
                self.profiles = json.loads(json.dumps(self.DEFAULT_PROFILES))
            self._save_profiles()
            self._refresh_profile_list(select=next(iter(self.profiles)))

    # --- scanner selection (once per session)
    def refresh_scanners(self):
        try:
            self.scanners = T.ScannerSession.list_scanners()
        except ImportError:
            self.scanner_lbl.config(text="pywin32 missing", foreground="#c00")
            return
        except Exception as e:
            self.scanners = []
            self.scanner_lbl.config(text="Could not search for scanners", foreground="#c00")
            return
        names = [n for _, n in self.scanners]
        self.scanner_cb["values"] = names
        if not names:
            self.scanner_var.set("")
            self.scanner_lbl.config(text="No scanner found", foreground="#c00")
            return
        # keep the previously chosen scanner; auto-select if there is only one
        if self.session.name in names:
            self.scanner_var.set(self.session.name)
        elif len(names) == 1:
            self.scanner_var.set(names[0])
            self._on_scanner()
        self.scanner_lbl.config(text=f"{len(names)} found", foreground="#0a7d2c")

    def _on_scanner(self, _=None):
        for did, name in self.scanners:
            if name == self.scanner_var.get():
                self.session.select(did, name)
                self.scanner_lbl.config(text="✔ Selected", foreground="#0a7d2c")
                return

    def _tab_edit(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Edit")
        ttk.Label(f, text="Rotate / Flip", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Button(r, text="⟲ 90°", width=7, command=lambda: self.apply(lambda im: im.rotate(90, expand=True))).pack(side="left")
        ttk.Button(r, text="⟳ 90°", width=7, command=lambda: self.apply(lambda im: im.rotate(-90, expand=True))).pack(side="left", padx=2)
        ttk.Button(r, text="↔", width=4, command=lambda: self.apply(ImageOps.mirror)).pack(side="left")
        ttk.Button(r, text="↕", width=4, command=lambda: self.apply(ImageOps.flip)).pack(side="left", padx=2)

        ttk.Label(f, text="Brightness / Contrast / Color", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.br = tk.DoubleVar(value=1.0)
        self.ct = tk.DoubleVar(value=1.0)
        self.sa = tk.DoubleVar(value=1.0)
        self.sh = tk.DoubleVar(value=1.0)
        for lbl, var in [("Brightness", self.br), ("Contrast", self.ct), ("Color", self.sa), ("Sharpness", self.sh)]:
            row = ttk.Frame(f)
            row.pack(fill="x")
            ttk.Label(row, text=lbl, width=10).pack(side="left")
            ttk.Scale(row, from_=0.2, to=2.0, variable=var, command=lambda e: self.preview_adjust()).pack(side="left", fill="x", expand=True)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        ttk.Button(r, text="Apply", command=self.commit_adjust).pack(side="left")
        ttk.Button(r, text="Reset Sliders", command=self.reset_sliders).pack(side="left", padx=4)

        ttk.Label(f, text="Filters", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Button(r, text="Grayscale", command=lambda: self.apply(lambda im: ImageOps.grayscale(im).convert("RGB"))).pack(side="left")
        ttk.Button(r, text="Invert", command=lambda: self.apply(lambda im: ImageOps.invert(im.convert("RGB")))).pack(side="left", padx=2)

    def _tab_ai(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="🤖 AI Tools")
        def b(text, cmd, tip):
            ttk.Button(f, text=text, command=cmd).pack(fill="x", pady=(8, 0))
            ttk.Label(f, text=tip, foreground="#666", wraplength=250).pack(anchor="w")
        b("📐 Auto Document Crop", lambda: self.ai(T.auto_document, "Document corners not found. Works best when the paper contrasts with the background."),
          "Finds the paper in the photo and straightens its four corners")
        b("📏 Auto Straighten (Deskew)", self.ai_deskew, "Straightens a crooked scan using the text lines")
        b("🧹 Clean Scan (remove shadows)", lambda: self.ai(T.scan_clean), "Whitens the paper and sharpens the text")
        b("⚫ Black & White Document", lambda: self.ai(lambda im: T.scan_clean(im, bw=True)), "Best for small file sizes")
        b("✨ Auto Enhance", lambda: self.ai(T.auto_enhance), "Improves contrast and sharpness of color images")
        b("🔇 Reduce Noise", lambda: self.ai(T.denoise), "Reduces grain/noise (takes a moment)")
        b("🔍 2x Upscale & Sharpen", lambda: self.ai(T.upscale2x), "Doubles the resolution")
        b("🖼 Remove Background (AI)", lambda: self.ai(T.remove_background), "Neural model, works offline. Needs models/u2net.onnx")
        ttk.Separator(f).pack(fill="x", pady=10)
        ttk.Button(f, text="🪄 Magic Eraser On/Off", command=self.toggle_erase).pack(fill="x")
        ttk.Label(f, text="Turn on, paint over what you want removed, then press the button below",
                  foreground="#666", wraplength=250).pack(anchor="w")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="Brush").pack(side="left")
        ttk.Scale(row, from_=5, to=100, variable=self.brush).pack(side="left", fill="x", expand=True)
        ttk.Button(f, text="Erase (Inpaint)", command=self.do_erase).pack(fill="x")

    def _tab_resize(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="Resize")
        ttk.Label(f, text="By pixels", font=("", 10, "bold")).pack(anchor="w")
        self.rw = tk.StringVar()
        self.rh = tk.StringVar()
        self.keep = tk.BooleanVar(value=True)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="Width").pack(side="left")
        ttk.Entry(r, textvariable=self.rw, width=7).pack(side="left", padx=2)
        ttk.Label(r, text="Height").pack(side="left")
        ttk.Entry(r, textvariable=self.rh, width=7).pack(side="left", padx=2)
        ttk.Checkbutton(f, text="Keep aspect ratio", variable=self.keep).pack(anchor="w")
        self.rw.trace_add("write", lambda *a: self._link("w"))
        self.rh.trace_add("write", lambda *a: self._link("h"))
        self._linking = False
        ttk.Button(f, text="Apply Pixel Resize", command=self.resize_px).pack(fill="x", pady=2)

        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="Percent %").pack(side="left")
        self.pct = tk.StringVar(value="50")
        ttk.Entry(r, textvariable=self.pct, width=5).pack(side="left", padx=2)
        ttk.Button(r, text="Apply", command=self.resize_pct).pack(side="left")

    def _bind_keys(self):
        self.bind("<Control-z>", lambda e: self.undo())
        self.bind("<Control-s>", lambda e: self.save_jpg())
        self.bind("<Escape>", lambda e: self.clear_crop())

    # ------------------------------------------------------------ page management
    @property
    def cur(self):
        return self.pages[self.idx]["cur"] if self.idx >= 0 else None

    def add_page(self, img, dpi=None):
        if not dpi:
            try:
                dpi = float(img.info.get("dpi", (0, 0))[0])
            except (TypeError, ValueError, IndexError):
                dpi = 0
            dpi = valid_dpi(dpi) if dpi >= 50 else self.settings["default_dpi"]
        img = ImageOps.exif_transpose(img).convert("RGB")
        self.pages.append({"orig": img.copy(), "cur": img, "dpi": dpi})
        self.idx = len(self.pages) - 1
        self.refresh_list()
        self.history.clear()
        self.after_change(fit=True)

    def refresh_list(self):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.pages):
            self.listbox.insert("end", f"Page {i + 1}  ({p['cur'].width}×{p['cur'].height})")
        if self.idx >= 0:
            self.listbox.selection_set(self.idx)

    def _on_select(self, _):
        s = self.listbox.curselection()
        if s and s[0] != self.idx:
            self.idx = s[0]
            self.history.clear()
            self.after_change(fit=True)

    def del_page(self):
        if self.idx < 0:
            return
        del self.pages[self.idx]
        self.idx = min(self.idx, len(self.pages) - 1)
        self.history.clear()
        self.refresh_list()
        self.after_change(fit=True)

    def move_page(self, d):
        j = self.idx + d
        if self.idx < 0 or not (0 <= j < len(self.pages)):
            return
        self.pages[self.idx], self.pages[j] = self.pages[j], self.pages[self.idx]
        self.idx = j
        self.refresh_list()

    # ------------------------------------------------------------ scan / open
    def do_scan(self):
        if not self.session.device_id:
            self.refresh_scanners()
            if not self.session.device_id:
                messagebox.showinfo("Scanner", "First choose a scanner in the 'Scan' tab on the right.\n"
                                    "(Make sure it is on and connected, then press Refresh)")
                return
        prof = self._current_profile()
        if prof["dpi"] == "Default":
            prof["dpi"] = self.settings["default_dpi"]
        self.config(cursor="watch")
        self.status.config(text="Scanning... please wait")
        self.update()
        try:
            imgs = self.session.scan(prof)
        except ImportError:
            self.config(cursor="")
            messagebox.showerror("Error", "pywin32 is not installed. Scanning only works on Windows.\npip install pywin32")
            return
        except Exception as e:
            self.config(cursor="")
            self.session.disconnect()   # reconnect on the next attempt
            messagebox.showerror(
                "Scan failed",
                f"Could not scan.\n\n• Check that the scanner is on and connected\n• Check that paper is in the feeder (feeder mode)\n• Try a smaller paper size or lower DPI\n\nDetails: {e}")
            self.redraw()
            return
        self.config(cursor="")
        for img in imgs:
            # with the scanner's own dialog the DPI is whatever the scanner reports
            dpi = prof["dpi"]
            if prof["use_dialog"] and img.info.get("dpi", (0, 0))[0] >= 50:
                dpi = valid_dpi(round(float(img.info["dpi"][0])))
            try:
                img = self._post_scan(img, prof)
            except Exception:
                pass
            self.add_page(img, dpi)
        if not imgs:
            self.redraw()

    @staticmethod
    def _post_scan(img, prof):
        img = ImageOps.exif_transpose(img).convert("RGB")
        if prof.get("auto_crop"):
            d = T.auto_document(img)
            if d is not None:
                img = d
        if prof.get("deskew"):
            ang, img = T.deskew(img)
        if prof.get("clean"):
            img = T.scan_clean(img, bw=(prof.get("color") == "Black & White"))
        area = prof.get("crop_area")
        if prof.get("use_area") and area:
            w, h = img.size
            img = img.crop((round(area[0] * w), round(area[1] * h), round(area[2] * w), round(area[3] * h)))
        ratio = parse_ratio(prof.get("aspect", "Free"))
        if prof.get("auto_ratio") and isinstance(ratio, float):
            img = center_crop(img, ratio)
        return img

    def do_open(self):
        paths = filedialog.askopenfilenames(
            title="Choose images", filetypes=[("Images", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp"), ("All", "*.*")])
        for p in paths:
            try:
                self.add_page(Image.open(p))
            except Exception as e:
                messagebox.showerror("Error", f"Could not open {os.path.basename(p)}: {e}")

    # ------------------------------------------------------------ history
    def push(self):
        self.history.append(self.cur.copy())
        if len(self.history) > 15:
            self.history.pop(0)

    def apply(self, fn):
        if self.idx < 0:
            return
        self.push()
        self.pages[self.idx]["cur"] = fn(self.cur).convert("RGB")
        self.after_change()

    def undo(self):
        if self.history and self.idx >= 0:
            self.pages[self.idx]["cur"] = self.history.pop()
            self.after_change(fit=True)

    def reset(self):
        if self.idx < 0:
            return
        if messagebox.askyesno("Reset", "Discard all changes on this page and go back to the original image?"):
            self.push()
            self.pages[self.idx]["cur"] = self.pages[self.idx]["orig"].copy()
            self.after_change(fit=True)

    def after_change(self, fit=False):
        self.crop_box = None
        self.erase_mask = None
        self.reset_sliders(redraw=False)
        if self.idx >= 0:
            self.refresh_list()
            w, h = self.cur.size
            self.rw.set(str(w)) if not self._linking else None
            self.rh.set(str(h)) if not self._linking else None
        self.redraw()

    # ------------------------------------------------------------ canvas
    def redraw(self, preview=None):
        c = self.canvas
        c.delete("all")
        img = preview or self.cur
        if img is None:
            return
        cw, ch = max(c.winfo_width(), 10), max(c.winfo_height(), 10)
        self.zoom = min(cw / img.width, ch / img.height, 1.0) * 0.98
        nw, nh = max(1, int(img.width * self.zoom)), max(1, int(img.height * self.zoom))
        self.off = ((cw - nw) // 2, (ch - nh) // 2)
        self.tkimg = ImageTk.PhotoImage(img.resize((nw, nh), Image.BILINEAR))
        c.create_image(*self.off, anchor="nw", image=self.tkimg)
        self.status.config(text=f"{self.cur.width}×{self.cur.height} px   |   Zoom {int(self.zoom * 100)}%   |   Mode: {'Eraser' if self.mode == 'erase' else 'Crop'}")
        if self.crop_box and self.mode == "crop":
            x0, y0, x1, y1 = self.crop_box
            c.create_rectangle(x0, y0, x1, y1, outline="#00e5ff", width=2, dash=(4, 3))
            for hx, hy in [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]:
                c.create_rectangle(hx - HANDLE, hy - HANDLE, hx + HANDLE, hy + HANDLE, fill="#00e5ff", outline="")

    def _to_img(self, x, y):
        ix = int((x - self.off[0]) / self.zoom)
        iy = int((y - self.off[1]) / self.zoom)
        return max(0, min(self.cur.width, ix)), max(0, min(self.cur.height, iy))

    def _clamp(self, x, y):
        w, h = int(self.cur.width * self.zoom), int(self.cur.height * self.zoom)
        return (max(self.off[0], min(self.off[0] + w, x)),
                max(self.off[1], min(self.off[1] + h, y)))

    def _press(self, e):
        if self.idx < 0:
            return
        if self.mode == "erase":
            if self.erase_mask is None:
                self.erase_mask = Image.new("L", self.cur.size, 0)
            self._paint(e)
            return
        x, y = self._clamp(e.x, e.y)
        if self.crop_box:
            x0, y0, x1, y1 = self.crop_box
            for name, hx, hy in [("tl", x0, y0), ("tr", x1, y0), ("bl", x0, y1), ("br", x1, y1)]:
                if abs(e.x - hx) <= HANDLE * 2 and abs(e.y - hy) <= HANDLE * 2:
                    self.drag = ("new", x1 if "l" in name else x0, y1 if "t" in name else y0)
                    return
            if x0 < e.x < x1 and y0 < e.y < y1:
                self.drag = ("move", x, y)
                return
        self.crop_box = (x, y, x, y)
        self.drag = ("new", x, y)

    def _motion(self, e):
        if self.idx < 0:
            return
        if self.mode == "erase":
            self._paint(e)
            return
        if not self.drag:
            return
        x, y = self._clamp(e.x, e.y)
        k = self.drag[0]
        l, t = self.off
        r, b = l + int(self.cur.width * self.zoom), t + int(self.cur.height * self.zoom)
        if k == "new":
            self.crop_box = self._box(self.drag[1], self.drag[2], x, y)
        elif k == "move":
            dx, dy = x - self.drag[1], y - self.drag[2]
            x0, y0, x1, y1 = self.crop_box
            dx = max(l - x0, min(r - x1, dx))
            dy = max(t - y0, min(b - y1, dy))
            self.crop_box = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            self.drag = ("move", x, y)
        self.redraw()

    def _ratio(self):
        ratio = parse_ratio(self.aspect.get())
        return self.cur.width / self.cur.height if ratio == "original" else ratio

    def _box(self, sx, sy, x, y):
        """Selection from the fixed corner (sx, sy) towards the mouse, keeping the aspect ratio."""
        ratio = self._ratio()
        if ratio:
            dirx, diry = (1 if x >= sx else -1), (1 if y >= sy else -1)
            l, t = self.off
            r, b = l + int(self.cur.width * self.zoom), t + int(self.cur.height * self.zoom)
            maxw = (r - sx) if dirx > 0 else (sx - l)
            maxh = (b - sy) if diry > 0 else (sy - t)
            w = min(max(abs(x - sx), abs(y - sy) * ratio), maxw, maxh * ratio)
            x, y = sx + dirx * w, sy + diry * w / ratio
        return (min(sx, x), min(sy, y), max(sx, x), max(sy, y))

    def _release(self, e):
        self.drag = None
        if self.mode == "crop" and self.crop_box:
            x0, y0, x1, y1 = self.crop_box
            if x1 - x0 < 5 or y1 - y0 < 5:
                self.crop_box = None
                self.redraw()

    def _paint(self, e):
        ix, iy = self._to_img(e.x, e.y)
        r = max(1, int(self.brush.get() / self.zoom / 2))
        ImageDraw.Draw(self.erase_mask).ellipse((ix - r, iy - r, ix + r, iy + r), fill=255)
        rr = self.brush.get() / 2
        self.canvas.create_oval(e.x - rr, e.y - rr, e.x + rr, e.y + rr, fill="#ff2d55", outline="", stipple="gray50")

    # ------------------------------------------------------------ crop
    def apply_crop(self):
        if self.idx < 0:
            return
        if not self.crop_box:
            messagebox.showinfo("Crop", "First drag the mouse over the image to select an area.")
            return
        x0, y0, x1, y1 = self.crop_box
        a = self._to_img(x0, y0)
        b = self._to_img(x1, y1)
        if b[0] - a[0] < 2 or b[1] - a[1] < 2:
            return
        self.push()
        self.pages[self.idx]["cur"] = self.cur.crop((a[0], a[1], b[0], b[1]))
        self.after_change(fit=True)

    def apply_ratio(self):
        if self.idx < 0:
            return
        ratio = self._ratio()
        if not ratio:
            messagebox.showinfo("Aspect Ratio", "Choose a ratio first (for example 4:3).")
            return
        self.apply(lambda im: center_crop(im, ratio))

    def remember_area(self):
        if self.idx < 0 or not self.crop_box:
            messagebox.showinfo("Crop", "First drag the mouse over the image to select an area.")
            return
        x0, y0, x1, y1 = self.crop_box
        a, b = self._to_img(x0, y0), self._to_img(x1, y1)
        w, h = self.cur.size
        self.saved_area = [a[0] / w, a[1] / h, b[0] / w, b[1] / h]
        self.p_use_area.set(True)
        self.area_lbl.config(text="✔ Press Save to keep")

    def clear_crop(self):
        self.crop_box = None
        self.redraw()

    # ------------------------------------------------------------ adjust
    def _adjusted(self, im):
        im = ImageEnhance.Brightness(im).enhance(self.br.get())
        im = ImageEnhance.Contrast(im).enhance(self.ct.get())
        im = ImageEnhance.Color(im).enhance(self.sa.get())
        im = ImageEnhance.Sharpness(im).enhance(self.sh.get())
        return im

    def preview_adjust(self):
        if self.idx < 0:
            return
        # use a small copy for a fast preview
        small = self.cur.copy()
        small.thumbnail((1200, 1200))
        self._preview_small = self._adjusted(small)
        c = self.canvas
        cw, ch = max(c.winfo_width(), 10), max(c.winfo_height(), 10)
        z = min(cw / self.cur.width, ch / self.cur.height, 1.0) * 0.98
        nw, nh = max(1, int(self.cur.width * z)), max(1, int(self.cur.height * z))
        self.tkimg = ImageTk.PhotoImage(self._preview_small.resize((nw, nh), Image.BILINEAR))
        c.delete("all")
        c.create_image((cw - nw) // 2, (ch - nh) // 2, anchor="nw", image=self.tkimg)

    def commit_adjust(self):
        if self.idx < 0:
            return
        if (self.br.get(), self.ct.get(), self.sa.get(), self.sh.get()) == (1.0, 1.0, 1.0, 1.0):
            return
        self.apply(self._adjusted)

    def reset_sliders(self, redraw=True):
        for v in (self.br, self.ct, self.sa, self.sh):
            v.set(1.0)
        if redraw:
            self.redraw()

    # ------------------------------------------------------------ AI
    def ai(self, fn, fail_msg=None):
        if self.idx < 0:
            messagebox.showinfo("AI", "Open or scan an image first.")
            return
        src = self.cur.copy()
        self.config(cursor="watch")
        self.status.config(text="Processing... please wait")
        result = {}

        def work():
            try:
                result["img"] = fn(src)
            except Exception as ex:
                result["err"] = str(ex)

        def poll():
            if t.is_alive():
                self.after(100, poll)
                return
            self.config(cursor="")
            if "err" in result:
                messagebox.showerror("AI error", result["err"])
                self.redraw()
            elif result.get("img") is None:
                messagebox.showinfo("No result", fail_msg or "No result was produced.")
                self.redraw()
            else:
                self.push()
                if result["img"].width == src.width * 2:   # 2x upscale keeps the paper size
                    self.pages[self.idx]["dpi"] = min(2400, self.pages[self.idx]["dpi"] * 2)
                self.pages[self.idx]["cur"] = result["img"].convert("RGB")
                self.after_change(fit=True)

        t = threading.Thread(target=work, daemon=True)
        t.start()
        poll()

    def ai_deskew(self):
        def f(im):
            ang, out = T.deskew(im)
            return out if ang else None
        self.ai(f, "The image is already straight; nothing to change.")

    def toggle_erase(self):
        self.mode = "erase" if self.mode == "crop" else "crop"
        self.crop_box = None
        self.erase_mask = None
        self.canvas.config(cursor="circle" if self.mode == "erase" else "crosshair")
        self.redraw()

    def do_erase(self):
        if self.idx < 0 or self.erase_mask is None:
            messagebox.showinfo("Eraser", "Turn the eraser on and paint over the area to remove first.")
            return
        mask = self.erase_mask
        self.ai(lambda im: T.inpaint(im, mask))

    # ------------------------------------------------------------ resize
    def _link(self, which):
        if self._linking or self.idx < 0 or not self.keep.get():
            return
        self._linking = True
        try:
            w, h = self.cur.size
            if which == "w" and self.rw.get().isdigit():
                self.rh.set(str(max(1, round(int(self.rw.get()) * h / w))))
            elif which == "h" and self.rh.get().isdigit():
                self.rw.set(str(max(1, round(int(self.rh.get()) * w / h))))
        finally:
            self._linking = False

    def resize_px(self):
        if self.idx < 0:
            return
        try:
            w, h = int(self.rw.get()), int(self.rh.get())
            assert 1 <= w <= 30000 and 1 <= h <= 30000
        except Exception:
            messagebox.showerror("Error", "Enter a valid width and height (whole numbers).")
            return
        self.apply(lambda im: im.resize((w, h), Image.LANCZOS))

    def resize_pct(self):
        if self.idx < 0:
            return
        try:
            p = float(self.pct.get())
            assert 1 <= p <= 500
        except Exception:
            messagebox.showerror("Error", "Enter a percentage between 1 and 500.")
            return
        self.apply(lambda im: im.resize((max(1, int(im.width * p / 100)), max(1, int(im.height * p / 100))), Image.LANCZOS))

    # ------------------------------------------------------------ save
    def _need_image(self):
        if self.idx < 0:
            messagebox.showinfo("Save", "There is no image to save.")
            return False
        return True

    def _size_limit(self):
        """Bytes allowed, 0 for no limit, None if the entry is invalid."""
        if not self.p_limit.get():
            return 0
        try:
            tgt = float(self.tsize.get())
            limit = int(tgt * (1024 * 1024 if self.tunit.get() == "MB" else 1024))
            assert limit > 0
        except Exception:
            messagebox.showerror("Error", "Enter a valid maximum file size.")
            return None
        return limit

    def save_jpg(self):
        if not self._need_image():
            return
        limit = self._size_limit()
        if limit is None:
            return
        path = filedialog.asksaveasfilename(defaultextension=".jpg", filetypes=[("JPEG", "*.jpg")], initialfile="scan.jpg")
        if not path:
            return
        dpi = self.pages[self.idx]["dpi"]
        self.config(cursor="watch")
        self.update()
        note = ""
        try:
            data = T.jpeg_bytes(self.cur, self.quality.get(), dpi=dpi)
            if limit and len(data) > limit:
                data, size = T.compress_to_size(self.cur, limit, dpi=dpi)
                if size != self.cur.size:
                    small = self.cur.resize(size, Image.LANCZOS)
                    data, size = T.compress_to_size(small, limit, dpi=max(1, round(dpi * size[0] / self.cur.width)))
                    note = f"\n(Resolution was reduced to {size[0]}×{size[1]} to fit the size)"
                if len(data) > limit:
                    note += "\n⚠ Could not reach such a small size."
            with open(path, "wb") as f:
                f.write(data)
        except Exception as e:
            self.config(cursor="")
            messagebox.showerror("Error", str(e))
            return
        self.config(cursor="")
        messagebox.showinfo("Saved", f"{path}\nSize: {self._fmt(len(data))}{note}")

    def save_pdf(self):
        if not self.pages:
            messagebox.showinfo("Save", "There are no pages.")
            return
        limit = self._size_limit()
        if limit is None:
            return
        path = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF", "*.pdf")], initialfile="scan.pdf")
        if not path:
            return
        self.config(cursor="watch")
        self.update()
        try:
            # a PDF is written with one DPI, so bring every page to the highest one
            dpi = max(p["dpi"] for p in self.pages)
            imgs = []
            for p in self.pages:
                im = p["cur"].convert("RGB")
                k = dpi / p["dpi"]
                if k != 1:
                    im = im.resize((round(im.width * k), round(im.height * k)), Image.LANCZOS)
                if self.pdfsize.get() == "A4":
                    im = self._fit_a4(im, dpi)
                imgs.append(im)
            data = pdf_within(imgs, dpi, limit) if limit else pdf_bytes(imgs, dpi, self.quality.get())
            with open(path, "wb") as f:
                f.write(data)
        except Exception as e:
            self.config(cursor="")
            messagebox.showerror("Error", str(e))
            return
        self.config(cursor="")
        note = "\n⚠ Could not reach such a small size." if limit and len(data) > limit else ""
        messagebox.showinfo("Saved", f"{path}\n{len(imgs)} page(s), size: {self._fmt(len(data))}{note}")

    @staticmethod
    def _fit_a4(im, dpi):
        W, H = round(8.27 * dpi), round(11.69 * dpi)
        if im.width > im.height:
            W, H = H, W
        im = im.copy()
        im.thumbnail((W, H), Image.LANCZOS)
        page = Image.new("RGB", (W, H), "white")
        page.paste(im, ((W - im.width) // 2, (H - im.height) // 2))
        return page

    @staticmethod
    def _fmt(n):
        return f"{n / 1024 / 1024:.2f} MB" if n >= 1024 * 1024 else f"{n / 1024:.1f} KB"


if __name__ == "__main__":
    App().mainloop()
