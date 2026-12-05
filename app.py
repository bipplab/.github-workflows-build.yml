"""ScanStudio - অফলাইন স্ক্যান, এডিট, ক্রপ, রিসাইজ ও PDF/JPG সেভ।"""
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


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("ScanStudio - অফলাইন স্ক্যানার ও ইমেজ এডিটর")
        self.geometry("1280x780")
        self.minsize(1000, 640)

        self.pages = []          # প্রতিটি: {"orig": PIL, "cur": PIL}
        self.idx = -1
        self.history = []        # undo স্ট্যাক (বর্তমান পেজের)
        self.mode = "crop"       # crop | erase
        self.crop_box = None     # ক্যানভাস কোঅর্ডিনেটে (x0,y0,x1,y1)
        self.drag = None
        self.erase_mask = None   # মূল ছবির সাইজের L মাস্ক
        self.brush = tk.IntVar(value=25)
        self.zoom = 1.0
        self.off = (0, 0)
        self.tkimg = None

        self.session = T.ScannerSession()   # একবার বাছা স্ক্যানার সেশন জুড়ে থাকে
        self.scanners = []                  # [(device_id, name)]
        self.profiles = self._load_profiles()
        self._build_ui()
        self._bind_keys()
        self.after(300, self.refresh_scanners)

    # ------------------------------------------------------------ UI
    def _build_ui(self):
        top = ttk.Frame(self, padding=4)
        top.pack(fill="x")
        for text, cmd in [
            ("📷 স্ক্যান", self.do_scan), ("📂 ছবি খুলুন", self.do_open),
            ("↶ আনডু", self.undo), ("⟲ রিসেট", self.reset),
            ("🗑 পেজ মুছুন", self.del_page),
        ]:
            ttk.Button(top, text=text, command=cmd).pack(side="left", padx=2)
        ttk.Separator(top, orient="vertical").pack(side="left", fill="y", padx=6)
        ttk.Button(top, text="💾 JPG সেভ", command=self.save_jpg).pack(side="left", padx=2)
        ttk.Button(top, text="📄 PDF সেভ (সব পেজ)", command=self.save_pdf).pack(side="left", padx=2)

        body = ttk.Panedwindow(self, orient="horizontal")
        body.pack(fill="both", expand=True)

        # বাম: পেজ লিস্ট
        left = ttk.Frame(body, width=150)
        body.add(left, weight=0)
        ttk.Label(left, text="পেজসমূহ").pack(anchor="w", padx=4)
        self.listbox = tk.Listbox(left, exportselection=False, width=16)
        self.listbox.pack(fill="both", expand=True, padx=4, pady=2)
        self.listbox.bind("<<ListboxSelect>>", self._on_select)
        mv = ttk.Frame(left)
        mv.pack(fill="x", padx=4, pady=2)
        ttk.Button(mv, text="▲", width=4, command=lambda: self.move_page(-1)).pack(side="left")
        ttk.Button(mv, text="▼", width=4, command=lambda: self.move_page(1)).pack(side="left", padx=2)

        # মাঝ: ক্যানভাস
        mid = ttk.Frame(body)
        body.add(mid, weight=1)
        self.canvas = tk.Canvas(mid, bg="#2b2b2b", highlightthickness=0, cursor="crosshair")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self._press)
        self.canvas.bind("<B1-Motion>", self._motion)
        self.canvas.bind("<ButtonRelease-1>", self._release)
        self.status = ttk.Label(mid, text="স্ক্যান করুন অথবা ছবি খুলুন", anchor="w")
        self.status.pack(fill="x")

        # ডান: টুলস
        right = ttk.Frame(body, width=290)
        body.add(right, weight=0)
        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, padx=4, pady=4)
        self._tab_scan(nb)
        self._tab_edit(nb)
        self._tab_ai(nb)
        self._tab_resize(nb)

    # ------------------------------------------------------------ স্ক্যান ট্যাব ও প্রোফাইল
    PROFILE_FILE = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), "ScanStudio", "profiles.json")
    DEFAULT_PROFILES = {
        "ডকুমেন্ট A4 - সাদা-কালো 200dpi": {"color": "সাদা-কালো", "dpi": 200, "paper": "A4", "source": "ফ্ল্যাটবেড (গ্লাস)", "use_dialog": False, "auto_crop": False, "deskew": True, "clean": True},
        "ডকুমেন্ট A4 - রঙিন 200dpi": {"color": "রঙিন", "dpi": 200, "paper": "A4", "source": "ফ্ল্যাটবেড (গ্লাস)", "use_dialog": False, "auto_crop": False, "deskew": True, "clean": False},
        "ছবি 4x6 - 300dpi": {"color": "রঙিন", "dpi": 300, "paper": "ছবি 4x6", "source": "ফ্ল্যাটবেড (গ্লাস)", "use_dialog": False, "auto_crop": False, "deskew": False, "clean": False},
    }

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
            messagebox.showerror("ত্রুটি", f"প্রোফাইল সেভ হয়নি: {e}")

    def _tab_scan(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="📷 স্ক্যান")

        ttk.Label(f, text="স্ক্যানার (একবার বাছলেই হবে)", font=("", 10, "bold")).pack(anchor="w")
        self.scanner_var = tk.StringVar()
        self.scanner_cb = ttk.Combobox(f, textvariable=self.scanner_var, state="readonly")
        self.scanner_cb.pack(fill="x", pady=2)
        self.scanner_cb.bind("<<ComboboxSelected>>", self._on_scanner)
        r = ttk.Frame(f)
        r.pack(fill="x")
        ttk.Button(r, text="🔄 রিফ্রেশ", command=self.refresh_scanners).pack(side="left")
        self.scanner_lbl = ttk.Label(r, text="", foreground="#0a7d2c")
        self.scanner_lbl.pack(side="left", padx=6)

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="স্ক্যান প্রোফাইল", font=("", 10, "bold")).pack(anchor="w")
        self.profile_var = tk.StringVar()
        self.profile_cb = ttk.Combobox(f, textvariable=self.profile_var, state="readonly")
        self.profile_cb.pack(fill="x", pady=2)
        self.profile_cb.bind("<<ComboboxSelected>>", self._on_profile)

        self.p_color = tk.StringVar(value="রঙিন")
        self.p_dpi = tk.StringVar(value="200")
        self.p_paper = tk.StringVar(value="A4")
        self.p_source = tk.StringVar(value="ফ্ল্যাটবেড (গ্লাস)")
        self.p_dialog = tk.BooleanVar(value=False)
        self.p_crop = tk.BooleanVar(value=False)
        self.p_deskew = tk.BooleanVar(value=False)
        self.p_clean = tk.BooleanVar(value=False)

        def row(label, widget):
            r = ttk.Frame(f)
            r.pack(fill="x", pady=1)
            ttk.Label(r, text=label, width=9).pack(side="left")
            widget(r).pack(side="left", fill="x", expand=True)
        row("রঙ", lambda p: ttk.Combobox(p, textvariable=self.p_color, values=list(T.COLOR_MODES), state="readonly"))
        row("DPI", lambda p: ttk.Combobox(p, textvariable=self.p_dpi, values=["100", "150", "200", "300", "400", "600", "1200"]))
        row("কাগজ", lambda p: ttk.Combobox(p, textvariable=self.p_paper, values=list(T.PAPER_INCH), state="readonly"))
        row("সোর্স", lambda p: ttk.Combobox(p, textvariable=self.p_source, values=list(T.SOURCES), state="readonly"))
        ttk.Checkbutton(f, text="স্ক্যানারের নিজস্ব ডায়ালগ ব্যবহার (উপরের সেটিং বাদ)", variable=self.p_dialog).pack(anchor="w", pady=(4, 0))
        ttk.Label(f, text="স্ক্যানের পর স্বয়ংক্রিয়ভাবে:", foreground="#666").pack(anchor="w", pady=(6, 0))
        ttk.Checkbutton(f, text="অটো ডকুমেন্ট ক্রপ", variable=self.p_crop).pack(anchor="w")
        ttk.Checkbutton(f, text="অটো সোজা (Deskew)", variable=self.p_deskew).pack(anchor="w")
        ttk.Checkbutton(f, text="ছায়া দূর / ক্লিন", variable=self.p_clean).pack(anchor="w")

        r = ttk.Frame(f)
        r.pack(fill="x", pady=6)
        ttk.Button(r, text="💾 প্রোফাইল সেভ", command=self.save_profile).pack(side="left")
        ttk.Button(r, text="🗑 মুছুন", command=self.delete_profile).pack(side="left", padx=4)

        big = ttk.Button(f, text="📷  স্ক্যান শুরু করুন", command=self.do_scan)
        big.pack(fill="x", pady=(8, 0), ipady=6)
        ttk.Label(f, text="একই সেটিংয়ে বারবার স্ক্যান করলে স্ক্যানার আর জিজ্ঞেস করবে না",
                  foreground="#666", wraplength=250).pack(anchor="w", pady=2)
        self._refresh_profile_list(select=next(iter(self.profiles)))

    def _refresh_profile_list(self, select=None):
        names = list(self.profiles)
        self.profile_cb["values"] = names
        if select and select in self.profiles:
            self.profile_var.set(select)
            self._apply_profile(self.profiles[select])

    def _apply_profile(self, p):
        self.p_color.set(p.get("color", "রঙিন"))
        self.p_dpi.set(str(p.get("dpi", 200)))
        self.p_paper.set(p.get("paper", "A4"))
        self.p_source.set(p.get("source", "ফ্ল্যাটবেড (গ্লাস)"))
        self.p_dialog.set(bool(p.get("use_dialog", False)))
        self.p_crop.set(bool(p.get("auto_crop", False)))
        self.p_deskew.set(bool(p.get("deskew", False)))
        self.p_clean.set(bool(p.get("clean", False)))

    def _current_profile(self):
        try:
            dpi = max(50, min(1200, int(self.p_dpi.get())))
        except ValueError:
            dpi = 200
        return {"color": self.p_color.get(), "dpi": dpi, "paper": self.p_paper.get(),
                "source": self.p_source.get(), "use_dialog": self.p_dialog.get(),
                "auto_crop": self.p_crop.get(), "deskew": self.p_deskew.get(),
                "clean": self.p_clean.get()}

    def _on_profile(self, _=None):
        p = self.profiles.get(self.profile_var.get())
        if p:
            self._apply_profile(p)

    def save_profile(self):
        from tkinter import simpledialog
        name = simpledialog.askstring("প্রোফাইল সেভ", "প্রোফাইলের নাম দিন (একই নাম দিলে আপডেট হবে):",
                                      initialvalue=self.profile_var.get(), parent=self)
        if not name or not name.strip():
            return
        name = name.strip()
        self.profiles[name] = self._current_profile()
        self._save_profiles()
        self._refresh_profile_list(select=name)

    def delete_profile(self):
        name = self.profile_var.get()
        if name in self.profiles and messagebox.askyesno("মুছুন", f"'{name}' প্রোফাইল মুছবেন?"):
            del self.profiles[name]
            if not self.profiles:
                self.profiles = json.loads(json.dumps(self.DEFAULT_PROFILES))
            self._save_profiles()
            self._refresh_profile_list(select=next(iter(self.profiles)))

    # --- স্ক্যানার সিলেকশন (সেশনে একবার)
    def refresh_scanners(self):
        try:
            self.scanners = T.ScannerSession.list_scanners()
        except ImportError:
            self.scanner_lbl.config(text="pywin32 নেই", foreground="#c00")
            return
        except Exception as e:
            self.scanners = []
            self.scanner_lbl.config(text="স্ক্যানার খোঁজা যায়নি", foreground="#c00")
            return
        names = [n for _, n in self.scanners]
        self.scanner_cb["values"] = names
        if not names:
            self.scanner_var.set("")
            self.scanner_lbl.config(text="কোনো স্ক্যানার পাওয়া যায়নি", foreground="#c00")
            return
        # আগে বাছা স্ক্যানার থাকলে সেটিই রাখি; একটিমাত্র থাকলে নিজে থেকে বাছি
        if self.session.name in names:
            self.scanner_var.set(self.session.name)
        elif len(names) == 1:
            self.scanner_var.set(names[0])
            self._on_scanner()
        self.scanner_lbl.config(text=f"{len(names)}টি পাওয়া গেছে", foreground="#0a7d2c")

    def _on_scanner(self, _=None):
        for did, name in self.scanners:
            if name == self.scanner_var.get():
                self.session.select(did, name)
                self.scanner_lbl.config(text="✔ নির্বাচিত", foreground="#0a7d2c")
                return

    def _tab_edit(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="এডিট")
        ttk.Label(f, text="ক্রপ", font=("", 10, "bold")).pack(anchor="w")
        ttk.Label(f, text="ছবির ওপর মাউস টেনে এরিয়া বাছুন", foreground="#666").pack(anchor="w")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Button(r, text="✂ ক্রপ করুন", command=self.apply_crop).pack(side="left")
        ttk.Button(r, text="বাছাই বাতিল", command=self.clear_crop).pack(side="left", padx=4)

        ttk.Label(f, text="ঘোরানো / ফ্লিপ", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Button(r, text="⟲ 90°", width=7, command=lambda: self.apply(lambda im: im.rotate(90, expand=True))).pack(side="left")
        ttk.Button(r, text="⟳ 90°", width=7, command=lambda: self.apply(lambda im: im.rotate(-90, expand=True))).pack(side="left", padx=2)
        ttk.Button(r, text="↔", width=4, command=lambda: self.apply(ImageOps.mirror)).pack(side="left")
        ttk.Button(r, text="↕", width=4, command=lambda: self.apply(ImageOps.flip)).pack(side="left", padx=2)

        ttk.Label(f, text="উজ্জ্বলতা / কনট্রাস্ট / রঙ", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        self.br = tk.DoubleVar(value=1.0)
        self.ct = tk.DoubleVar(value=1.0)
        self.sa = tk.DoubleVar(value=1.0)
        self.sh = tk.DoubleVar(value=1.0)
        for lbl, var in [("উজ্জ্বলতা", self.br), ("কনট্রাস্ট", self.ct), ("রঙ", self.sa), ("শার্পনেস", self.sh)]:
            row = ttk.Frame(f)
            row.pack(fill="x")
            ttk.Label(row, text=lbl, width=10).pack(side="left")
            ttk.Scale(row, from_=0.2, to=2.0, variable=var, command=lambda e: self.preview_adjust()).pack(side="left", fill="x", expand=True)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=4)
        ttk.Button(r, text="প্রয়োগ", command=self.commit_adjust).pack(side="left")
        ttk.Button(r, text="স্লাইডার রিসেট", command=self.reset_sliders).pack(side="left", padx=4)

        ttk.Label(f, text="ফিল্টার", font=("", 10, "bold")).pack(anchor="w", pady=(10, 0))
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Button(r, text="ধূসর", command=lambda: self.apply(lambda im: ImageOps.grayscale(im).convert("RGB"))).pack(side="left")
        ttk.Button(r, text="উল্টো রঙ", command=lambda: self.apply(lambda im: ImageOps.invert(im.convert("RGB")))).pack(side="left", padx=2)

    def _tab_ai(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="🤖 AI টুল")
        def b(text, cmd, tip):
            ttk.Button(f, text=text, command=cmd).pack(fill="x", pady=(8, 0))
            ttk.Label(f, text=tip, foreground="#666", wraplength=250).pack(anchor="w")
        b("📐 অটো ডকুমেন্ট ক্রপ", lambda: self.ai(T.auto_document, "ডকুমেন্টের কোণা পাওয়া যায়নি। ব্যাকগ্রাউন্ডের সাথে কাগজের রঙের পার্থক্য থাকলে ভালো কাজ করে।"),
          "ছবিতে কাগজ খুঁজে চার কোণা সোজা করে কেটে নেয়")
        b("📏 অটো সোজা (Deskew)", self.ai_deskew, "বাঁকা স্ক্যান লেখা দেখে সোজা করে")
        b("🧹 স্ক্যান ক্লিন (ছায়া দূর)", lambda: self.ai(T.scan_clean), "কাগজ সাদা ও লেখা পরিষ্কার করে")
        b("⚫ সাদা-কালো ডকুমেন্ট", lambda: self.ai(lambda im: T.scan_clean(im, bw=True)), "ছোট ফাইল সাইজের জন্য সেরা")
        b("✨ অটো এনহান্স", lambda: self.ai(T.auto_enhance), "রঙিন ছবির কনট্রাস্ট ও ধার বাড়ায়")
        b("🔇 নয়েজ কমান", lambda: self.ai(T.denoise), "দানা/নয়েজ কমায় (একটু সময় লাগে)")
        b("🔍 ২x বড় ও শার্প", lambda: self.ai(T.upscale2x), "রেজোলিউশন দ্বিগুণ করে")
        b("🖼 ব্যাকগ্রাউন্ড রিমুভ (AI)", lambda: self.ai(T.remove_background), "নিউরাল মডেল দিয়ে, ইন্টারনেট ছাড়াই। models/u2net.onnx লাগবে")
        ttk.Separator(f).pack(fill="x", pady=10)
        ttk.Button(f, text="🪄 ম্যাজিক ইরেজার চালু/বন্ধ", command=self.toggle_erase).pack(fill="x")
        ttk.Label(f, text="চালু করে মুছতে চাওয়া জায়গার ওপর মাউস ঘষুন, তারপর নিচের বোতাম চাপুন",
                  foreground="#666", wraplength=250).pack(anchor="w")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=2)
        ttk.Label(row, text="ব্রাশ").pack(side="left")
        ttk.Scale(row, from_=5, to=100, variable=self.brush).pack(side="left", fill="x", expand=True)
        ttk.Button(f, text="মুছে ফেলুন (Inpaint)", command=self.do_erase).pack(fill="x")

    def _tab_resize(self, nb):
        f = ttk.Frame(nb, padding=8)
        nb.add(f, text="রিসাইজ / সেভ")
        ttk.Label(f, text="পিক্সেল অনুযায়ী", font=("", 10, "bold")).pack(anchor="w")
        self.rw = tk.StringVar()
        self.rh = tk.StringVar()
        self.keep = tk.BooleanVar(value=True)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="প্রস্থ").pack(side="left")
        ttk.Entry(r, textvariable=self.rw, width=7).pack(side="left", padx=2)
        ttk.Label(r, text="উচ্চতা").pack(side="left")
        ttk.Entry(r, textvariable=self.rh, width=7).pack(side="left", padx=2)
        ttk.Checkbutton(f, text="অনুপাত ঠিক রাখুন", variable=self.keep).pack(anchor="w")
        self.rw.trace_add("write", lambda *a: self._link("w"))
        self.rh.trace_add("write", lambda *a: self._link("h"))
        self._linking = False
        ttk.Button(f, text="পিক্সেল রিসাইজ প্রয়োগ", command=self.resize_px).pack(fill="x", pady=2)

        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="শতাংশ %").pack(side="left")
        self.pct = tk.StringVar(value="50")
        ttk.Entry(r, textvariable=self.pct, width=5).pack(side="left", padx=2)
        ttk.Button(r, text="প্রয়োগ", command=self.resize_pct).pack(side="left")

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="ফাইল সাইজ অনুযায়ী (JPG)", font=("", 10, "bold")).pack(anchor="w")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="সর্বোচ্চ").pack(side="left")
        self.tsize = tk.StringVar(value="500")
        ttk.Entry(r, textvariable=self.tsize, width=8).pack(side="left", padx=2)
        self.tunit = tk.StringVar(value="KB")
        ttk.Combobox(r, textvariable=self.tunit, values=["KB", "MB"], width=4, state="readonly").pack(side="left")
        ttk.Button(f, text="📉 এই সাইজে JPG সেভ", command=self.save_jpg_size).pack(fill="x", pady=2)
        ttk.Label(f, text="প্রথমে কোয়ালিটি কমায়, দরকার হলে রেজোলিউশনও কমায়",
                  foreground="#666", wraplength=250).pack(anchor="w")

        ttk.Separator(f).pack(fill="x", pady=8)
        ttk.Label(f, text="সেভ সেটিং", font=("", 10, "bold")).pack(anchor="w")
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="JPG কোয়ালিটি").pack(side="left")
        self.quality = tk.IntVar(value=92)
        ttk.Scale(r, from_=30, to=100, variable=self.quality).pack(side="left", fill="x", expand=True)
        self.qlabel = ttk.Label(r, text="92", width=3)
        self.qlabel.pack(side="left")
        self.quality.trace_add("write", lambda *a: self.qlabel.config(text=str(self.quality.get())))
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="PDF পেজ সাইজ").pack(side="left")
        self.pdfsize = tk.StringVar(value="ছবির সমান")
        ttk.Combobox(r, textvariable=self.pdfsize, values=["ছবির সমান", "A4"], width=10, state="readonly").pack(side="left", padx=2)
        r = ttk.Frame(f)
        r.pack(fill="x", pady=2)
        ttk.Label(r, text="PDF সর্বোচ্চ সাইজ (ঐচ্ছিক)").pack(side="left")
        self.pdfmax = tk.StringVar(value="")
        ttk.Entry(r, textvariable=self.pdfmax, width=6).pack(side="left", padx=2)
        ttk.Label(r, text="MB").pack(side="left")

    def _bind_keys(self):
        self.bind("<Control-z>", lambda e: self.undo())
        self.bind("<Control-s>", lambda e: self.save_jpg())
        self.bind("<Escape>", lambda e: self.clear_crop())

    # ------------------------------------------------------------ পেজ ব্যবস্থাপনা
    @property
    def cur(self):
        return self.pages[self.idx]["cur"] if self.idx >= 0 else None

    def add_page(self, img):
        img = ImageOps.exif_transpose(img).convert("RGB")
        self.pages.append({"orig": img.copy(), "cur": img})
        self.idx = len(self.pages) - 1
        self.refresh_list()
        self.history.clear()
        self.after_change(fit=True)

    def refresh_list(self):
        self.listbox.delete(0, "end")
        for i, p in enumerate(self.pages):
            self.listbox.insert("end", f"পেজ {i + 1}  ({p['cur'].width}×{p['cur'].height})")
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

    # ------------------------------------------------------------ স্ক্যান / ওপেন
    def do_scan(self):
        if not self.session.device_id:
            self.refresh_scanners()
            if not self.session.device_id:
                messagebox.showinfo("স্ক্যানার", "ডান পাশের 'স্ক্যান' ট্যাব থেকে আগে একটি স্ক্যানার বেছে নিন।\n"
                                    "(স্ক্যানার চালু ও যুক্ত আছে কিনা দেখে 'রিফ্রেশ' চাপুন)")
                return
        prof = self._current_profile()
        self.config(cursor="watch")
        self.status.config(text="স্ক্যান হচ্ছে... অপেক্ষা করুন")
        self.update()
        try:
            imgs = self.session.scan(prof)
        except ImportError:
            self.config(cursor="")
            messagebox.showerror("ত্রুটি", "pywin32 ইনস্টল নেই। শুধু Windows এ স্ক্যান কাজ করবে।\npip install pywin32")
            return
        except Exception as e:
            self.config(cursor="")
            self.session.disconnect()   # পরের চেষ্টায় নতুন করে সংযোগ
            messagebox.showerror(
                "স্ক্যান ব্যর্থ",
                f"স্ক্যান করা যায়নি।\n\n• স্ক্যানার চালু ও যুক্ত আছে কিনা দেখুন\n• ফিডারে কাগজ আছে কিনা দেখুন (ফিডার মোডে)\n• কাগজের সাইজ/DPI কমিয়ে চেষ্টা করুন\n\nবিস্তারিত: {e}")
            self.redraw()
            return
        self.config(cursor="")
        for img in imgs:
            try:
                img = self._post_scan(img, prof)
            except Exception:
                pass
            self.add_page(img)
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
            img = T.scan_clean(img, bw=(prof.get("color") == "সাদা-কালো"))
        return img

    def do_open(self):
        paths = filedialog.askopenfilenames(
            title="ছবি বাছুন", filetypes=[("ছবি", "*.jpg *.jpeg *.png *.bmp *.tif *.tiff *.webp"), ("সব", "*.*")])
        for p in paths:
            try:
                self.add_page(Image.open(p))
            except Exception as e:
                messagebox.showerror("ত্রুটি", f"{os.path.basename(p)} খোলা যায়নি: {e}")

    # ------------------------------------------------------------ ইতিহাস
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
        if messagebox.askyesno("রিসেট", "এই পেজের সব পরিবর্তন বাতিল করে মূল ছবিতে ফিরবেন?"):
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

    # ------------------------------------------------------------ ক্যানভাস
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
        self.status.config(text=f"{self.cur.width}×{self.cur.height} px   |   জুম {int(self.zoom * 100)}%   |   মোড: {'ইরেজার' if self.mode == 'erase' else 'ক্রপ'}")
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
                    self.drag = ("resize", name)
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
        if k == "new":
            sx, sy = self.drag[1], self.drag[2]
            self.crop_box = (min(sx, x), min(sy, y), max(sx, x), max(sy, y))
        elif k == "move":
            dx, dy = x - self.drag[1], y - self.drag[2]
            x0, y0, x1, y1 = self.crop_box
            l, t = self.off
            r, b = l + int(self.cur.width * self.zoom), t + int(self.cur.height * self.zoom)
            dx = max(l - x0, min(r - x1, dx))
            dy = max(t - y0, min(b - y1, dy))
            self.crop_box = (x0 + dx, y0 + dy, x1 + dx, y1 + dy)
            self.drag = ("move", x, y)
        elif k == "resize":
            x0, y0, x1, y1 = self.crop_box
            n = self.drag[1]
            if "l" in n: x0 = x
            if "r" in n: x1 = x
            if "t" in n: y0 = y
            if "b" in n: y1 = y
            self.crop_box = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
            self.drag = ("resize", n)
            # হ্যান্ডেল উল্টে গেলে নাম ঠিক করা
            ax0, ay0, ax1, ay1 = self.crop_box
            self.drag = ("resize", n)
        self.redraw()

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

    # ------------------------------------------------------------ ক্রপ
    def apply_crop(self):
        if self.idx < 0:
            return
        if not self.crop_box:
            messagebox.showinfo("ক্রপ", "আগে ছবির ওপর মাউস টেনে এরিয়া বাছুন।")
            return
        x0, y0, x1, y1 = self.crop_box
        a = self._to_img(x0, y0)
        b = self._to_img(x1, y1)
        if b[0] - a[0] < 2 or b[1] - a[1] < 2:
            return
        self.push()
        self.pages[self.idx]["cur"] = self.cur.crop((a[0], a[1], b[0], b[1]))
        self.after_change(fit=True)

    def clear_crop(self):
        self.crop_box = None
        self.redraw()

    # ------------------------------------------------------------ অ্যাডজাস্ট
    def _adjusted(self, im):
        im = ImageEnhance.Brightness(im).enhance(self.br.get())
        im = ImageEnhance.Contrast(im).enhance(self.ct.get())
        im = ImageEnhance.Color(im).enhance(self.sa.get())
        im = ImageEnhance.Sharpness(im).enhance(self.sh.get())
        return im

    def preview_adjust(self):
        if self.idx < 0:
            return
        # দ্রুত প্রিভিউয়ের জন্য ছোট কপিতে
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
            messagebox.showinfo("AI", "আগে একটি ছবি খুলুন বা স্ক্যান করুন।")
            return
        src = self.cur.copy()
        self.config(cursor="watch")
        self.status.config(text="প্রসেসিং চলছে... অপেক্ষা করুন")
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
                messagebox.showerror("AI ত্রুটি", result["err"])
                self.redraw()
            elif result.get("img") is None:
                messagebox.showinfo("ফলাফল নেই", fail_msg or "কোনো ফলাফল পাওয়া যায়নি।")
                self.redraw()
            else:
                self.push()
                self.pages[self.idx]["cur"] = result["img"].convert("RGB")
                self.after_change(fit=True)

        t = threading.Thread(target=work, daemon=True)
        t.start()
        poll()

    def ai_deskew(self):
        def f(im):
            ang, out = T.deskew(im)
            return out if ang else None
        self.ai(f, "ছবি আগে থেকেই সোজা, কিছু বদলানোর দরকার নেই।")

    def toggle_erase(self):
        self.mode = "erase" if self.mode == "crop" else "crop"
        self.crop_box = None
        self.erase_mask = None
        self.canvas.config(cursor="circle" if self.mode == "erase" else "crosshair")
        self.redraw()

    def do_erase(self):
        if self.idx < 0 or self.erase_mask is None:
            messagebox.showinfo("ইরেজার", "ইরেজার চালু করে আগে মুছতে চাওয়া জায়গায় ঘষুন।")
            return
        mask = self.erase_mask
        self.ai(lambda im: T.inpaint(im, mask))

    # ------------------------------------------------------------ রিসাইজ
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
            messagebox.showerror("ত্রুটি", "সঠিক প্রস্থ ও উচ্চতা দিন (পূর্ণসংখ্যা)।")
            return
        self.apply(lambda im: im.resize((w, h), Image.LANCZOS))

    def resize_pct(self):
        if self.idx < 0:
            return
        try:
            p = float(self.pct.get())
            assert 1 <= p <= 500
        except Exception:
            messagebox.showerror("ত্রুটি", "১ থেকে ৫০০ এর মধ্যে শতাংশ দিন।")
            return
        self.apply(lambda im: im.resize((max(1, int(im.width * p / 100)), max(1, int(im.height * p / 100))), Image.LANCZOS))

    # ------------------------------------------------------------ সেভ
    def _need_image(self):
        if self.idx < 0:
            messagebox.showinfo("সেভ", "সেভ করার মতো কোনো ছবি নেই।")
            return False
        return True

    def save_jpg(self):
        if not self._need_image():
            return
        path = filedialog.asksaveasfilename(defaultextension=".jpg", filetypes=[("JPEG", "*.jpg")], initialfile="scan.jpg")
        if not path:
            return
        data = T.jpeg_bytes(self.cur, self.quality.get(), dpi=300)
        with open(path, "wb") as f:
            f.write(data)
        messagebox.showinfo("সেভ হয়েছে", f"{path}\nসাইজ: {self._fmt(len(data))}")

    def save_jpg_size(self):
        if not self._need_image():
            return
        try:
            tgt = float(self.tsize.get())
            assert tgt > 0
        except Exception:
            messagebox.showerror("ত্রুটি", "সঠিক সাইজ সংখ্যা দিন।")
            return
        tgt_bytes = int(tgt * (1024 * 1024 if self.tunit.get() == "MB" else 1024))
        path = filedialog.asksaveasfilename(defaultextension=".jpg", filetypes=[("JPEG", "*.jpg")], initialfile="scan_small.jpg")
        if not path:
            return
        self.config(cursor="watch")
        self.update()
        data, size = T.compress_to_size(self.cur, tgt_bytes, dpi=300)
        self.config(cursor="")
        with open(path, "wb") as f:
            f.write(data)
        note = ""
        if size != self.cur.size:
            note = f"\n(সাইজ ছোট করতে রেজোলিউশন কমে {size[0]}×{size[1]} হয়েছে)"
        if len(data) > tgt_bytes:
            note += "\n⚠ এত কম সাইজে পৌঁছানো সম্ভব হয়নি।"
        messagebox.showinfo("সেভ হয়েছে", f"{path}\nসাইজ: {self._fmt(len(data))}{note}")

    def save_pdf(self):
        if not self.pages:
            messagebox.showinfo("সেভ", "কোনো পেজ নেই।")
            return
        path = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF", "*.pdf")], initialfile="scan.pdf")
        if not path:
            return
        self.config(cursor="watch")
        self.update()
        imgs = [p["cur"].convert("RGB") for p in self.pages]
        limit = None
        try:
            if self.pdfmax.get().strip():
                limit = float(self.pdfmax.get()) * 1024 * 1024
        except ValueError:
            pass
        try:
            if limit:
                per = limit / len(imgs) * 0.93
                imgs = [Image.open(io.BytesIO(T.compress_to_size(im, int(per))[0])) for im in imgs]
                q = 100
            else:
                q = self.quality.get()
            if self.pdfsize.get() == "A4":
                imgs = [self._fit_a4(im) for im in imgs]
            imgs[0].save(path, "PDF", save_all=True, append_images=imgs[1:], resolution=200.0, quality=q)
        except Exception as e:
            self.config(cursor="")
            messagebox.showerror("ত্রুটি", str(e))
            return
        self.config(cursor="")
        sz = os.path.getsize(path)
        messagebox.showinfo("সেভ হয়েছে", f"{path}\n{len(imgs)} পেজ, সাইজ: {self._fmt(sz)}")

    @staticmethod
    def _fit_a4(im):
        W, H = 1654, 2339  # 200 DPI এ A4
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
