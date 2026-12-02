"""Fast, permanent redaction of user-selected areas.

PDF strategy (only pages that have a box are touched; all other pages are copied as they are):

* **Fast path** - scanned pages (images, optionally with an invisible OCR text layer): the pixels
  inside the box are overwritten *inside the scan image itself*; the invisible OCR text is removed
  from that page; a filled rectangle is drawn on top for areas not covered by the image.
  No rendering, no OCR, the rest of the page keeps its original quality.
* **Safe path** - a page with visible text, vector drawings or anything unusual under the box is
  rendered to an image, the box is filled and the page is replaced by that image (so nothing under
  the box can survive). Only that page is converted.

Box coordinates are normalised (0..1) to the page *as displayed* (rotation and crop box applied).
"""
from __future__ import annotations

import io
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import numpy as np
import pikepdf
from PIL import Image, ImageDraw, ImageOps

PDF_EXT = {".pdf"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp"}
SUPPORTED = PDF_EXT | IMAGE_EXT

Image.MAX_IMAGE_PIXELS = 400_000_000


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    w: float
    h: float


@dataclass
class SaveStats:
    pages: int = 0
    pages_redacted: int = 0
    fast_pages: int = 0
    flattened_pages: int = 0
    seconds: float = 0.0
    notes: list[str] = field(default_factory=list)


class Cancelled(Exception):
    pass


# ============================================================================ geometry
def _inherited(page_obj, key):
    o = page_obj
    for _ in range(64):
        if o is None:
            return None
        if key in o:
            return o[key]
        o = o.get("/Parent")
    return None


def page_geometry(page_obj) -> tuple[float, float, float, float, int]:
    """Visible box (crop ∩ media) in user space + rotation."""
    mb = [float(v) for v in (_inherited(page_obj, "/MediaBox") or [0, 0, 612, 792])]
    cb_raw = _inherited(page_obj, "/CropBox")
    cb = [float(v) for v in cb_raw] if cb_raw is not None else mb
    mx0, mx1 = sorted((mb[0], mb[2]))
    my0, my1 = sorted((mb[1], mb[3]))
    cx0, cx1 = sorted((cb[0], cb[2]))
    cy0, cy1 = sorted((cb[1], cb[3]))
    x0, y0, x1, y1 = max(mx0, cx0), max(my0, cy0), min(mx1, cx1), min(my1, cy1)
    if x1 <= x0 or y1 <= y0:
        x0, y0, x1, y1 = mx0, my0, mx1, my1
    rot = int(_inherited(page_obj, "/Rotate") or 0) % 360
    return x0, y0, x1, y1, rot


def norm_to_user(nx: float, ny: float, g) -> tuple[float, float]:
    x0, y0, x1, y1, rot = g
    w, h = x1 - x0, y1 - y0
    if rot == 90:
        return x0 + ny * w, y0 + nx * h
    if rot == 180:
        return x1 - nx * w, y0 + ny * h
    if rot == 270:
        return x1 - ny * w, y1 - nx * h
    return x0 + nx * w, y1 - ny * h


def box_to_user_rect(b: Box, g) -> tuple[float, float, float, float]:
    xs, ys = zip(*(norm_to_user(px, py, g) for px, py in ((b.x, b.y), (b.x + b.w, b.y + b.h))))
    return min(xs), min(ys), max(xs), max(ys)


def _mat(a, b, c, d, e, f) -> np.ndarray:
    return np.array([[a, b, 0.0], [c, d, 0.0], [e, f, 1.0]])


def _apply(m: np.ndarray, x: float, y: float) -> tuple[float, float]:
    v = np.array([x, y, 1.0]) @ m
    return float(v[0]), float(v[1])


def _rects_intersect(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ============================================================================ page analysis
PAINT = {"S", "s", "f", "F", "f*", "B", "B*", "b", "b*"}
TEXT_SHOW = {"Tj", "TJ", "'", '"'}


@dataclass
class PageScan:
    images: list[tuple[str, np.ndarray]] = field(default_factory=list)  # (resource name, CTM)
    visible_text: bool = False
    invisible_text: bool = False
    unsafe_under_box: str = ""  # reason the fast path cannot be used


def scan_page(page: pikepdf.Page, rects_user: list[tuple]) -> tuple[PageScan, list]:
    ps = PageScan()
    try:
        instrs = pikepdf.parse_content_stream(page)
    except Exception as e:
        ps.unsafe_under_box = f"unreadable content ({type(e).__name__})"
        return ps, []
    res = page.obj.get("/Resources") or pikepdf.Dictionary()
    xobjs = res.get("/XObject") or pikepdf.Dictionary()
    ctm = np.eye(3)
    stack: list[tuple[np.ndarray, int]] = []
    tr = 0
    path_pts: list[tuple[float, float]] = []

    def hits(pts) -> bool:
        if not pts:
            return False
        xs, ys = zip(*pts)
        bb = (min(xs) - 1, min(ys) - 1, max(xs) + 1, max(ys) + 1)
        return any(_rects_intersect(bb, r) for r in rects_user)

    for ins in instrs:
        if isinstance(ins, pikepdf.ContentStreamInlineImage):
            m = ctm
            corners = [_apply(m, u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
            if hits(corners):
                ps.unsafe_under_box = "inline image under the box"
            continue
        op = str(ins.operator)
        ops = ins.operands
        if op == "q":
            stack.append((ctm.copy(), tr))
        elif op == "Q":
            if stack:
                ctm, tr = stack.pop()
        elif op == "cm" and len(ops) == 6:
            ctm = _mat(*[float(v) for v in ops]) @ ctm
        elif op == "Tr" and ops:
            tr = int(ops[0])
        elif op in TEXT_SHOW:
            if tr in (3, 7):
                ps.invisible_text = True
            else:
                ps.visible_text = True
        elif op in ("m", "l") and len(ops) == 2:
            path_pts.append(_apply(ctm, float(ops[0]), float(ops[1])))
        elif op == "c" and len(ops) == 6:
            for k in range(0, 6, 2):
                path_pts.append(_apply(ctm, float(ops[k]), float(ops[k + 1])))
        elif op in ("v", "y") and len(ops) == 4:
            for k in range(0, 4, 2):
                path_pts.append(_apply(ctm, float(ops[k]), float(ops[k + 1])))
        elif op == "re" and len(ops) == 4:
            x, y, w, h = [float(v) for v in ops]
            path_pts += [_apply(ctm, x, y), _apply(ctm, x + w, y), _apply(ctm, x + w, y + h), _apply(ctm, x, y + h)]
        elif op in PAINT:
            if hits(path_pts):
                ps.unsafe_under_box = ps.unsafe_under_box or "drawing under the box"
            path_pts = []
        elif op == "n":
            path_pts = []
        elif op == "sh":
            ps.unsafe_under_box = ps.unsafe_under_box or "shading on the page"
        elif op == "Do" and ops:
            name = str(ops[0])
            xo = xobjs.get(name)
            if xo is None:
                continue
            st = str(xo.get("/Subtype", ""))
            corners = [_apply(ctm, u, v) for u, v in ((0, 0), (1, 0), (1, 1), (0, 1))]
            if st == "/Image":
                if hits(corners):
                    ps.images.append((name, ctm.copy()))
            elif st == "/Form":
                bb = [float(v) for v in xo.get("/BBox", [0, 0, 1, 1])]
                fm = xo.get("/Matrix")
                m = (_mat(*[float(v) for v in fm]) if fm is not None else np.eye(3)) @ ctm
                pts = [_apply(m, bb[0], bb[1]), _apply(m, bb[2], bb[1]), _apply(m, bb[2], bb[3]), _apply(m, bb[0], bb[3])]
                if hits(pts):
                    ps.unsafe_under_box = ps.unsafe_under_box or "embedded form content under the box"
    return ps, instrs


def _text_under_boxes(pdfium_page, rects_user) -> bool:
    try:
        tp = pdfium_page.get_textpage()
        n = tp.count_chars()
        for i in range(n):
            l, b, r, t = tp.get_charbox(i)
            if r - l <= 0 and t - b <= 0:
                continue
            if any(_rects_intersect((l, b, r, t), rr) for rr in rects_user):
                tp.close()
                return True
        tp.close()
    except Exception:
        return True  # unknown -> be safe
    return False


# ============================================================================ image patching
def _g4_strip(pil1: Image.Image) -> tuple[bytes, bool]:
    """CCITT G4 data of a 1-bit image (single TIFF strip) and whether 1-bits mean black."""
    buf = io.BytesIO()
    pil1.save(buf, "TIFF", compression="group4", strip_size=1 << 30)
    buf.seek(0)
    t = Image.open(buf)
    off = t.tag_v2[273]
    cnt = t.tag_v2[279]
    off = off[0] if isinstance(off, tuple) else off
    cnt = cnt[0] if isinstance(cnt, tuple) else cnt
    # PhotometricInterpretation 0 = WhiteIsZero (1-bits are black); 1 = BlackIsZero (1-bits are white).
    # The PDF flag describes the decoded bits, which follow the opposite convention to libtiff's G4 coding.
    black_is_1 = int(t.tag_v2.get(262, 1)) == 1
    data = buf.getvalue()[off:off + cnt]
    return data, black_is_1


def _make_image_xobject(pdf: pikepdf.Pdf, pil: Image.Image, prefer_jpeg: bool, quality: int, jpeg_like=None):
    """Encode a PIL image once, directly as a PDF image object (G4 / JPEG / Flate)."""
    W, H = pil.size
    if pil.mode == "1":
        data, black_is_1 = _g4_strip(pil)
        return pikepdf.Stream(pdf, data, Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image, Width=W, Height=H,
                              ColorSpace=pikepdf.Name.DeviceGray, BitsPerComponent=1,
                              Filter=pikepdf.Name.CCITTFaxDecode,
                              DecodeParms=pikepdf.Dictionary(K=-1, Columns=W, Rows=H, BlackIs1=black_is_1))
    cs = pikepdf.Name.DeviceGray if pil.mode == "L" else pikepdf.Name.DeviceRGB
    if prefer_jpeg:
        kw = {"quality": quality}
        if jpeg_like is not None:  # same quantisation tables & sampling as the scan: same quality and size
            try:
                from PIL import JpegImagePlugin

                kw = {"qtables": jpeg_like.quantization, "subsampling": JpegImagePlugin.get_sampling(jpeg_like)}
                if kw["subsampling"] == -1:
                    kw.pop("subsampling")
            except Exception:
                kw = {"quality": quality}
        buf = io.BytesIO()
        pil.save(buf, "JPEG", **kw)
        return pikepdf.Stream(pdf, buf.getvalue(), Type=pikepdf.Name.XObject, Subtype=pikepdf.Name.Image,
                              Width=W, Height=H, ColorSpace=cs, BitsPerComponent=8, Filter=pikepdf.Name.DCTDecode)
    import zlib

    return pikepdf.Stream(pdf, zlib.compress(pil.tobytes(), 6), Type=pikepdf.Name.XObject,
                          Subtype=pikepdf.Name.Image, Width=W, Height=H, ColorSpace=cs, BitsPerComponent=8,
                          Filter=pikepdf.Name.FlateDecode)


def _patch_image(pdf: pikepdf.Pdf, xobj, ctm: np.ndarray, rects_user, color: str, quality: int):
    """Return a new image XObject with the box pixels overwritten, or None if unsupported."""
    if bool(xobj.get("/ImageMask", False)) or any(k in xobj for k in ("/SMask", "/Mask", "/Decode")):
        return None  # stencil masks, transparency or inverted decoding: use the safe path
    try:
        pil = pikepdf.PdfImage(xobj).as_pil_image()
    except Exception:
        return None
    if pil.mode not in ("1", "L", "RGB"):
        return None
    W, H = pil.size
    try:
        inv = np.linalg.inv(ctm)
    except np.linalg.LinAlgError:
        return None
    d = ImageDraw.Draw(pil)
    fill = (0 if color == "black" else 255) if pil.mode in ("1", "L") else ((0, 0, 0) if color == "black" else (255, 255, 255))
    touched = False
    for (x0, y0, x1, y1) in rects_user:
        poly = []
        for (x, y) in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            u, v = _apply(inv, x, y)
            poly.append((u * W, (1.0 - v) * H))
        xs, ys = zip(*poly)
        if max(xs) < 0 or min(xs) > W or max(ys) < 0 or min(ys) > H:
            continue
        d.polygon(poly, fill=fill, outline=fill, width=2)  # outline: no half-covered edge pixels
        touched = True
    if not touched:
        return "unchanged"
    filt = xobj.get("/Filter")
    filters = [str(f) for f in filt] if isinstance(filt, pikepdf.Array) else ([str(filt)] if filt is not None else [])
    prefer_jpeg = "/DCTDecode" in filters
    like = None
    if filters == ["/DCTDecode"]:
        try:
            like = Image.open(io.BytesIO(xobj.read_raw_bytes()))
        except Exception:
            like = None
    return _make_image_xobject(pdf, pil, prefer_jpeg, quality, like), None


def _fill_stream(pdf, rects_user, color: str):
    c = "0 0 0" if color == "black" else "1 1 1"
    parts = ["q", f"{c} rg"]
    for (x0, y0, x1, y1) in rects_user:
        parts.append(f"{x0:.3f} {y0:.3f} {x1 - x0:.3f} {y1 - y0:.3f} re f")
    parts.append("Q")
    return pdf.make_stream(("\n".join(parts) + "\n").encode())


# ============================================================================ flatten fallback
def _native_dpi(pdfium_page) -> float:
    import pypdfium2.raw as pdfium_c

    best_area, dpi = 0.0, 300.0
    try:
        for obj in pdfium_page.get_objects(filter=(pdfium_c.FPDF_PAGEOBJ_IMAGE,), max_depth=2):
            px = obj.get_px_size() if hasattr(obj, "get_px_size") else obj.get_size()
            b = obj.get_bounds() if hasattr(obj, "get_bounds") else obj.get_pos()
            wpt, hpt = abs(b[2] - b[0]), abs(b[3] - b[1])
            if wpt * hpt > best_area and wpt > 0:
                best_area = wpt * hpt
                dpi = max(px) / (max(wpt, hpt) / 72.0)
    except Exception:
        pass
    return float(min(600.0, max(150.0, round(dpi / 25.0) * 25.0)))


def _flatten_page(pdfium_page, boxes: list[Box], color: str, quality: int) -> tuple[bytes, tuple[float, float]]:
    """Render the displayed page, fill the boxes, return a 1-page image PDF (bytes) and page size."""
    import img2pdf

    dpi = _native_dpi(pdfium_page)
    w_pt, h_pt = pdfium_page.get_size()
    pil = pdfium_page.render(scale=dpi / 72.0).to_pil().convert("RGB")
    arr = np.asarray(pil)
    if np.abs(arr[..., 0].astype(int) - arr[..., 2]).max() <= 12:
        pil = pil.convert("L")
    W, H = pil.size
    d = ImageDraw.Draw(pil)
    fill = (0 if color == "black" else 255) if pil.mode == "L" else ((0, 0, 0) if color == "black" else (255,) * 3)
    for b in boxes:
        d.rectangle([b.x * W - 1, b.y * H - 1, (b.x + b.w) * W + 1, (b.y + b.h) * H + 1], fill=fill)
    g = np.asarray(pil if pil.mode == "L" else pil.convert("L"))
    sub = g[::3, ::3]
    bilevel = np.count_nonzero((sub > 40) & (sub < 215)) < 0.004 * sub.size
    buf = io.BytesIO()
    if bilevel:
        pil.convert("L").point(lambda v: 255 if v >= 128 else 0).convert("1").save(buf, "TIFF", compression="group4")
    else:
        pil.save(buf, "JPEG", quality=quality)
    layout = img2pdf.get_layout_fun(pagesize=(w_pt, h_pt), fit=img2pdf.FitMode.into)
    return img2pdf.convert(buf.getvalue(), layout_fun=layout), (w_pt, h_pt)


# ============================================================================ public API
def redact_pdf(src: Path, dst: Path, boxes_for_page: Callable[[int, int], list[Box]], color: str = "black",
               strip_metadata: bool = True, jpeg_quality: int = 92,
               is_cancelled: Callable[[], bool] = lambda: False,
               on_page: Callable[[int, int], None] | None = None) -> SaveStats:
    """boxes_for_page(page_index, page_count) -> boxes for that page."""
    import pypdfium2 as pdfium

    from barcode_redactor.core.documents import PDFIUM_LOCK

    t0 = time.time()
    st = SaveStats()
    keep_alive = []  # temporary PDFs whose objects were copied (must outlive save())
    with pikepdf.open(src) as pdf:
        n = len(pdf.pages)
        st.pages = n
        with PDFIUM_LOCK:
            pdoc = pdfium.PdfDocument(str(src))
        try:
            replacements: dict[int, bytes] = {}
            for i in range(n):
                if is_cancelled():
                    raise Cancelled()
                boxes = [b for b in boxes_for_page(i, n) if b.w > 0 and b.h > 0]
                if not boxes:
                    if on_page:
                        on_page(i, n)
                    continue
                st.pages_redacted += 1
                page = pdf.pages[i]
                g = page_geometry(page.obj)
                rects = [box_to_user_rect(b, g) for b in boxes]
                scan, instrs = scan_page(page, rects)
                reason = scan.unsafe_under_box
                if not reason and scan.visible_text:
                    with PDFIUM_LOCK:
                        pp = pdoc[i]
                        try:
                            if _text_under_boxes(pp, rects):
                                reason = "text under the box"
                        finally:
                            pp.close()
                if not reason:
                    reason = _fast_redact(pdf, page, scan, instrs, rects, color, jpeg_quality, keep_alive)
                if reason:
                    with PDFIUM_LOCK:
                        pp = pdoc[i]
                        try:
                            replacements[i], _ = _flatten_page(pp, boxes, color, jpeg_quality)
                        finally:
                            pp.close()
                    st.flattened_pages += 1
                    st.notes.append(f"page {i + 1}: converted to image ({reason})")
                else:
                    st.fast_pages += 1
                if on_page:
                    on_page(i, n)
        finally:
            with PDFIUM_LOCK:
                pdoc.close()
        for i, data in replacements.items():
            tmp = pikepdf.open(io.BytesIO(data))
            keep_alive.append(tmp)
            pdf.pages.insert(i, tmp.pages[0])
            del pdf.pages[i + 1]
        if strip_metadata:
            if "/Metadata" in pdf.Root:
                del pdf.Root.Metadata
            for k in list(pdf.docinfo.keys()):
                del pdf.docinfo[k]
        if is_cancelled():
            raise Cancelled()
        dst = Path(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        part = dst.with_name(dst.name + ".part")
        try:
            # only objects still referenced are written: replaced originals are dropped
            pdf.save(part, compress_streams=True, object_stream_mode=pikepdf.ObjectStreamMode.generate)
            os.replace(part, dst)
        finally:
            if part.exists():
                part.unlink()
    for t in keep_alive:
        t.close()
    st.seconds = time.time() - t0
    return st


def _fast_redact(pdf, page, scan: PageScan, instrs, rects, color, quality, keep_alive) -> str:
    """Patch scan images in place. Returns '' on success or a reason to fall back."""
    res = page.obj.get("/Resources")
    new_res = pikepdf.Dictionary({k: v for k, v in res.items()}) if res is not None else pikepdf.Dictionary()
    xo = new_res.get("/XObject")
    new_xo = pikepdf.Dictionary({k: v for k, v in xo.items()}) if xo is not None else pikepdf.Dictionary()
    patched: dict[str, object] = {}
    for name, ctm in scan.images:
        if name in patched:
            continue
        out = _patch_image(pdf, new_xo[name], ctm, rects, color, quality)
        if out is None:
            return "unsupported image type"
        if out == "unchanged":
            continue
        obj, _ = out
        patched[name] = obj
    for name, obj in patched.items():
        new_xo[name] = obj
    new_res.XObject = new_xo
    page.obj.Resources = new_res
    if scan.invisible_text:
        # drop the (invisible) OCR text layer on this page - it may contain the redacted words
        out, skip = [], False
        for ins in instrs:
            if isinstance(ins, pikepdf.ContentStreamInlineImage):
                out.append(ins)
                continue
            op = str(ins.operator)
            if op == "BT":
                skip = True
                continue
            if op == "ET":
                skip = False
                continue
            if not skip:
                out.append(ins)
        page.obj.Contents = pdf.make_stream(pikepdf.unparse_content_stream(out))
    # cover the box visibly everywhere (also where no image is drawn)
    page.contents_add(_fill_stream(pdf, rects, color), prepend=False)
    # remove annotations (comments, links, form fields) over the box
    annots = page.obj.get("/Annots")
    if annots is not None:
        keep = pikepdf.Array()
        for a in annots:
            r = a.get("/Rect")
            if r is not None:
                ar = [float(v) for v in r]
                rr = (min(ar[0], ar[2]), min(ar[1], ar[3]), max(ar[0], ar[2]), max(ar[1], ar[3]))
                if any(_rects_intersect(rr, q) for q in rects):
                    continue
            keep.append(a)
        page.obj.Annots = keep
    return ""


def redact_image(src: Path, dst: Path, boxes_for_page: Callable[[int, int], list[Box]], color: str = "black",
                 is_cancelled: Callable[[], bool] = lambda: False,
                 on_page: Callable[[int, int], None] | None = None) -> SaveStats:
    t0 = time.time()
    st = SaveStats()
    ext = src.suffix.lower()
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    part = dst.with_name(dst.name + ".part")
    with Image.open(src) as im:
        n = getattr(im, "n_frames", 1) or 1
        st.pages = n
        frames = []
        for i in range(n):
            if is_cancelled():
                raise Cancelled()
            im.seek(i)
            fr = ImageOps.exif_transpose(im) if i == 0 else im.copy()
            if fr is im:
                fr = im.copy()
            boxes = boxes_for_page(i, n)
            if boxes:
                st.pages_redacted += 1
                st.fast_pages += 1
                if fr.mode not in ("1", "L", "RGB"):
                    fr = fr.convert("RGB")
                W, H = fr.size
                d = ImageDraw.Draw(fr)
                fill = (0 if color == "black" else 255) if fr.mode in ("1", "L") else \
                    ((0, 0, 0) if color == "black" else (255, 255, 255))
                for b in boxes:
                    d.rectangle([b.x * W - 1, b.y * H - 1, (b.x + b.w) * W + 1, (b.y + b.h) * H + 1], fill=fill)
            frames.append((fr, im.info.get("dpi"), im.info.get("compression")))
            if on_page:
                on_page(i, n)
        try:
            first, dpi, comp = frames[0]
            kw = {"dpi": dpi} if dpi else {}
            if ext in (".jpg", ".jpeg"):
                jkw = {"quality": 95}
                try:  # keep the original JPEG's quantisation: same quality and file size
                    from PIL import JpegImagePlugin

                    jkw = {"qtables": im.quantization}
                    sub = JpegImagePlugin.get_sampling(im)
                    if sub != -1:
                        jkw["subsampling"] = sub
                except Exception:
                    pass
                first.convert("RGB" if first.mode == "RGB" else "L").save(part, "JPEG", **jkw, **kw)
            elif ext in (".tif", ".tiff"):
                def tiff_comp(f, c):
                    if f.mode == "1":
                        return "group4"
                    return c if c in ("tiff_lzw", "tiff_adobe_deflate", "jpeg") else "tiff_adobe_deflate"
                first.save(part, "TIFF", compression=tiff_comp(first, comp), save_all=n > 1,
                           append_images=[f for f, _, _ in frames[1:]], **kw)
            elif ext == ".png":
                first.save(part, "PNG", **kw)
            else:
                first.save(part, "BMP")
            os.replace(part, dst)
        finally:
            if part.exists():
                part.unlink()
    st.seconds = time.time() - t0
    return st


def output_path(src: Path, out_dir: Path, base_dir: Path | None = None) -> Path:
    sub = Path()
    if base_dir is not None:
        try:
            sub = src.parent.relative_to(base_dir)
        except ValueError:
            sub = Path()
    cand = Path(out_dir) / sub / f"{src.stem}_redacted{src.suffix}"
    n = 2
    while cand.exists() or cand.resolve() == src.resolve():
        cand = Path(out_dir) / sub / f"{src.stem}_redacted_{n}{src.suffix}"
        n += 1
    return cand


def redact_file(src: Path, dst: Path, boxes_for_page, color="black", strip_metadata=True,
                is_cancelled=lambda: False, on_page=None) -> SaveStats:
    if src.suffix.lower() in PDF_EXT:
        return redact_pdf(src, dst, boxes_for_page, color, strip_metadata, is_cancelled=is_cancelled, on_page=on_page)
    return redact_image(src, dst, boxes_for_page, color, is_cancelled=is_cancelled, on_page=on_page)
