"""Built-in self-test: bundled OCR + Qt + OpenCV + PDFium load, and a synthetic consent form is
redacted correctly (participant data hidden, investigator signature/name kept).

Usage: BatchRedactor.exe --self-test [--out result.txt]   (exit code 0 = pass)
"""
from __future__ import annotations

import io
import tempfile
import time
import traceback
from pathlib import Path


def run_self_test(out_file: str | None = None) -> int:
    lines: list[str] = []
    ok = True

    def check(name, cond, detail=""):
        nonlocal ok
        ok &= bool(cond)
        lines.append(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}".rstrip())

    try:
        t0 = time.time()
        import cv2
        import img2pdf
        from PIL import Image

        from barcode_redactor.core.models import DocumentEntry
        from barcode_redactor.core.processing import Options

        from . import __version__
        from .core.engine import ProfileEngine
        from .core.ocr import available_languages, find_tesseract
        from .core.profile import starter_profiles
        from .core.rules import RuleEngine
        from .core.synth_forms import make_form, score_form

        lines.append(f"Batch Redactor {__version__}; OpenCV {cv2.__version__}")
        tess = find_tesseract()
        check("Tesseract OCR found", tess is not None, str(tess))
        langs = available_languages()
        check("OCR English data present", "eng" in langs, f"languages={langs}")
        try:
            from PySide6 import __version__ as qtv
            from PySide6.QtWidgets import QApplication  # noqa: F401
            check("PySide6 (Qt) loads", True, qtv)
        except Exception as e:  # pragma: no cover
            check("PySide6 (Qt) loads", False, str(e))

        prof = starter_profiles()[0]
        for layout in ("inline", "lines", "table"):
            pg = make_form(300, seed=7, layout=layout)
            res = RuleEngine(prof).analyze(pg.image, 300)
            sc = score_form(pg, [h.polygon for h in res.hits])
            miss = {k: v for k, v in sc["sensitive"].items() if v < 0.95 and k != "logo"}
            leak = {k: v for k, v in sc["protected"].items() if v > 0.02}
            check(f"consent form ({layout}): participant data redacted", not miss,
                  f"missed={miss} flags={res.flags[:3]} words_ok={res.ocr_used}")
            check(f"consent form ({layout}): investigator name/signature kept", not leak, f"touched={leak}")

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            buf = io.BytesIO()
            Image.fromarray(make_form(300, seed=8).image).convert("1").save(buf, "TIFF", compression="group4",
                                                                            dpi=(300, 300))
            src = td / "selftest.pdf"
            src.write_bytes(img2pdf.convert(buf.getvalue()))
            e = DocumentEntry(src)
            outp = ProfileEngine(prof, Options()).save_entry(e, td / "out")
            check("redacted PDF written", outp.exists() and e.barcode_count >= 5, f"{e.barcode_count} regions")
        lines.append(f"elapsed {time.time() - t0:.1f}s")
    except Exception:
        ok = False
        lines.append("[FAIL] exception:\n" + traceback.format_exc())
    lines.append("SELF-TEST " + ("PASSED" if ok else "FAILED"))
    text = "\n".join(lines)
    if out_file:
        Path(out_file).write_text(text, encoding="utf-8")
    try:
        print(text)
    except Exception:
        pass
    return 0 if ok else 1
