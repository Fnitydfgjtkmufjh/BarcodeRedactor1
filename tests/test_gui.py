"""Headless GUI smoke test (runs in CI with QT_QPA_PLATFORM=offscreen)."""
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from barcode_redactor.core.models import Region  # noqa: E402

from .helpers import make_scanned_pdf  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def wait_idle(app, win, timeout=180):
    t = time.time()
    while (win.runner.busy or win._after_task) and time.time() - t < timeout:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(20):
        app.processEvents()
    assert not win.runner.busy


def test_full_workflow(app, tmp_path):
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "cfg"))
    from barcode_redactor.gui.main_window import MainWindow

    src = tmp_path / "in"
    src.mkdir()
    make_scanned_pdf(src / "lab.pdf", specs=({"bw": True}, {}), without_barcode_pages=(1,))
    (src / "broken.pdf").write_bytes(b"%PDF broken")
    out = tmp_path / "out"

    win = MainWindow()
    win.show()
    win.ed_out.setText(str(out))
    win.add_paths([str(src)])
    wait_idle(app, win)
    assert [e.name for e in win.entries] == ["broken.pdf", "lab.pdf"]
    assert win.entries[1].page_count == 2 and win.entries[0].error

    win.tree.setCurrentItem(win.tree.topLevelItem(1))
    app.processEvents()
    assert win._preview_img is not None

    win.detect_barcodes()
    wait_idle(app, win)
    lab = win.entries[1]
    assert len(lab.page(0).regions) == 1
    # jump to page 2 by typing the number, then back to page 1
    win.page_jump.spin.setValue(2)
    assert win.cur_page == 1 and win.page_jump.text() == "Page 2 of 2"
    win.page_jump.spin.setValue(1)
    assert win.cur_page == 0
    assert lab.page(1).review_required and not lab.page(1).regions  # blank page flagged

    # jump to the page needing review and draw a box with the mouse
    win.next_review()
    assert win.cur_entry == 1 and win.cur_page == 1
    for _ in range(10):
        app.processEvents()
    v = win.view_orig
    v.set_zoom(0.5)
    win.btn_draw.setChecked(True)
    assert v.draw_mode
    vp = v.viewport()
    QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(40, 40))
    QTest.mouseMove(vp, QPoint(140, 90))
    QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(140, 90))
    app.processEvents()
    p1 = lab.page(1)
    assert len(p1.regions) == 1 and p1.regions[0].method == "manual"
    assert p1.edited and p1.reviewed and not p1.needs_attention

    # programmatic add + delete
    v._add_region_item(Region(0.5, 0.5, 0.1, 0.1, method="manual"))
    v.regionsEdited.emit()
    assert len(p1.regions) == 2
    v.select_all_regions()
    v.delete_selected()
    assert len(p1.regions) == 0

    win.prev_page()
    v.zoom_by(1.25)
    v.fit()
    win.set_dark(True)
    win.set_dark(False)

    summaries = []
    win._show_summary = lambda r: summaries.append(r)
    win.save_files(skip_review_check=True)
    wait_idle(app, win)
    assert (out / "lab_redacted.pdf").exists()
    assert summaries and summaries[0]["saved"] == 1 and summaries[0]["failed"] == 1
    assert list(out.glob("redaction_report_*.csv"))
    win.close()


def test_batch_window_workflow(app, tmp_path, monkeypatch):
    from batch_redactor.core.ocr import find_tesseract

    if find_tesseract() is None:
        pytest.skip("Tesseract OCR not installed")
    monkeypatch.setenv("BATCHREDACTOR_PROFILES", str(tmp_path / "profiles"))
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "cfg2"))
    import io

    import img2pdf
    from PIL import Image

    from batch_redactor.core.synth_forms import make_form
    from batch_redactor.gui.main_window import BatchWindow

    src = tmp_path / "in"
    src.mkdir()
    b = io.BytesIO()
    Image.fromarray(make_form(300, seed=1).image).save(b, "PNG", dpi=(300, 300))
    (src / "icf.pdf").write_bytes(img2pdf.convert([b.getvalue()]))
    win = BatchWindow()
    win.show()
    assert win.cmb_profile.count() == 2  # starter profiles
    i = win.cmb_profile.findText("Example - Clinical trial participant identifiers")
    win.cmb_profile.setCurrentIndex(i)
    assert win.profile is not None and win.lst_rules.count() == len(win.profile.rules)
    # toggle a rule off and on (saved to the profile file)
    it = win.lst_rules.item(0)
    it.setCheckState(Qt.CheckState.Unchecked)
    assert win.profile.rules[0].enabled is False
    it.setCheckState(Qt.CheckState.Checked)
    win.ed_out.setText(str(tmp_path / "out"))
    win.add_paths([str(src)])
    wait_idle(app, win)
    win.tree.setCurrentItem(win.tree.topLevelItem(0))
    app.processEvents()
    win.detect_barcodes()
    wait_idle(app, win)
    assert win.entries[0].barcode_count >= 6
    summaries = []
    win._show_summary = lambda r: summaries.append(r)
    win.save_files(skip_review_check=True)
    wait_idle(app, win)
    assert (tmp_path / "out" / "icf_redacted.pdf").exists()
    # rule dialog opens and validates without a document-picker
    from batch_redactor.core.profile import Rule
    from batch_redactor.gui.rule_dialog import RuleDialog

    for t in ("label_value", "words", "pattern", "signature", "barcode", "image", "fixed_area"):
        d = RuleDialog(Rule(t), win)
        d.show()
        app.processEvents()
        d.close()
    win.close()


def test_area_window_workflow(app, tmp_path):
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path / "cfg3"))
    import pypdfium2 as pdfium

    from area_redactor.gui.main_window import AreaWindow

    src = tmp_path / "in"
    src.mkdir()
    make_scanned_pdf(src / "a.pdf", specs=({"bw": True}, {}))
    make_scanned_pdf(src / "b.pdf", specs=({}, {}))
    win = AreaWindow()
    win._quiet = True
    win.show()
    win.ed_out.setText(str(tmp_path / "out"))
    win.add_paths([str(src)])
    for _ in range(10):
        app.processEvents()
    assert [it.path.name for it in win.items] == ["a.pdf", "b.pdf"] and win.items[0].pages == 2
    win.page_jump.spin.setValue(2)  # jump to page
    assert win.page == 1 and win.page_jump.text() == "Page 2 of 2"
    win.page_jump.spin.setValue(1)
    assert win.page == 0
    v = win.view
    v.set_zoom(0.5)
    assert win.btn_draw.isChecked() and v.draw_mode
    vp = v.viewport()

    def at(fx, fy):  # viewport point for a fraction of the page (the page may be centred in the view)
        sr = v.sceneRect()
        return v.mapFromScene(QPointF(sr.width() * fx, sr.height() * fy))

    def drag(a, b):
        QTest.mousePress(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
        QTest.mouseMove(vp, b)
        QTest.mouseRelease(vp, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)
        app.processEvents()

    def centre():
        sr = v.sceneRect()
        v.centerOn(sr.width() * 0.5, sr.height() * 0.2)
        app.processEvents()

    # 1) draw a box (default: every page, all files) ...
    centre()
    drag(at(0.65, 0.08), at(0.95, 0.15))
    assert len(win.boxes) == 1 and win.boxes[0].scope == "all"
    assert abs(win.boxes[0].box.x - 0.65) < 0.02
    # ... it stays selected, so switching the dropdown changes THAT box (the reported problem)
    assert win._selected_boxes() == win.boxes
    win.cmb_scope.setCurrentIndex(win.cmb_scope.findData("page"))
    app.processEvents()
    assert win.boxes[0].scope == "page" and win.boxes[0].page == 0 and len(win.boxes) == 1
    # shown on page 1 of a.pdf, not on page 2; and on page 1 of b.pdf without doing anything there
    assert len(win._shown) == 1
    win.next_page()
    assert len(win._shown) == 0
    win.tree.setCurrentItem(win.tree.topLevelItem(1))
    app.processEvents()
    assert win.cur == 1 and len(win._shown) == 1
    # 2) new boxes now use "page" scope: draw one on page 2 of b.pdf -> applies to page 2 of a.pdf too
    win.next_page()
    centre()
    drag(at(0.10, 0.20), at(0.30, 0.25))
    assert len(win.boxes) == 2 and win.boxes[1].scope == "page" and win.boxes[1].page == 1
    win.tree.setCurrentItem(win.tree.topLevelItem(0))
    app.processEvents()
    win.next_page()
    assert len(win._shown) == 1
    win.save()
    t = time.time()
    while win.runner.busy and time.time() - t < 120:
        app.processEvents()
        time.sleep(0.02)
    for _ in range(20):
        app.processEvents()
    import numpy as np

    def region(doc, page, box):
        img = np.asarray(doc[page].render(scale=0.5).to_pil().convert("L")).astype(int)
        H, W = img.shape
        x0, y0, x1, y1 = box
        return img[int(y0 * H) + 2:int(y1 * H) - 2, int(x0 * W) + 2:int(x1 * W) - 2]

    for name in ("a", "b"):
        d = pdfium.PdfDocument(str(tmp_path / "out" / f"{name}_redacted.pdf"))
        o = pdfium.PdfDocument(str(src / f"{name}.pdf"))
        assert len(d) == 2
        for pi, box in enumerate(((0.65, 0.08, 0.95, 0.15), (0.10, 0.20, 0.30, 0.25))):
            assert region(d, pi, box).max() < 30, (name, pi)  # redacted on its own page
            # the other page is untouched there (identical to the original)
            assert np.abs(region(d, 1 - pi, box) - region(o, 1 - pi, box)).mean() < 2, (name, pi)
        d.close()
        o.close()
    win.close()
