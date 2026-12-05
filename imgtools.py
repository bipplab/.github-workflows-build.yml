"""ScanStudio - image processing and AI tools (fully offline)."""
import io
import os
import sys
import tempfile

import cv2
import numpy as np
from PIL import Image


# ---------------------------------------------------------------- conversion
def pil_to_bgr(img):
    return cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)


def bgr_to_pil(arr):
    if arr.ndim == 2:
        return Image.fromarray(arr).convert("RGB")
    return Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))


# ---------------------------------------------------------------- scanner
PNG_FMT = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
PAPER_INCH = {            # (width, height) in inches; None = full scanner bed
    "Full bed (default)": None,
    "A4": (8.27, 11.69), "A5": (5.83, 8.27), "B5": (6.93, 9.84),
    "Letter": (8.5, 11.0), "Legal": (8.5, 14.0),
    "Photo 4x6": (4.0, 6.0), "Photo 3x5": (3.0, 5.0),
}
COLOR_MODES = {"Color": 1, "Grayscale": 2, "Black & White": 4}
SOURCES = {"Flatbed (glass)": 2, "Feeder (ADF)": 1, "Feeder duplex (both sides)": 5}


def _prop(obj, name):
    for p in obj.Properties:
        if p.Name == name:
            return p
    return None


def _setp(obj, name, value):
    p = _prop(obj, name)
    if p is None:
        return False
    try:
        p.Value = int(value)
        return True
    except Exception:
        return False


class ScannerSession:
    """Once a scanner is chosen it stays selected for the whole session."""

    def __init__(self):
        self.device_id = None
        self.name = None
        self._dev = None

    @staticmethod
    def list_scanners():
        import win32com.client
        dm = win32com.client.Dispatch("WIA.DeviceManager")
        out = []
        for info in dm.DeviceInfos:
            if info.Type == 1:  # Scanner
                out.append((info.DeviceID, info.Properties("Name").Value))
        return out

    def select(self, device_id, name):
        if device_id != self.device_id:
            self._dev = None
        self.device_id, self.name = device_id, name

    def _device(self):
        import win32com.client
        if self._dev is None:
            dm = win32com.client.Dispatch("WIA.DeviceManager")
            for info in dm.DeviceInfos:
                if info.DeviceID == self.device_id:
                    self._dev = info.Connect()
                    break
            else:
                raise RuntimeError("The selected scanner was not found. Check that it is on and connected, then press Refresh.")
        return self._dev

    def disconnect(self):
        self._dev = None

    def scan(self, profile):
        """Scan using the profile and return a list of PIL images.
        Returns an empty list if cancelled or nothing was scanned."""
        import win32com.client
        dev = self._device()
        item = dev.Items(1)
        use_dialog = profile.get("use_dialog", False)
        path = os.path.join(tempfile.gettempdir(), "scanstudio_tmp.png")
        images = []

        if use_dialog:
            dlg = win32com.client.Dispatch("WIA.CommonDialog")
            f = dlg.ShowTransfer(item, PNG_FMT, False)   # dialog of the selected scanner only
            if f is not None:
                images.append(self._load(f, path))
            return images

        dpi = int(profile.get("dpi", 200))
        src = SOURCES.get(profile.get("source"), 2)
        _setp(dev, "Document Handling Select", src)
        _setp(item, "Current Intent", 0)
        _setp(item, "Horizontal Resolution", dpi)
        _setp(item, "Vertical Resolution", dpi)
        mode = COLOR_MODES.get(profile.get("color"), 1)
        _setp(item, "Data Type", {1: 3, 2: 2, 4: 0}[mode])  # 3=color 2=gray 0=B/W
        _setp(item, "Horizontal Start Position", 0)
        _setp(item, "Vertical Start Position", 0)
        paper = PAPER_INCH.get(profile.get("paper"))
        if paper:
            w_in, h_in = paper
            for bed_name, ext_name, size in (("Horizontal Bed Size", "Horizontal Extent", w_in),
                                             ("Vertical Bed Size", "Vertical Extent", h_in)):
                px = int(size * dpi)
                bp = _prop(item, bed_name) or _prop(dev, bed_name)
                if bp is not None:
                    try:
                        px = min(px, int(bp.Value / 1000.0 * dpi))
                    except Exception:
                        pass
                _setp(item, ext_name, px)

        feeder = src in (1, 5)
        while True:
            try:
                f = item.Transfer(PNG_FMT)
            except Exception:
                if images:           # reached when the feeder runs out of paper
                    break
                raise
            images.append(self._load(f, path))
            if not feeder:
                break
        return images

    @staticmethod
    def _load(f, path):
        if os.path.exists(path):
            os.remove(path)
        f.SaveFile(path)
        img = Image.open(path)
        img.load()
        try:
            os.remove(path)
        except OSError:
            pass
        return img


# ---------------------------------------------------------------- size / save
def jpeg_bytes(img, quality=92, dpi=None):
    b = io.BytesIO()
    kw = {"quality": int(quality), "optimize": True}
    if dpi:
        kw["dpi"] = (dpi, dpi)
    img.convert("RGB").save(b, "JPEG", **kw)
    return b.getvalue()


def compress_to_size(img, target_bytes, dpi=None):
    """Fit the JPEG within target_bytes.
    Lowers quality first (minimum 35), then reduces resolution step by step."""
    cur = img.convert("RGB")
    for _ in range(40):
        lo, hi, best = 35, 95, None
        while lo <= hi:
            mid = (lo + hi) // 2
            data = jpeg_bytes(cur, mid, dpi)
            if len(data) <= target_bytes:
                best, lo = data, mid + 1
            else:
                hi = mid - 1
        if best is not None:
            return best, cur.size
        w, h = cur.size
        if w < 60 or h < 60:
            break
        cur = cur.resize((int(w * 0.88), int(h * 0.88)), Image.LANCZOS)
    return jpeg_bytes(cur, 15, dpi), cur.size


# ---------------------------------------------------------------- document
def _order_pts(pts):
    rect = np.zeros((4, 2), np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    rect[0] = pts[np.argmin(s)]   # top-left
    rect[2] = pts[np.argmax(s)]   # bottom-right
    rect[1] = pts[np.argmin(d)]   # top-right
    rect[3] = pts[np.argmax(d)]   # bottom-left
    return rect


def auto_document(pil):
    """Find the four corners of the paper in the image and straighten it (perspective correction).
    Returns None if no document is found."""
    img = pil_to_bgr(pil)
    h, w = img.shape[:2]
    sc = 900.0 / max(h, w)
    small = cv2.resize(img, None, fx=sc, fy=sc) if sc < 1 else img.copy()
    if sc >= 1:
        sc = 1.0
    gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    gray = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(gray, 40, 140)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    cnts = sorted(cnts, key=cv2.contourArea, reverse=True)[:8]
    area_min = 0.15 * small.shape[0] * small.shape[1]
    for c in cnts:
        peri = cv2.arcLength(c, True)
        ap = cv2.approxPolyDP(c, 0.02 * peri, True)
        if len(ap) == 4 and cv2.contourArea(ap) > area_min:
            rect = _order_pts(ap.reshape(4, 2).astype(np.float32) / sc)
            tl, tr, br, bl = rect
            wd = int(max(np.linalg.norm(br - bl), np.linalg.norm(tr - tl)))
            ht = int(max(np.linalg.norm(tr - br), np.linalg.norm(tl - bl)))
            if wd < 50 or ht < 50:
                continue
            dst = np.array([[0, 0], [wd - 1, 0], [wd - 1, ht - 1], [0, ht - 1]], np.float32)
            M = cv2.getPerspectiveTransform(rect, dst)
            return bgr_to_pil(cv2.warpPerspective(img, M, (wd, ht)))
    return None


def deskew(pil):
    """Straighten a skewed scan using text lines. Returns (angle, image)."""
    img = pil_to_bgr(pil)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.bitwise_not(gray)
    thr = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    coords = np.column_stack(np.where(thr > 0))
    if len(coords) < 100:
        return 0.0, pil
    a = cv2.minAreaRect(coords.astype(np.float32))[-1]
    # angle range differs between OpenCV versions; normalise it
    if a > 45:
        a = a - 90
    if a < -45:
        a = a + 90
    angle = a
    if abs(angle) < 0.15 or abs(angle) > 30:
        return 0.0, pil
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), -angle, 1.0)
    out = cv2.warpAffine(img, M, (w, h), flags=cv2.INTER_CUBIC,
                         borderMode=cv2.BORDER_REPLICATE)
    return angle, bgr_to_pil(out)


def scan_clean(pil, bw=False):
    """Remove shadows/uneven lighting and whiten the paper. bw=True gives pure black & white."""
    gray = cv2.cvtColor(pil_to_bgr(pil), cv2.COLOR_BGR2GRAY)
    dil = cv2.dilate(gray, np.ones((7, 7), np.uint8))
    bg = cv2.medianBlur(dil, 21)
    norm = cv2.divide(gray, bg, scale=255)
    if bw:
        norm = cv2.threshold(norm, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    else:
        norm = cv2.normalize(norm, None, 0, 255, cv2.NORM_MINMAX)
    return bgr_to_pil(norm)


def auto_enhance(pil):
    """Automatically improve contrast (CLAHE) and sharpness of a color image."""
    img = pil_to_bgr(pil)
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    l, a, b = cv2.split(lab)
    l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l)
    out = cv2.cvtColor(cv2.merge((l, a, b)), cv2.COLOR_LAB2BGR)
    blur = cv2.GaussianBlur(out, (0, 0), 1.2)
    out = cv2.addWeighted(out, 1.5, blur, -0.5, 0)
    return bgr_to_pil(out)


def denoise(pil):
    return bgr_to_pil(cv2.fastNlMeansDenoisingColored(pil_to_bgr(pil), None, 6, 6, 7, 21))


def upscale2x(pil):
    w, h = pil.size
    big = pil.convert("RGB").resize((w * 2, h * 2), Image.LANCZOS)
    img = pil_to_bgr(big)
    blur = cv2.GaussianBlur(img, (0, 0), 1.0)
    return bgr_to_pil(cv2.addWeighted(img, 1.4, blur, -0.4, 0))


def inpaint(pil, mask_l):
    """Magic eraser: fill the masked area (L image, white = erase) from its surroundings."""
    img = pil_to_bgr(pil)
    m = np.array(mask_l.convert("L"))
    m = (m > 0).astype(np.uint8) * 255
    m = cv2.dilate(m, np.ones((5, 5), np.uint8), iterations=1)
    return bgr_to_pil(cv2.inpaint(img, m, 5, cv2.INPAINT_TELEA))


# ---------------------------------------------------------------- AI background removal
def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def remove_background(pil, white_bg=True):
    """Remove the background with a neural network (rembg / U2-Net).
    The model file (u2net.onnx or u2netp.onnx) must be in the app's 'models' folder
    so it works without internet."""
    models = os.path.join(app_dir(), "models")
    os.environ["U2NET_HOME"] = models
    try:
        from rembg import new_session, remove
    except ImportError:
        raise RuntimeError("rembg is not installed. See README: pip install rembg onnxruntime")
    name = None
    for n in ("u2net", "u2netp", "isnet-general-use"):
        if os.path.exists(os.path.join(models, n + ".onnx")):
            name = n
            break
    if name is None:
        raise RuntimeError(
            "AI model file not found.\nPut u2net.onnx in the 'models' folder (see README).")
    out = remove(pil.convert("RGB"), session=new_session(name))
    if white_bg:
        bg = Image.new("RGB", out.size, (255, 255, 255))
        bg.paste(out, mask=out.split()[3])
        return bg
    return out
