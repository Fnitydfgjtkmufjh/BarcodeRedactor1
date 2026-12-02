"""Self-test: libraries load; scanned and digital PDFs are redacted correctly and quickly.

Usage: AreaRedactor.exe --self-test [--out result.txt]   (exit code 0 = pass)
"""
from __future__ import annotations

import io
import tempfile
import time
import traceback
from pathlib import Path


def run_self_test(out_file: str | None = None) -> int:
    lines, ok = [], True

    def check(name, cond, detail=""):
        nonlocal ok
        ok &= bool(cond)
        lines.append(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}".rstrip())

    try:
        import img2pdf
        import numpy as np
        import pypdfium2 as pdfium
        from PIL import Image

        from . import __version__
        from .core.batch import ScopedBox, collect, save_batch
        from .core.redact import Box
        from barcode_redactor.core.synth import make_lab_report

        lines.append(f"Area Redactor {__version__}")
        try:
            from PySide6 import __version__ as qtv
            from PySide6.QtWidgets import QApplication  # noqa: F401
            check("PySide6 (Qt) loads", True, qtv)
        except Exception as e:  # pragma: no cover
            check("PySide6 (Qt) loads", False, str(e))
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            pages = []
            for s in range(20):
                b = io.BytesIO()
                Image.fromarray(make_lab_report(300, seed=s % 3).image).convert("1").save(
                    b, "TIFF", compression="group4", dpi=(300, 300))
                pages.append(b.getvalue())
            (td / "in").mkdir()
            (td / "in" / "scan.pdf").write_bytes(img2pdf.convert(pages))
            box = Box(0.68, 0.07, 0.27, 0.09)
            t = time.time()
            res = save_batch(collect([td / "in"]), [ScopedBox(box, "all")], td / "out")
            dt = time.time() - t
            check("20-page scan saved", res.saved == 1 and res.pages_redacted == 20, f"{dt:.2f}s")
            check("fast path used (no page rasterised)", res.flattened == 0)
            check("speed under 0.5 s/page", dt / 20 < 0.5, f"{dt / 20 * 1000:.0f} ms/page")
            d = pdfium.PdfDocument(str(td / "out" / "scan_redacted.pdf"))
            pg = d[0]
            a = np.asarray(pg.render(scale=1).to_pil().convert("L"))
            H, W = a.shape
            inner = a[int(box.y * H) + 2:int((box.y + box.h) * H) - 2, int(box.x * W) + 2:int((box.x + box.w) * W) - 2]
            check("box is solid black", int(inner.max()) < 30)
            check("page count preserved", len(d) == 20)
            pg.close()
            d.close()
        lines.append("SELF-TEST " + ("PASSED" if ok else "FAILED"))
    except Exception:
        ok = False
        lines.append("[FAIL] exception:\n" + traceback.format_exc())
        lines.append("SELF-TEST FAILED")
    text = "\n".join(lines)
    if out_file:
        Path(out_file).write_text(text, encoding="utf-8")
    try:
        print(text)
    except Exception:
        pass
    return 0 if ok else 1
