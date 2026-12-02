"""Area Redactor: correctness, permanence and speed of user-drawn box redaction."""
import io
import time

import numpy as np
import pikepdf
import pypdfium2 as pdfium
import pytest
from PIL import Image

from area_redactor.core.batch import ScopedBox, collect, save_batch
from area_redactor.core.redact import Box, redact_file

from .area_docs import make_all

BOXES = [Box(0.68, 0.07, 0.27, 0.09), Box(0.06, 0.45, 0.32, 0.05)]


@pytest.fixture(scope="module")
def docs(tmp_path_factory):
    return make_all(tmp_path_factory.mktemp("area_in"))


def render(path, i, dpi=72):
    d = pdfium.PdfDocument(str(path))
    p = d[i]
    a = np.asarray(p.render(scale=dpi / 72).to_pil().convert("L")).astype(int)
    p.close()
    d.close()
    return a


def text_of(path):
    d = pdfium.PdfDocument(str(path))
    out = []
    for i in range(len(d)):
        p = d[i]
        tp = p.get_textpage()
        out.append(tp.get_text_range())
        tp.close()
        p.close()
    d.close()
    return " ".join(out)


def masks(shape, boxes, shrink=2, grow=5):
    H, W = shape
    inside = np.zeros(shape, bool)
    outside = np.ones(shape, bool)
    for b in boxes:
        x0, y0 = int(b.x * W), int(b.y * H)
        x1, y1 = int((b.x + b.w) * W), int((b.y + b.h) * H)
        inside[y0 + shrink:y1 - shrink, x0 + shrink:x1 - shrink] = True
        outside[max(0, y0 - grow):y1 + grow, max(0, x0 - grow):x1 + grow] = False
    return inside, outside


def without_fill_layer(path, dst):
    """Drop the drawn rectangle: what remains under it is what the file really contains."""
    with pikepdf.open(path) as p:
        for pg in p.pages:
            c = pg.obj.get("/Contents")
            if isinstance(c, pikepdf.Array) and len(c) > 1:
                pg.obj.Contents = pikepdf.Array(list(c)[:-1])
        p.save(dst)
    return dst


@pytest.mark.parametrize("name", ["scan_bw.pdf", "scan_gray.pdf", "scan_ocr.pdf", "rotated.pdf", "cropped.pdf",
                                  "digital.pdf"])
def test_pdf_box_black_rest_unchanged_and_permanent(docs, tmp_path, name):
    src = docs / name
    out = tmp_path / f"o_{name}"
    st = redact_file(src, out, lambda i, n: BOXES)
    n = len(pdfium.PdfDocument(str(src)))
    for i in range(n):
        a, b = render(src, i), render(out, i)
        assert a.shape == b.shape  # page size & orientation preserved
        inside, outside = masks(b.shape, BOXES)
        assert b[inside].max() < 30, "box not black"
        assert np.abs(a - b)[outside].mean() < 1.0, "content outside the boxes changed"
    if name != "digital.pdf":
        assert st.flattened_pages == 0  # scanned pages use the fast in-place path
        bare = without_fill_layer(out, tmp_path / "bare.pdf")
        for i in range(n):
            b = render(bare, i)
            inside, _ = masks(b.shape, BOXES[:1], shrink=3)
            assert b[inside].max() < 30, "original scan pixels still present under the box"


def test_hidden_ocr_text_removed(docs, tmp_path):
    out = tmp_path / "ocr.pdf"
    redact_file(docs / "scan_ocr.pdf", out, lambda i, n: BOXES)
    assert "SECRETWORD" in text_of(docs / "scan_ocr.pdf")
    assert "SECRETWORD" not in text_of(out)


def test_digital_text_under_box_is_gone_other_pages_untouched(docs, tmp_path):
    out = tmp_path / "dig.pdf"
    st = redact_file(docs / "digital.pdf", out, lambda i, n: BOXES if i == 0 else [])
    assert st.flattened_pages == 1 and st.pages_redacted == 1
    txt = text_of(out)
    assert "SECRETNAME" not in txt
    assert "Page two text" in txt  # page without boxes is copied unchanged (still searchable)


def test_metadata_removed(docs, tmp_path):
    src = tmp_path / "meta.pdf"
    with pikepdf.open(docs / "scan_bw.pdf") as p:
        p.docinfo["/Title"] = "Patient Asha Patel"
        p.save(src)
    out = tmp_path / "m.pdf"
    redact_file(src, out, lambda i, n: BOXES)
    with pikepdf.open(out) as p:
        assert "/Title" not in p.docinfo and "/Metadata" not in p.Root
    out2 = tmp_path / "m2.pdf"
    redact_file(src, out2, lambda i, n: BOXES, strip_metadata=False)
    with pikepdf.open(out2) as p:
        assert str(p.docinfo["/Title"]) == "Patient Asha Patel"


def test_file_size_not_inflated(docs, tmp_path):
    for name in ("scan_bw.pdf", "scan_gray.pdf"):
        out = tmp_path / name
        redact_file(docs / name, out, lambda i, n: BOXES)
        assert out.stat().st_size <= (docs / name).stat().st_size * 1.05


def test_images(tmp_path):
    from barcode_redactor.core.synth import make_lab_report

    im = Image.fromarray(make_lab_report(300, seed=3).image)
    im.save(tmp_path / "a.jpg", dpi=(300, 300), quality=85)
    im.convert("1").save(tmp_path / "b.png", dpi=(300, 300))
    fr = [Image.fromarray(make_lab_report(200, seed=s).image).convert("1") for s in range(3)]
    fr[0].save(tmp_path / "m.tif", save_all=True, append_images=fr[1:], compression="group4", dpi=(200, 200))
    for f in ("a.jpg", "b.png", "m.tif"):
        out = tmp_path / f"o_{f}"
        redact_file(tmp_path / f, out, lambda i, n: BOXES[:1])
        with Image.open(tmp_path / f) as a, Image.open(out) as o:
            assert o.size == a.size and o.mode == a.mode and getattr(o, "n_frames", 1) == getattr(a, "n_frames", 1)
            for k in range(getattr(o, "n_frames", 1)):
                o.seek(k)
                g = np.asarray(o.convert("L"))
                inside, _ = masks(g.shape, BOXES[:1], shrink=3)
                assert g[inside].max() < 30
        if f == "a.jpg":
            assert out.stat().st_size <= (tmp_path / f).stat().st_size * 1.05


def test_scopes_are_batch_wide(docs, tmp_path):
    items = collect([docs])
    gray, bw = docs / "scan_gray.pdf", docs / "scan_bw.pdf"  # 2 and 3 pages
    boxes = [ScopedBox(Box(0.1, 0.1, 0.1, 0.1), "all"),
             ScopedBox(Box(0.5, 0.5, 0.1, 0.1), "page", None, 1),  # page 2 of EVERY file
             ScopedBox(Box(0.3, 0.8, 0.1, 0.1), "last"),  # last page of every file
             ScopedBox(Box(0.7, 0.3, 0.1, 0.1), "here", gray, 0)]  # page 1 of one file only
    res = save_batch(items, boxes, tmp_path / "out")
    assert res.saved == len(items) and not res.failed

    def px(path, page, fx, fy):
        a = render(path, page)
        H, W = a.shape
        return a[int(fy * H), int(fx * W)]

    g = tmp_path / "out" / "scan_gray_redacted.pdf"
    b = tmp_path / "out" / "scan_bw_redacted.pdf"
    for f, n in ((g, 2), (b, 3)):
        for p in range(n):
            assert px(f, p, 0.15, 0.15) < 30  # every page, every file
            assert (px(f, p, 0.55, 0.55) < 30) == (p == 1)  # page 2 only - in both files
            assert (px(f, p, 0.35, 0.85) < 30) == (p == n - 1)  # last page only - in both files
    assert px(g, 0, 0.75, 0.35) < 30 and px(g, 1, 0.75, 0.35) > 128  # one page of one file
    assert px(b, 0, 0.75, 0.35) > 128


def test_page_scope_skips_files_without_that_page(docs, tmp_path):
    one = tmp_path / "one"
    one.mkdir()
    import shutil

    shutil.copy(docs / "scan_ocr.pdf", one / "single.pdf")  # 1 page
    res = save_batch(collect([one]), [ScopedBox(Box(0.1, 0.1, 0.1, 0.1), "page", None, 2)], tmp_path / "o")
    assert res.saved == 0 and res.skipped == ["single.pdf"]


def test_speed_200_pages(tmp_path):
    import img2pdf

    from barcode_redactor.core.synth import make_lab_report

    b = io.BytesIO()
    Image.fromarray(make_lab_report(300, seed=1).image).convert("1").save(b, "TIFF", compression="group4",
                                                                        dpi=(300, 300))
    src = tmp_path / "big.pdf"
    src.write_bytes(img2pdf.convert([b.getvalue()] * 200))
    t = time.time()
    st = redact_file(src, tmp_path / "big_out.pdf", lambda i, n: BOXES)
    dt = time.time() - t
    assert st.fast_pages == 200
    assert dt / 200 < 0.25, f"{dt / 200 * 1000:.0f} ms/page"


def test_cancel_and_corrupt(docs, tmp_path):
    from area_redactor.core.redact import Cancelled

    with pytest.raises(Cancelled):
        redact_file(docs / "scan_bw.pdf", tmp_path / "c.pdf", lambda i, n: BOXES, is_cancelled=lambda: True)
    assert not (tmp_path / "c.pdf").exists()
    bad = tmp_path / "bad_in"
    bad.mkdir()
    (bad / "broken.pdf").write_bytes(b"%PDF-1.4 nonsense")
    import shutil

    shutil.copy(docs / "scan_bw.pdf", bad / "ok.pdf")
    res = save_batch(collect([bad]), [ScopedBox(BOXES[0], "all")], tmp_path / "o")
    assert res.saved == 1 and len(res.failed) == 1
