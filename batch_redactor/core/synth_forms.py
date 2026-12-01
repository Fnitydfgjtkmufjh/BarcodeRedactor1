"""Synthetic consent-form / case-record pages with ground truth, for tests and the self-test.

Each page records boxes that MUST be redacted ("sensitive") and boxes that must NOT be
redacted ("protected", e.g. the investigator's signature and name).
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from barcode_redactor.core.synth import SyntheticPage, degrade, render_code128  # noqa: F401  (re-export)


@dataclass
class FormPage:
    image: np.ndarray
    dpi: int
    sensitive: dict[str, tuple] = field(default_factory=dict)  # name -> (x0, y0, x1, y1)
    protected: dict[str, tuple] = field(default_factory=dict)

    @property
    def truth(self):  # SyntheticPage-compatible for degrade()
        return [np.array([[a, b], [c, b], [c, d], [a, d]], float) for (a, b, c, d) in
                list(self.sensitive.values()) + list(self.protected.values())]


def _font(px: int):
    try:
        return ImageFont.load_default(size=px)
    except TypeError:
        return ImageFont.load_default()


NAMES = ["Asha Patel", "Rohan Mehta", "Priya Sharma", "Vikram Rao", "Neha Joshi", "Kiran Desai", "Meera Iyer"]
PARA = ("I confirm that I have read and understood the information sheet for the above study and have had the "
        "opportunity to ask questions. I understand that my participation is voluntary and that I am free to "
        "withdraw at any time without giving any reason, without my medical care or legal rights being affected.")


def scribble(draw: ImageDraw.ImageDraw, x: float, y: float, w: float, h: float, rng: random.Random, width: int):
    """Signature-like pen stroke inside (x, y, w, h); returns its bounding box."""
    pts = []
    n = rng.randint(5, 9)
    for i in range(140):
        t = i / 139
        px = x + t * w
        py = y + h / 2 + (h / 2.2) * math.sin(t * n * math.pi + rng.random() * 0.3) * (0.6 + 0.4 * math.sin(t * 3.1))
        pts.append((px, py))
    draw.line(pts, fill=0, width=width, joint="curve")
    # a loop and an underline flourish
    cx, cy, r = x + w * rng.uniform(0.15, 0.35), y + h * 0.45, h * 0.35
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=width)
    draw.line([(x + w * 0.1, y + h * 0.95), (x + w * 0.9, y + h * 0.85)], fill=0, width=width)
    xs = [p[0] for p in pts] + [cx - r, x + w * 0.1]
    ys = [p[1] for p in pts] + [cy - r, cy + r, y + h * 0.95]
    return (min(xs) - width, min(ys) - width, max(xs) + width, max(ys) + width)


def handwriting(draw, x, y, w, h, rng, width):
    """Cursive-looking, unreadable 'handwritten' word(s)."""
    pts = []
    for i in range(int(w / 2)):
        t = i / max(1, int(w / 2) - 1)
        pts.append((x + t * w, y + h * 0.55 + h * 0.4 * math.sin(t * w / (h * 0.5)) * (0.5 + rng.random() * 0.5)))
    draw.line(pts, fill=0, width=width, joint="curve")
    return (x - width, y, x + w + width, y + h)


def make_form(dpi: int = 300, seed: int = 0, layout: str = "inline", handwritten: bool = True,
              logo: bool = True) -> FormPage:
    rng = random.Random(seed)
    mm = dpi / 25.4
    W, H = int(210 * mm), int(297 * mm)
    pil = Image.new("L", (W, H), 255)
    d = ImageDraw.Draw(pil)
    f_b = _font(int(3.2 * mm))
    f_t = _font(int(5 * mm))
    f_s = _font(int(2.6 * mm))
    pen = max(2, int(0.45 * mm))
    sens: dict[str, tuple] = {}
    prot: dict[str, tuple] = {}

    def text(xm, ym, s, font=f_b):
        x, y = xm * mm, ym * mm
        d.text((x, y), s, fill=0, font=font)
        bb = d.textbbox((x, y), s, font=font)
        return bb

    if logo:  # simple hospital logo: ring with a cross and wordmark
        cx, cy, r = 24 * mm, 18 * mm, 8 * mm
        d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=0, width=int(1.2 * mm))
        d.rectangle([cx - 1.5 * mm, cy - 5 * mm, cx + 1.5 * mm, cy + 5 * mm], fill=0)
        d.rectangle([cx - 5 * mm, cy - 1.5 * mm, cx + 5 * mm, cy + 1.5 * mm], fill=0)
        bb = text(35, 12.5, "SHREE HOSPITAL", _font(int(6 * mm)))
        sens["logo"] = (cx - r, cy - r, cx + r, cy + r)
        _ = bb
    text(70, 28, "INFORMED CONSENT FORM", f_t)
    text(14, 37, f"Study: XYZ-{rng.randint(100, 999)}  Protocol v2.1   Site: Ahmedabad", f_s)
    name = rng.choice(NAMES)
    phone = f"9{rng.randint(1000, 9999)}{rng.randint(10000, 99999)}"
    phone_fmt = phone[:5] + " " + phone[5:]
    uhid = str(rng.randint(10 ** 7, 10 ** 8 - 1))
    pi = "Dr. " + rng.choice(["Sharma", "Kapoor", "Bhatt", "Shah"])

    def value(xm, ym, s, key, wmm=None):
        if handwritten and key in ("name",):
            ww = (wmm or len(s) * 2.2) * mm
            sens[key] = handwriting(d, xm * mm, ym * mm - 0.5 * mm, ww, 4.5 * mm, rng, pen)
        else:
            sens[key] = text(xm, ym, s)

    if layout in ("inline", "lines"):
        text(14, 47, "Participant Name:")
        value(48, 47, name, "name", 32)
        text(110, 47, f"Age: {rng.randint(20, 70)}")
        text(14, 54, "Address:")
        value(32, 54, f"{rng.randint(1, 99)}, Shanti Nagar, Ahmedabad 3800{rng.randint(10, 99)}", "address")
        text(14, 61, "Mobile:")
        value(30, 61, phone_fmt, "phone")
        text(110, 61, "UHID:")
        value(124, 61, uhid, "uhid")
    else:  # bordered table
        y0 = 45
        rows = [("Patient Name", name, "name"), ("Address", f"{rng.randint(1, 99)}, Shanti Nagar, Ahmedabad", "address"),
                ("Mobile", phone_fmt, "phone"), ("UHID", uhid, "uhid")]
        for i, (lab, val, key) in enumerate(rows):
            yy = y0 + i * 8
            d.rectangle([12 * mm, yy * mm, 198 * mm, (yy + 8) * mm], outline=0, width=max(1, int(0.25 * mm)))
            d.line([(55 * mm, yy * mm), (55 * mm, (yy + 8) * mm)], fill=0, width=max(1, int(0.25 * mm)))
            text(14, yy + 2.3, lab)
            value(58, yy + 2.3, val, key, 34)
    y = 82
    for k in range(0, len(PARA), 95):
        text(14, y, PARA[k:k + 95], f_s)
        y += 4.5
    y += 6
    text(14, y, f"Name of Investigator: {pi}")
    prot["pi_name"] = d.textbbox((14 * mm + d.textlength("Name of Investigator: ", font=f_b), y * mm),
                                 pi, font=f_b)
    y += 12
    if layout == "lines":
        # signature lines with the label printed UNDER the line (common layout)
        for lab, key, store in (("Signature of Participant", "participant_sig", sens),
                                ("Signature of Principal Investigator", "pi_sig", prot)):
            d.line([(14 * mm, (y + 9) * mm), (90 * mm, (y + 9) * mm)], fill=0, width=max(1, int(0.25 * mm)))
            store[key] = scribble(d, 20 * mm, y * mm, 55 * mm, 8 * mm, rng, pen)
            text(14, y + 10, lab)
            text(120, y + 10, "Date")
            text(120, y + 3, "12/11/2026")
            y += 24
    else:
        text(14, y, "Signature of Participant:")
        sens["participant_sig"] = scribble(d, 62 * mm, (y - 3) * mm, 45 * mm, 9 * mm, rng, pen)
        text(130, y, "Date: 12/11/2026")
        y += 18
        text(14, y, "Signature of Investigator:")
        prot["pi_sig"] = scribble(d, 64 * mm, (y - 3) * mm, 45 * mm, 9 * mm, rng, pen)
        text(130, y, "Date: 12/11/2026")
        y += 16
    text(14, y, "Participant's Initials:")
    sens["initials"] = scribble(d, 58 * mm, (y - 1) * mm, 14 * mm, 6 * mm, rng, pen)
    text(150, 285, "Page 1 of 1", f_s)
    return FormPage(np.array(pil), dpi, sens, prot)


def degrade_form(page: FormPage, seed: int = 0, **kw) -> FormPage:
    keys_s, keys_p = list(page.sensitive), list(page.protected)
    sp = SyntheticPage(page.image, page.dpi, page.truth, ["x"] * len(page.truth))
    out = degrade(sp, seed=seed, **kw)
    boxes = [(t[:, 0].min(), t[:, 1].min(), t[:, 0].max(), t[:, 1].max()) for t in out.truth]
    sens = dict(zip(keys_s, boxes[:len(keys_s)]))
    prot = dict(zip(keys_p, boxes[len(keys_s):]))
    return FormPage(out.image, out.dpi, sens, prot)


def score_form(page: FormPage, polygons) -> dict:
    import cv2

    h, w = page.image.shape[:2]
    mask = np.zeros((h, w), np.uint8)
    for p in polygons:
        cv2.fillPoly(mask, [np.round(np.asarray(p)).astype(np.int32)], 1)

    gray = page.image if page.image.ndim == 2 else cv2.cvtColor(page.image, cv2.COLOR_BGR2GRAY)
    ink = gray < 128

    def frac(b):
        """Share of the item's INK pixels that are covered (box corners of tilted items don't count)."""
        x0, y0, x1, y1 = [int(round(v)) for v in b]
        x0, y0 = max(0, x0), max(0, y0)
        sub, ik = mask[y0:y1, x0:x1], ink[y0:y1, x0:x1]
        if not ik.any():
            return float(sub.mean()) if sub.size else 0.0
        return float(sub[ik].mean())

    return {"sensitive": {k: round(frac(b), 3) for k, b in page.sensitive.items()},
            "protected": {k: round(frac(b), 3) for k, b in page.protected.items()}}
