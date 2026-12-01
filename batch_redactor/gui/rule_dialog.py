"""Dialogs for editing one rule and for picking an area on a page."""
from __future__ import annotations

import base64
import re

import cv2
import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QFileDialog,
                               QFormLayout, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from barcode_redactor.gui.page_view import PageView, numpy_to_qimage

from ..core.profile import PATTERN_PRESETS, RULE_TYPES, Rule

HELP = {
    "label_value": "Finds a printed label (e.g. 'Patient Name:') anywhere on the page and redacts what is written "
                   "next to it or below it - typed or handwritten. Works when layouts differ between documents.",
    "words": "Redacts every occurrence of these words or names (e.g. a hospital or doctor name).",
    "pattern": "Redacts numbers and text that look like phone numbers, Aadhaar numbers, dates, e-mails …",
    "signature": "Redacts the signature/initials next to, above or below these labels. Ink that belongs to a label "
                 "containing one of the 'never redact' words (e.g. Investigator, PI) is always left visible.",
    "barcode": "Redacts 1D barcodes and optionally QR/2D codes (same engine as Barcode Redactor).",
    "image": "Redacts a logo or stamp wherever it appears. Pick it once on a page (or load a picture of it).",
    "fixed_area": "Always redacts the same area of the page (only useful when every document has the same layout).",
}


def _lines(text: str) -> list[str]:
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


class AreaPicker(QDialog):
    """Shows a page; the user drags a rectangle. Returns the normalised rectangle."""

    def __init__(self, image: np.ndarray, parent=None, title="Drag a box around the area"):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(900, 1000)
        self.rect_norm: list[float] | None = None
        self._image = image
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Drag a rectangle around the area, then click OK. Ctrl + mouse wheel zooms."))
        self.view = PageView()
        self.view.set_page(numpy_to_qimage(image))
        self.view.set_editable(True)
        self.view.set_draw_mode(True)
        self.view.regionsEdited.connect(self._on_drawn)
        lay.addWidget(self.view, 1)
        self.info = QLabel("No area selected yet.")
        lay.addWidget(self.info)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, self.view.fit)

    def _on_drawn(self):
        regs = self.view.regions()
        if not regs:
            return
        r = regs[-1] if len(regs) == 1 else max(regs, key=lambda q: q.w * q.h)
        # keep only the latest box
        self.rect_norm = [r.x, r.y, r.w, r.h]
        self.view.set_page(numpy_to_qimage(self._image), [r], keep_view=True)
        self.view.set_editable(True)
        self.view.set_draw_mode(True)
        self.info.setText(f"Selected: {r.w * 100:.0f}% × {r.h * 100:.0f}% of the page")


class RuleDialog(QDialog):
    def __init__(self, rule: Rule, parent=None, pick_area=None, crop_area=None):
        """pick_area() -> normalised rect or None; crop_area(rect) -> (gray image, dpi) or None."""
        super().__init__(parent)
        self.rule = rule
        self._pick_area = pick_area
        self._crop_area = crop_area
        self._image_b64 = rule.image_png_b64
        self._image_dpi = rule.image_dpi
        self._rect = list(rule.rect)
        self.setWindowTitle(f"{RULE_TYPES.get(rule.type, rule.type)} rule")
        self.setMinimumWidth(520)
        lay = QVBoxLayout(self)
        help_lbl = QLabel(HELP.get(rule.type, ""))
        help_lbl.setWordWrap(True)
        help_lbl.setProperty("muted", True)
        lay.addWidget(help_lbl)
        form = QFormLayout()
        lay.addLayout(form)
        self.ed_name = QLineEdit(rule.name)
        self.ed_name.setPlaceholderText(RULE_TYPES.get(rule.type, ""))
        form.addRow("Rule name", self.ed_name)
        t = rule.type
        if t in ("label_value", "signature"):
            self.ed_labels = QPlainTextEdit("\n".join(rule.labels))
            self.ed_labels.setPlaceholderText("One label per line, e.g.\nPatient Name\nUHID\nMobile")
            self.ed_labels.setMinimumHeight(110)
            form.addRow("Printed labels", self.ed_labels)
            self.ed_excl = QPlainTextEdit("\n".join(rule.exclude))
            self.ed_excl.setPlaceholderText("One per line, e.g.\nInvestigator\nPI\nWitness")
            self.ed_excl.setMaximumHeight(90)
            form.addRow("Never redact near" if t == "signature" else "Skip labels with", self.ed_excl)
        if t == "label_value":
            self.cmb_dir = QComboBox()
            self.cmb_dir.addItems(["Right of the label, else below", "Right of the label", "Below the label"])
            self.cmb_dir.setCurrentIndex({"auto": 0, "right": 1, "below": 2}.get(rule.direction, 0))
            form.addRow("Value is", self.cmb_dir)
            self.chk_label = QCheckBox("Also redact the label itself")
            self.chk_label.setChecked(rule.include_label)
            form.addRow("", self.chk_label)
            self.spin_dist = QDoubleSpinBox()
            self.spin_dist.setRange(10, 200)
            self.spin_dist.setSuffix(" mm")
            self.spin_dist.setValue(rule.max_distance_mm)
            form.addRow("Look at most", self.spin_dist)
        if t == "signature":
            self.spin_search = QDoubleSpinBox()
            self.spin_search.setRange(5, 60)
            self.spin_search.setSuffix(" mm")
            self.spin_search.setValue(rule.search_mm)
            form.addRow("Search above/below", self.spin_search)
        if t == "words":
            self.ed_terms = QPlainTextEdit("\n".join(rule.terms))
            self.ed_terms.setPlaceholderText("One word or name per line, e.g.\nShree Hospital\nDr. Mehta")
            self.ed_terms.setMinimumHeight(120)
            form.addRow("Words / names", self.ed_terms)
            self.chk_fuzzy = QCheckBox("Allow small OCR spelling errors")
            self.chk_fuzzy.setChecked(rule.fuzzy)
            form.addRow("", self.chk_fuzzy)
        if t == "pattern":
            box = QWidget()
            bl = QVBoxLayout(box)
            bl.setContentsMargins(0, 0, 0, 0)
            self.preset_boxes = {}
            for key, (label, _rx) in PATTERN_PRESETS.items():
                cb = QCheckBox(label)
                cb.setChecked(key in rule.presets)
                bl.addWidget(cb)
                self.preset_boxes[key] = cb
            form.addRow("Find", box)
            self.ed_regex = QPlainTextEdit("\n".join(rule.regexes))
            self.ed_regex.setPlaceholderText("Optional: your own patterns (regular expressions), one per line")
            self.ed_regex.setMaximumHeight(80)
            form.addRow("Custom", self.ed_regex)
        if t == "barcode":
            self.chk_2d = QCheckBox("Also QR / DataMatrix / 2D codes")
            self.chk_2d.setChecked(rule.include_2d)
            form.addRow("", self.chk_2d)
        if t == "image":
            self.img_preview = QLabel("No sample yet")
            self.img_preview.setMinimumHeight(90)
            self.img_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            form.addRow("Sample", self.img_preview)
            row = QHBoxLayout()
            b1 = QPushButton("Pick on current page…")
            b1.clicked.connect(self._pick_image)
            b2 = QPushButton("Load picture…")
            b2.clicked.connect(self._load_image)
            row.addWidget(b1)
            row.addWidget(b2)
            form.addRow("", row)
            self.spin_thr = QDoubleSpinBox()
            self.spin_thr.setRange(0.5, 0.98)
            self.spin_thr.setSingleStep(0.02)
            self.spin_thr.setValue(rule.threshold)
            self.spin_thr.setToolTip("Lower = finds faded/rotated copies but may hit similar shapes")
            form.addRow("Similarity needed", self.spin_thr)
            self._show_image()
        if t == "fixed_area":
            self.lbl_rect = QLabel()
            form.addRow("Area", self.lbl_rect)
            b = QPushButton("Pick on current page…")
            b.clicked.connect(self._pick_rect)
            form.addRow("", b)
            self.cmb_pages = QComboBox()
            self.cmb_pages.addItems(["All pages", "First page only", "Last page only"])
            self.cmb_pages.setCurrentIndex({"all": 0, "first": 1, "last": 2}.get(rule.pages, 0))
            form.addRow("Apply to", self.cmb_pages)
            self._show_rect()
        if t not in ("barcode", "fixed_area"):
            self.spin_pad = QDoubleSpinBox()
            self.spin_pad.setRange(0, 10)
            self.spin_pad.setSuffix(" mm")
            self.spin_pad.setSingleStep(0.5)
            self.spin_pad.setValue(rule.padding_mm)
            form.addRow("Extra margin", self.spin_pad)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self._accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    # ---------------------------------------------------------------- image / area helpers
    def _show_image(self):
        if not self._image_b64:
            self.img_preview.setText("No sample yet")
            return
        pm = QPixmap()
        pm.loadFromData(base64.b64decode(self._image_b64), "PNG")
        self.img_preview.setPixmap(pm.scaled(220, 110, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))

    def _pick_image(self):
        if self._pick_area is None or self._crop_area is None:
            QMessageBox.information(self, "No page", "Open a document first, then pick the logo or stamp on it.")
            return
        rect = self._pick_area()
        if not rect:
            return
        got = self._crop_area(rect)
        if got is None:
            return
        img, dpi = got
        ok, png = cv2.imencode(".png", img)
        if ok:
            self._image_b64 = base64.b64encode(png.tobytes()).decode()
            self._image_dpi = float(dpi)
            self._show_image()

    def _load_image(self):
        fn, _ = QFileDialog.getOpenFileName(self, "Picture of the logo / stamp", "",
                                            "Images (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)")
        if not fn:
            return
        img = cv2.imdecode(np.fromfile(fn, np.uint8), cv2.IMREAD_GRAYSCALE)
        if img is None:
            QMessageBox.warning(self, "Cannot read", "That picture could not be opened.")
            return
        ok, png = cv2.imencode(".png", img)
        self._image_b64 = base64.b64encode(png.tobytes()).decode()
        self._image_dpi = 300.0  # assume the picture was cut from a 300 dpi scan
        self._show_image()

    def _show_rect(self):
        if len(self._rect) == 4:
            x, y, w, h = self._rect
            self.lbl_rect.setText(f"{x * 100:.0f}% from left, {y * 100:.0f}% from top, "
                                  f"{w * 100:.0f}% × {h * 100:.0f}% of the page")
        else:
            self.lbl_rect.setText("Not set")

    def _pick_rect(self):
        if self._pick_area is None:
            QMessageBox.information(self, "No page", "Open a document first, then pick the area on it.")
            return
        rect = self._pick_area()
        if rect:
            self._rect = list(rect)
            self._show_rect()

    # ---------------------------------------------------------------- accept
    def _accept(self):
        r = self.rule
        t = r.type
        r.name = self.ed_name.text().strip()
        if t in ("label_value", "signature"):
            r.labels = _lines(self.ed_labels.toPlainText())
            r.exclude = _lines(self.ed_excl.toPlainText())
            if not r.labels:
                QMessageBox.warning(self, "Labels needed", "Enter at least one printed label to look for.")
                return
        if t == "label_value":
            r.direction = ["auto", "right", "below"][self.cmb_dir.currentIndex()]
            r.include_label = self.chk_label.isChecked()
            r.max_distance_mm = self.spin_dist.value()
        if t == "signature":
            r.search_mm = self.spin_search.value()
        if t == "words":
            r.terms = _lines(self.ed_terms.toPlainText())
            r.fuzzy = self.chk_fuzzy.isChecked()
            if not r.terms:
                QMessageBox.warning(self, "Words needed", "Enter at least one word or name.")
                return
        if t == "pattern":
            r.presets = [k for k, cb in self.preset_boxes.items() if cb.isChecked()]
            regs = _lines(self.ed_regex.toPlainText())
            for rx in regs:
                try:
                    re.compile(rx)
                except re.error as e:
                    QMessageBox.warning(self, "Invalid pattern", f"{rx}\n\n{e}")
                    return
            r.regexes = regs
            if not r.presets and not r.regexes:
                QMessageBox.warning(self, "Nothing selected", "Tick at least one kind of pattern.")
                return
        if t == "barcode":
            r.include_2d = self.chk_2d.isChecked()
        if t == "image":
            if not self._image_b64:
                QMessageBox.warning(self, "Sample needed", "Pick the logo/stamp on a page or load a picture of it.")
                return
            r.image_png_b64, r.image_dpi, r.threshold = self._image_b64, self._image_dpi, self.spin_thr.value()
        if t == "fixed_area":
            if len(self._rect) != 4:
                QMessageBox.warning(self, "Area needed", "Pick the area on a page first.")
                return
            r.rect = self._rect
            r.pages = ["all", "first", "last"][self.cmb_pages.currentIndex()]
        if hasattr(self, "spin_pad"):
            r.padding_mm = self.spin_pad.value()
        self.accept()
