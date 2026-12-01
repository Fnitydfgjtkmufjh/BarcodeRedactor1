"""Batch Redactor main window: Barcode Redactor's review/preview/save workflow + redaction profiles."""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                               QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QRadioButton,
                               QToolButton, QVBoxLayout, QWidget)

from barcode_redactor.core.documents import open_document
from barcode_redactor.core.processing import Options, write_report
from barcode_redactor.gui.main_window import MainWindow

from .. import __version__
from ..core.engine import ProfileEngine
from ..core.ocr import available_languages, find_tesseract
from ..core.profile import (RULE_TYPES, Profile, Rule, ensure_starter_profiles, list_profiles, profile_path,
                            profiles_dir)
from .rule_dialog import AreaPicker, RuleDialog

RESOURCES = Path(__file__).resolve().parent.parent / "resources"
LANG_NAMES = {"eng": "English", "hin": "Hindi", "guj": "Gujarati", "mar": "Marathi"}


class BatchWindow(MainWindow):
    APP_TITLE = "Batch Redactor"
    SETTINGS_NAME = "BatchRedactor"
    RESOURCES_DIR = RESOURCES
    T = {
        "detect": "Find Items", "redact": "Redact Batch", "detecting": "Finding items with the profile",
        "item": "region", "items_found": "region(s)",
        "reviewed_tip": "Confirm that you checked this page and everything that must be hidden is covered",
        "none_found": "nothing matched the profile", "all_found": "All pages had matches or were reviewed.",
        "all_have": "Every page has matches. Check the redacted preview, then click Save.",
        "no_reason_prefix": "Nothing matched",
    }
    LEGEND = ("<span style='color:#2563eb'>■</span> matched by a rule (hover a page box to see which) &nbsp; "
              "<span style='color:#ea580c'>■</span> low confidence &nbsp; "
              "<span style='color:#9333ea'>■</span> drawn / edited by you")

    def __init__(self):
        try:
            ensure_starter_profiles()
        except OSError:
            pass
        self.profile: Profile | None = None
        self._profile_paths: dict[str, Path] = {}
        self._populating = False
        super().__init__()
        if find_tesseract() is None:
            self._set_status("⚠ Text recognition (OCR) engine not found – text, label and signature rules "
                             "will not work. Barcode, logo and fixed-area rules still work.")

    # ------------------------------------------------------------------ engine hooks
    def make_engine(self, opts: Options, is_cancelled=lambda: False):
        prof = copy.deepcopy(self.profile) if self.profile else Profile("Empty")
        return ProfileEngine(prof, opts, is_cancelled)

    def make_report(self, entries, path):
        return write_report(entries, path, region_column="Regions redacted", method_column="Matched rules")

    def options(self) -> Options:
        dpi = [0, 200, 300, 600][self.cmb_dpi.currentIndex()]
        p = self.profile
        return Options(redaction_color=p.redaction_color if p else "black", padding_mm=p.padding_mm if p else 1.0,
                       output_dpi=dpi, pdf_compression="lossless" if self.cmb_comp.currentIndex() == 1 else "auto")

    # ------------------------------------------------------------------ settings panel
    def _build_settings_panel(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)

        prof = QGroupBox("Redaction profile")
        pl = QVBoxLayout(prof)
        row = QHBoxLayout()
        self.cmb_profile = QComboBox()
        self.cmb_profile.setMinimumWidth(160)
        self.cmb_profile.currentIndexChanged.connect(self._on_profile_selected)
        row.addWidget(self.cmb_profile, 1)
        self.btn_prof_menu = QToolButton()
        self.btn_prof_menu.setText("Manage ▾")
        self.btn_prof_menu.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        m = QMenu(self)
        m.addAction("New profile…", self._new_profile)
        m.addAction("Duplicate…", self._duplicate_profile)
        m.addAction("Rename…", self._rename_profile)
        m.addSeparator()
        m.addAction("Import from file…", self._import_profile)
        m.addAction("Export to file…", self._export_profile)
        m.addSeparator()
        m.addAction("Open profiles folder", self._open_profiles_folder)
        m.addAction("Delete…", self._delete_profile)
        self.btn_prof_menu.setMenu(m)
        row.addWidget(self.btn_prof_menu)
        pl.addLayout(row)
        self.lbl_prof_desc = QLabel()
        self.lbl_prof_desc.setWordWrap(True)
        self.lbl_prof_desc.setProperty("muted", True)
        pl.addWidget(self.lbl_prof_desc)

        pl.addWidget(QLabel("Rules (tick to enable, double-click to edit):"))
        self.lst_rules = QListWidget()
        self.lst_rules.setMinimumHeight(170)
        self.lst_rules.setWordWrap(True)
        self.lst_rules.itemChanged.connect(self._on_rule_toggled)
        self.lst_rules.itemDoubleClicked.connect(lambda _it: self._edit_rule())
        pl.addWidget(self.lst_rules, 1)
        rrow = QHBoxLayout()
        self.btn_add_rule = QToolButton()
        self.btn_add_rule.setText("Add rule ▾")
        self.btn_add_rule.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        am = QMenu(self)
        for key, label in RULE_TYPES.items():
            am.addAction(label, lambda _checked=False, k=key: self._add_rule(k))
        self.btn_add_rule.setMenu(am)
        self.btn_edit_rule = QPushButton("Edit")
        self.btn_edit_rule.clicked.connect(self._edit_rule)
        self.btn_del_rule = QPushButton("Remove")
        self.btn_del_rule.clicked.connect(self._remove_rule)
        rrow.addWidget(self.btn_add_rule)
        rrow.addWidget(self.btn_edit_rule)
        rrow.addWidget(self.btn_del_rule)
        rrow.addStretch(1)
        pl.addLayout(rrow)

        opt = QFormLayout()
        self.cmb_color = QComboBox()
        self.cmb_color.addItems(["Black", "White"])
        self.cmb_color.currentIndexChanged.connect(self._on_profile_option)
        opt.addRow("Fill colour", self.cmb_color)
        self.spin_pad = QDoubleSpinBox()
        self.spin_pad.setRange(0.0, 10.0)
        self.spin_pad.setSingleStep(0.5)
        self.spin_pad.setSuffix(" mm")
        self.spin_pad.valueChanged.connect(self._on_profile_option)
        opt.addRow("Extra margin", self.spin_pad)
        langs = QWidget()
        ll = QHBoxLayout(langs)
        ll.setContentsMargins(0, 0, 0, 0)
        self.lang_boxes: dict[str, QCheckBox] = {}
        avail = set(available_languages()) or {"eng"}
        for code, name in LANG_NAMES.items():
            if code in avail:
                cb = QCheckBox(name)
                cb.toggled.connect(self._on_profile_option)
                ll.addWidget(cb)
                self.lang_boxes[code] = cb
        ll.addStretch(1)
        opt.addRow("Document language", langs)
        self.chk_flag_empty = QCheckBox("Flag documents where nothing matched")
        self.chk_flag_empty.toggled.connect(self._on_profile_option)
        opt.addRow("", self.chk_flag_empty)
        pl.addLayout(opt)
        lay.addWidget(prof, 1)

        mode = QGroupBox("Workflow")
        ml = QVBoxLayout(mode)
        self.rb_review = QRadioButton("Review before saving (recommended)")
        self.rb_auto = QRadioButton("Automatic: redact and save in one step")
        self.mode_group = QButtonGroup(self)
        self.mode_group.addButton(self.rb_review)
        self.mode_group.addButton(self.rb_auto)
        ml.addWidget(self.rb_review)
        ml.addWidget(self.rb_auto)
        lay.addWidget(mode)

        out = QGroupBox("Output")
        ol = QFormLayout(out)
        frow = QHBoxLayout()
        self.ed_out = QLineEdit()
        self.ed_out.setReadOnly(True)
        self.ed_out.setPlaceholderText("Choose a folder…")
        b = QToolButton()
        b.setIcon(self._std("SP_DirOpenIcon"))
        b.clicked.connect(self.choose_output)
        frow.addWidget(self.ed_out, 1)
        frow.addWidget(b)
        ol.addRow("Folder", frow)
        self.cmb_dpi = QComboBox()
        self.cmb_dpi.addItems(["Match scan", "200 dpi", "300 dpi", "600 dpi"])
        ol.addRow("PDF resolution", self.cmb_dpi)
        self.cmb_comp = QComboBox()
        self.cmb_comp.addItems(["Auto (small files)", "Lossless (larger)"])
        ol.addRow("PDF compression", self.cmb_comp)
        self.btn_open_out = QPushButton(self._std("SP_DirIcon"), "Open output folder")
        self.btn_open_out.clicked.connect(self.open_output)
        ol.addRow(self.btn_open_out)
        lay.addWidget(out)
        priv = QLabel("🔒 Everything, including text recognition, runs on this computer.")
        priv.setWordWrap(True)
        priv.setProperty("muted", True)
        lay.addWidget(priv)
        w.setMinimumWidth(320)
        self._reload_profiles()
        return w

    # ------------------------------------------------------------------ settings persistence
    def _load_settings(self):
        s = self.settings
        (self.rb_auto if s.value("mode", "review") == "auto" else self.rb_review).setChecked(True)
        self.cmb_dpi.setCurrentIndex(int(s.value("dpi_index", 0)))
        self.cmb_comp.setCurrentIndex(int(s.value("comp_index", 0)))
        self.ed_out.setText(s.value("output_dir", "") or "")
        last = s.value("profile", "")
        if last:
            i = self.cmb_profile.findText(last)
            if i >= 0:
                self.cmb_profile.setCurrentIndex(i)
        self._detect_settings_dirty = False

    def _save_settings(self):
        s = self.settings
        s.setValue("mode", "auto" if self.rb_auto.isChecked() else "review")
        s.setValue("dpi_index", self.cmb_dpi.currentIndex())
        s.setValue("comp_index", self.cmb_comp.currentIndex())
        s.setValue("output_dir", self.ed_out.text())
        s.setValue("profile", self.profile.name if self.profile else "")
        s.setValue("dark", self.dark)

    def show_about(self):
        ocr = find_tesseract()
        QMessageBox.about(self, "About Batch Redactor",
                          f"<b>Batch Redactor {__version__}</b><br><br>"
                          "Redacts what each profile describes – text after labels, names, numbers, "
                          "patient signatures/initials, barcodes, logos and stamps – in batches of scanned "
                          "documents.<br><br>"
                          f"Text recognition: Tesseract OCR ({'available' if ocr else 'NOT FOUND'})<br>"
                          f"Profiles folder: {profiles_dir()}<br><br>"
                          "Everything runs locally; no document content leaves this computer.<br>"
                          "See THIRD_PARTY_LICENSES.md for bundled open-source components.")

    def _update_buttons(self):
        super()._update_buttons()
        idle = not self.runner.busy
        for wdg in (self.cmb_profile, self.btn_prof_menu, self.lst_rules, self.btn_add_rule, self.btn_edit_rule,
                    self.btn_del_rule, self.cmb_color, self.spin_pad, self.chk_flag_empty, *self.lang_boxes.values()):
            wdg.setEnabled(idle)

    # ------------------------------------------------------------------ profiles
    def _reload_profiles(self, select: str | None = None):
        self._profile_paths = {}
        for pth in list_profiles():
            try:
                self._profile_paths[Profile.load(pth).name] = pth
            except Exception:
                continue
        cur = select or (self.profile.name if self.profile else None)
        self.cmb_profile.blockSignals(True)
        self.cmb_profile.clear()
        self.cmb_profile.addItems(sorted(self._profile_paths, key=str.lower))
        self.cmb_profile.blockSignals(False)
        i = self.cmb_profile.findText(cur) if cur else -1
        self.cmb_profile.setCurrentIndex(max(0, i))
        self._on_profile_selected()

    def _on_profile_selected(self, *_):
        name = self.cmb_profile.currentText()
        pth = self._profile_paths.get(name)
        try:
            self.profile = Profile.load(pth) if pth else None
        except Exception as e:
            QMessageBox.warning(self, "Profile error", f"Could not read profile '{name}':\n{e}")
            self.profile = None
        self._show_profile()
        self._on_detect_option()

    def _show_profile(self):
        p = self.profile
        self._populating = True
        self.lst_rules.clear()
        self.lbl_prof_desc.setText(p.description if p and p.description else "")
        if p:
            for r in p.rules:
                it = QListWidgetItem(f"{r.title}\n   {RULE_TYPES.get(r.type, r.type)}: {r.summary()}")
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Checked if r.enabled else Qt.CheckState.Unchecked)
                it.setToolTip(r.summary())
                self.lst_rules.addItem(it)
            self.cmb_color.setCurrentIndex(1 if p.redaction_color == "white" else 0)
            self.spin_pad.setValue(p.padding_mm)
            for code, cb in self.lang_boxes.items():
                cb.setChecked(code in p.ocr_languages)
            self.chk_flag_empty.setChecked(p.flag_documents_without_redactions)
        self._populating = False

    def _save_profile(self):
        if self.profile is None:
            return
        pth = self._profile_paths.get(self.profile.name) or profile_path(self.profile.name)
        try:
            self.profile.save(pth)
            self._profile_paths[self.profile.name] = pth
        except OSError as e:
            QMessageBox.warning(self, "Cannot save profile", str(e))
        self._on_detect_option()

    def _on_profile_option(self, *_):
        if self._populating or self.profile is None:
            return
        p = self.profile
        p.redaction_color = "white" if self.cmb_color.currentIndex() == 1 else "black"
        p.padding_mm = self.spin_pad.value()
        langs = [c for c, cb in self.lang_boxes.items() if cb.isChecked()]
        p.ocr_languages = langs or ["eng"]
        p.flag_documents_without_redactions = self.chk_flag_empty.isChecked()
        self._save_profile()
        self._update_redacted_preview()

    def _ask_name(self, title: str, default: str = "") -> str | None:
        name, ok = QInputDialog.getText(self, title, "Profile name:", text=default)
        name = name.strip() if ok else ""
        if not name:
            return None
        if name in self._profile_paths:
            QMessageBox.warning(self, "Name in use", f"A profile called '{name}' already exists.")
            return None
        return name

    def _new_profile(self):
        name = self._ask_name("New profile")
        if not name:
            return
        p = Profile(name, description="")
        p.save(profile_path(name))
        self._reload_profiles(select=name)
        self._set_status("Profile created – now add rules with 'Add rule'.")

    def _duplicate_profile(self):
        if not self.profile:
            return
        name = self._ask_name("Duplicate profile", self.profile.name + " (copy)")
        if not name:
            return
        p = copy.deepcopy(self.profile)
        p.name = name
        p.save(profile_path(name))
        self._reload_profiles(select=name)

    def _rename_profile(self):
        if not self.profile:
            return
        old = self.profile.name
        name = self._ask_name("Rename profile", old)
        if not name:
            return
        old_path = self._profile_paths.get(old)
        self.profile.name = name
        self.profile.save(profile_path(name))
        if old_path and old_path.exists() and old_path != profile_path(name):
            old_path.unlink()
        self._reload_profiles(select=name)

    def _delete_profile(self):
        if not self.profile:
            return
        r = QMessageBox.question(self, "Delete profile", f"Delete the profile '{self.profile.name}'?")
        if r != QMessageBox.StandardButton.Yes:
            return
        pth = self._profile_paths.get(self.profile.name)
        if pth and pth.exists():
            pth.unlink()
        self.profile = None
        self._reload_profiles()

    def _import_profile(self):
        fn, _ = QFileDialog.getOpenFileName(self, "Import profile", "", "Redaction profile (*.json)")
        if not fn:
            return
        try:
            p = Profile.load(fn)
        except Exception as e:
            QMessageBox.warning(self, "Not a profile", f"This file is not a valid profile:\n{e}")
            return
        base, n = p.name, 2
        while p.name in self._profile_paths:
            p.name = f"{base} ({n})"
            n += 1
        p.save(profile_path(p.name))
        self._reload_profiles(select=p.name)

    def _export_profile(self):
        if not self.profile:
            return
        fn, _ = QFileDialog.getSaveFileName(self, "Export profile", f"{self.profile.name}.json",
                                            "Redaction profile (*.json)")
        if fn:
            self.profile.save(fn)
            self._set_status(f"Profile exported to {fn}")

    def _open_profiles_folder(self):
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        profiles_dir().mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(profiles_dir())))

    # ------------------------------------------------------------------ rules
    def _on_rule_toggled(self, item: QListWidgetItem):
        if self._populating or self.profile is None:
            return
        i = self.lst_rules.row(item)
        if 0 <= i < len(self.profile.rules):
            self.profile.rules[i].enabled = item.checkState() == Qt.CheckState.Checked
            self._save_profile()

    def _pick_area(self):
        if self._preview_img is None:
            QMessageBox.information(self, "No page open", "Select a document in the list first.")
            return None
        dlg = AreaPicker(self._preview_img, self)
        return dlg.rect_norm if dlg.exec() == QDialog.DialogCode.Accepted else None

    def _crop_area(self, rect):
        e = self._entry()
        if e is None:
            return None
        try:
            with open_document(e.path) as d:
                rp = d.render(self.cur_page, 300)
        except Exception as ex:
            QMessageBox.warning(self, "Cannot read page", str(ex))
            return None
        img = rp.image
        if img.ndim == 3:
            import cv2

            img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        H, W = img.shape
        x, y, w, h = rect
        x0, y0 = max(0, int(x * W)), max(0, int(y * H))
        x1, y1 = min(W, int((x + w) * W)), min(H, int((y + h) * H))
        if x1 - x0 < 5 or y1 - y0 < 5:
            return None
        return img[y0:y1, x0:x1].copy(), rp.dpi

    def _edit_dialog(self, rule: Rule) -> bool:
        dlg = RuleDialog(rule, self, pick_area=self._pick_area, crop_area=self._crop_area)
        return dlg.exec() == QDialog.DialogCode.Accepted

    def _add_rule(self, rtype: str):
        if self.profile is None:
            QMessageBox.information(self, "No profile", "Create a profile first (Manage ▾ → New profile).")
            return
        rule = Rule(rtype)
        if rtype == "signature":
            from ..core.profile import PARTICIPANT_SIGNATURE_LABELS, STAFF_EXCLUSIONS

            rule.labels, rule.exclude = list(PARTICIPANT_SIGNATURE_LABELS), list(STAFF_EXCLUSIONS)
        if self._edit_dialog(rule):
            self.profile.rules.append(rule)
            self._save_profile()
            self._show_profile()
            self.lst_rules.setCurrentRow(len(self.profile.rules) - 1)

    def _edit_rule(self):
        i = self.lst_rules.currentRow()
        if self.profile is None or not (0 <= i < len(self.profile.rules)):
            return
        rule = copy.deepcopy(self.profile.rules[i])
        if self._edit_dialog(rule):
            self.profile.rules[i] = rule
            self._save_profile()
            self._show_profile()
            self.lst_rules.setCurrentRow(i)

    def _remove_rule(self):
        i = self.lst_rules.currentRow()
        if self.profile is None or not (0 <= i < len(self.profile.rules)):
            return
        r = QMessageBox.question(self, "Remove rule", f"Remove the rule '{self.profile.rules[i].title}'?")
        if r == QMessageBox.StandardButton.Yes:
            del self.profile.rules[i]
            self._save_profile()
            self._show_profile()

    # ------------------------------------------------------------------ guard: need a profile
    def detect_barcodes(self):
        if self.profile is None or not any(r.enabled for r in self.profile.rules):
            QMessageBox.information(self, "No rules", "Choose a profile with at least one enabled rule first.")
            return
        super().detect_barcodes()

    def redact_barcodes(self):
        if self.profile is None or not any(r.enabled for r in self.profile.rules):
            QMessageBox.information(self, "No rules", "Choose a profile with at least one enabled rule first.")
            return
        super().redact_barcodes()


__all__ = ["BatchWindow", "QApplication"]
