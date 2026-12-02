"""Offline OCR with Tesseract (bundled inside the Windows executable).

Returns word boxes in the pixel coordinates of the image passed in. Nothing leaves the
computer: Tesseract runs as a local process, fed through a pipe (no temporary files).
"""
from __future__ import annotations

import csv
import io
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np


class OcrError(RuntimeError):
    pass


@dataclass
class Word:
    text: str
    conf: float
    x0: float
    y0: float
    x1: float
    y1: float
    line: tuple  # (block, paragraph, line) from Tesseract

    @property
    def cx(self) -> float:
        return (self.x0 + self.x1) / 2

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def h(self) -> float:
        return self.y1 - self.y0


def _candidates() -> list[Path]:
    exe = "tesseract.exe" if os.name == "nt" else "tesseract"
    out = []
    env = os.environ.get("BATCHREDACTOR_TESSERACT")
    if env:
        out.append(Path(env))
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent.parent))
    out += [base / "tesseract" / exe, Path(sys.executable).resolve().parent / "tesseract" / exe]
    if os.name == "nt":
        for pf in (os.environ.get("ProgramFiles", r"C:\Program Files"),
                   os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"),
                   os.environ.get("LOCALAPPDATA", "")):
            if pf:
                out.append(Path(pf) / "Tesseract-OCR" / exe)
    w = shutil.which("tesseract")
    if w:
        out.append(Path(w))
    return out


_TESS: Path | None = None


def find_tesseract() -> Path | None:
    global _TESS
    if _TESS is None:
        for c in _candidates():
            if c.is_file():
                _TESS = c
                break
    return _TESS


def _tessdata_dir(exe: Path) -> Path | None:
    d = exe.parent / "tessdata"
    return d if d.is_dir() else None


def available_languages() -> list[str]:
    exe = find_tesseract()
    if exe is None:
        return []
    cmd = [str(exe), "--list-langs"]
    td = _tessdata_dir(exe)
    if td:
        cmd[1:1] = ["--tessdata-dir", str(td)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=30, **_no_window())
    except Exception:
        return []
    langs = [ln.strip() for ln in (r.stdout + r.stderr).splitlines()[1:] if ln.strip() and " " not in ln.strip()]
    return [lng for lng in langs if lng != "osd"]


def _no_window() -> dict:
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW: no console flashes
    return {}


def flatten_background(gray: np.ndarray, dpi: float) -> np.ndarray:
    """Remove shadows / uneven lighting: divide by a smooth estimate of the paper colour."""
    f = 50.0 / dpi if dpi else 0.17
    small = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    k = max(3, int(round(small.shape[1] / 40)) | 1)
    bg = cv2.dilate(small, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k)))  # erase ink
    bg = cv2.GaussianBlur(bg, (0, 0), k)
    bg = cv2.resize(bg, (gray.shape[1], gray.shape[0]), interpolation=cv2.INTER_LINEAR).astype(np.float32)
    out = gray.astype(np.float32) / np.maximum(bg, 1.0) * 255.0
    return np.clip(out, 0, 255).astype(np.uint8)


def estimate_skew(gray: np.ndarray, dpi: float, max_deg: float = 5.0) -> float:
    """Page skew in degrees (projection-profile method on a 100 dpi copy)."""
    f = 100.0 / dpi if dpi else 0.33
    small = cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
    ink = (small < min(200, cv2.threshold(small, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[0] + 20)).astype(np.float32)
    if ink.mean() < 0.002:
        return 0.0
    h, w = ink.shape
    best, best_a = -1.0, 0.0
    for a in np.arange(-max_deg, max_deg + 0.01, 0.25):
        M = cv2.getRotationMatrix2D((w / 2, h / 2), a, 1.0)
        r = cv2.warpAffine(ink, M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        score = float(np.var(r.sum(1)))
        if score > best:
            best, best_a = score, float(a)
    return best_a


def ocr_words(image: np.ndarray, dpi: float, lang: str = "eng", target_dpi: float = 300.0,
              timeout: float = 180.0, deskew: bool = True) -> list[Word]:
    """Run Tesseract on a page image; returns words (coordinates in ``image`` pixels)."""
    exe = find_tesseract()
    if exe is None:
        raise OcrError("Tesseract OCR engine not found")
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    f = target_dpi / dpi if dpi else 1.0
    if 0.9 < f < 1.1:
        f = 1.0
    work = gray if f == 1.0 else cv2.resize(gray, None, fx=f, fy=f,
                                            interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)
    Minv = None
    if deskew:
        ang = estimate_skew(work, target_dpi)
        if abs(ang) >= 0.4:
            hh, ww = work.shape
            M = cv2.getRotationMatrix2D((ww / 2, hh / 2), ang, 1.0)
            work = cv2.warpAffine(work, M, (ww, hh), flags=cv2.INTER_LINEAR, borderValue=255)
            Minv = cv2.invertAffineTransform(M)
    ok, png = cv2.imencode(".png", work)
    if not ok:
        raise OcrError("could not encode page for OCR")
    cmd = [str(exe), "stdin", "stdout", "-l", lang, "--psm", "3", "--dpi", str(int(round(target_dpi)))]
    td = _tessdata_dir(exe)
    if td:
        cmd += ["--tessdata-dir", str(td)]
    # TSV output switched on directly (no dependency on the 'configs/tsv' file next to the models)
    cmd += ["-c", "preserve_interword_spaces=0", "-c", "tessedit_create_tsv=1"]
    env = dict(os.environ)
    env.setdefault("OMP_THREAD_LIMIT", "1")  # pages run in parallel; one thread per OCR process
    try:
        r = subprocess.run(cmd, input=png.tobytes(), capture_output=True, timeout=timeout, env=env, **_no_window())
    except subprocess.TimeoutExpired as e:
        raise OcrError("OCR timed out") from e
    if r.returncode != 0:
        raise OcrError(f"Tesseract failed: {r.stderr.decode('utf-8', 'replace')[-300:]}")
    words: list[Word] = []
    rd = csv.reader(io.StringIO(r.stdout.decode("utf-8", "replace")), delimiter="\t", quoting=csv.QUOTE_NONE)
    next(rd, None)
    for row in rd:
        if len(row) < 12 or row[0] != "5":
            continue
        text = row[11].strip()
        if not text:
            continue
        try:
            left, top, w, h, conf = int(row[6]), int(row[7]), int(row[8]), int(row[9]), float(row[10])
        except ValueError:
            continue
        x0, y0, x1, y1 = left, top, left + w, top + h
        if Minv is not None:  # map the straightened box back onto the original (tilted) page
            pts = np.array([[x0, y0, 1], [x1, y0, 1], [x1, y1, 1], [x0, y1, 1]], np.float64) @ Minv.T
            x0, y0 = pts[:, 0].min(), pts[:, 1].min()
            x1, y1 = pts[:, 0].max(), pts[:, 1].max()
        words.append(Word(text, conf, x0 / f, y0 / f, x1 / f, y1 / f, (int(row[2]), int(row[3]), int(row[4]))))
    return words
