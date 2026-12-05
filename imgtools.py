"""ScanStudio - ইমেজ প্রসেসিং ও AI টুল (সম্পূর্ণ অফলাইন)।"""
import io
import os
import sys
import tempfile

import cv2
import numpy as np
from PIL import Image


# ---------------------------------------------------------------- রূপান্তর
def pil_to_bgr(img):
    return cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2BGR)


def bgr_to_pil(arr):
    if arr.ndim == 2:
        return Image.fromarray(arr).convert("RGB")
    return Image.fromarray(cv2.cvtColor(arr, cv2.COLOR_BGR2RGB))


# ---------------------------------------------------------------- স্ক্যানার
def scan_wia():
    """Windows WIA দিয়ে স্ক্যান। যেকোনো WIA-সাপোর্টেড স্ক্যানারে কাজ করে।
    স্ক্যানারের নিজস্ব ডায়ালগ খোলে (DPI, রঙ, এরিয়া সেখানেই ঠিক করা যায়)।
    ক্যানসেল করলে None ফেরত দেয়।"""
    import win32com.client  # pywin32

    dlg = win32com.client.Dispatch("WIA.CommonDialog")
    png_format = "{B96B3CAF-0728-11D3-9D7B-0000F81EF32E}"
    # DeviceType=1(Scanner), Intent=1(Color), Bias=131072(MaximizeQuality)
    f = dlg.ShowAcquireImage(1, 1, 131072, png_format, True, True, False)
    if f is None:
        return None
    path = os.path.join(tempfile.gettempdir(), "scanstudio_tmp.png")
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


# ---------------------------------------------------------------- সাইজ / সেভ
def jpeg_bytes(img, quality=92, dpi=None):
    b = io.BytesIO()
    kw = {"quality": int(quality), "optimize": True}
    if dpi:
        kw["dpi"] = (dpi, dpi)
    img.convert("RGB").save(b, "JPEG", **kw)
    return b.getvalue()


def compress_to_size(img, target_bytes, dpi=None):
    """JPEG সাইজ target_bytes এর মধ্যে আনে।
    আগে কোয়ালিটি কমায় (সর্বনিম্ন ৩৫), তাতেও না হলে ধাপে ধাপে রেজোলিউশন কমায়।"""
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


# ---------------------------------------------------------------- ডকুমেন্ট
def _order_pts(pts):
    rect = np.zeros((4, 2), np.float32)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).ravel()
    rect[0] = pts[np.argmin(s)]   # উপর-বাম
    rect[2] = pts[np.argmax(s)]   # নিচ-ডান
    rect[1] = pts[np.argmin(d)]   # উপর-ডান
    rect[3] = pts[np.argmax(d)]   # নিচ-বাম
    return rect


def auto_document(pil):
    """ছবির মধ্যে কাগজের চার কোণা খুঁজে বের করে সোজা (perspective-corrected) করে।
    না পেলে None ফেরত দেয়।"""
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
    """লেখা/টেক্সট লাইন দেখে বাঁকা স্ক্যান সোজা করে। (পাল্টানো কোণ, ছবি) ফেরত দেয়।"""
    img = pil_to_bgr(pil)
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.bitwise_not(gray)
    thr = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)[1]
    coords = np.column_stack(np.where(thr > 0))
    if len(coords) < 100:
        return 0.0, pil
    a = cv2.minAreaRect(coords.astype(np.float32))[-1]
    # OpenCV ভার্সনভেদে কোণের রেঞ্জ আলাদা; (0,90] ধরে নর্মালাইজ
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
    """ছায়া/অসমান আলো দূর করে কাগজ সাদা করে। bw=True হলে খাঁটি সাদা-কালো।"""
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
    """রঙিন ছবির কনট্রাস্ট (CLAHE) ও শার্পনেস স্বয়ংক্রিয়ভাবে ঠিক করে।"""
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
    """ম্যাজিক ইরেজার: mask (L ছবি, সাদা = মুছবে) এর জায়গা আশপাশ দেখে ভরাট করে।"""
    img = pil_to_bgr(pil)
    m = np.array(mask_l.convert("L"))
    m = (m > 0).astype(np.uint8) * 255
    m = cv2.dilate(m, np.ones((5, 5), np.uint8), iterations=1)
    return bgr_to_pil(cv2.inpaint(img, m, 5, cv2.INPAINT_TELEA))


# ---------------------------------------------------------------- AI ব্যাকগ্রাউন্ড রিমুভ
def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def remove_background(pil, white_bg=True):
    """নিউরাল নেটওয়ার্ক (rembg/U2-Net) দিয়ে ব্যাকগ্রাউন্ড সরায়।
    মডেল ফাইল (u2net.onnx বা u2netp.onnx) অ্যাপের 'models' ফোল্ডারে থাকতে হবে,
    তাহলে ইন্টারনেট ছাড়াই চলবে।"""
    models = os.path.join(app_dir(), "models")
    os.environ["U2NET_HOME"] = models
    try:
        from rembg import new_session, remove
    except ImportError:
        raise RuntimeError("rembg ইনস্টল করা নেই। README দেখুন: pip install rembg onnxruntime")
    name = None
    for n in ("u2net", "u2netp", "isnet-general-use"):
        if os.path.exists(os.path.join(models, n + ".onnx")):
            name = n
            break
    if name is None:
        raise RuntimeError(
            "AI মডেল ফাইল পাওয়া যায়নি।\n'models' ফোল্ডারে u2net.onnx রাখুন (README দেখুন)।")
    out = remove(pil.convert("RGB"), session=new_session(name))
    if white_bg:
        bg = Image.new("RGB", out.size, (255, 255, 255))
        bg.paste(out, mask=out.split()[3])
        return bg
    return out
