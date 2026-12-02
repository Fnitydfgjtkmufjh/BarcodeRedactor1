"""Area Redactor window: draw boxes on a page, choose where they apply, save fast."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QSettings, QSize, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QFont, QIcon, QKeySequence, QPen
from PySide6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox, QProgressBar, QPushButton,
                               QSizePolicy, QSplitter, QStyle, QToolBar, QToolButton, QTreeWidget, QTreeWidgetItem,
                               QVBoxLayout, QWidget)

from barcode_redactor.core.documents import open_document
from barcode_redactor.core.models import Region
from barcode_redactor.gui.page_jump import PageJump
from barcode_redactor.gui.page_view import PageView, RegionItem, numpy_to_qimage
from barcode_redactor.gui.theme import apply_theme, system_prefers_dark
from barcode_redactor.gui.workers import TaskRunner

from .. import __version__
from ..core.batch import SCOPES, ScopedBox, boxes_for, collect, save_batch, scope_label
from ..core.redact import SUPPORTED, Box

PREVIEW_DPI = 110
RESOURCES = Path(__file__).resolve().parent.parent / "resources"
SCOPE_COLORS = {"all": QColor("#dc2626"), "page": QColor("#ea580c"), "last": QColor("#0d9488"),
                "here": QColor("#9333ea"), "file": QColor("#2563eb")}


class ScopeRegionItem(RegionItem):
    """Box coloured and labelled by where it applies."""

    def restyle(self):
        col = SCOPE_COLORS.get(self.region.fmt, QColor("#dc2626"))
        pen = QPen(col, 2)
        pen.setCosmetic(True)
        self.setPen(pen)
        fill = QColor(col)
        fill.setAlpha(110)
        self.setBrush(QBrush(fill))

    def paint(self, painter, option, widget=None):
        super().paint(painter, option, widget)
        label = self.region.method or ""
        if not label:
            return
        painter.save()
        scale = max(self.view.transform().m11(), 1e-6)
        painter.scale(1 / scale, 1 / scale)  # constant on-screen text size
        r = self.rect()
        x, y = r.left() * scale + 3, r.top() * scale + 3
        f = QFont()
        f.setPointSizeF(8.5)
        f.setBold(True)
        painter.setFont(f)
        fm = painter.fontMetrics()
        w, h = fm.horizontalAdvance(label) + 8, fm.height() + 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(SCOPE_COLORS.get(self.region.fmt, QColor("#dc2626")))
        painter.drawRect(int(x), int(y), w, h)
        painter.setPen(QColor("#ffffff"))
        painter.drawText(int(x) + 4, int(y) + fm.ascent() + 1, label)
        painter.restore()


class AreaPageView(PageView):
    def _add_region_item(self, r: Region):
        if not r.fmt:
            r.fmt = getattr(self, "new_scope", "all")
        it = ScopeRegionItem(r, self._to_rect(r), self, None)
        self.scene().addItem(it)
        return it


class AreaWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Area Redactor")
        icon = RESOURCES / "icon.png"
        if icon.exists():
            self.setWindowIcon(QIcon(str(icon)))
        self.settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope, "AreaRedactor", "AreaRedactor")
        self.items = []
        self.boxes: list[ScopedBox] = []
        self._shown: dict[int, ScopedBox] = {}  # id(Region) -> box shown on the current page
        self.cur = -1
        self.page = 0
        self._doc = None
        self._doc_path = None
        self._img_ok = False
        self.runner = TaskRunner(self)
        self.runner.busyChanged.connect(self._on_busy)
        d = self.settings.value("dark", None)
        self.dark = system_prefers_dark(QApplication.instance()) if d is None else d in (True, "true")
        apply_theme(QApplication.instance(), self.dark)
        self._build()
        self.setAcceptDrops(True)
        self.resize(1300, 880)
        self._refresh()

    # ------------------------------------------------------------------ UI
    def _std(self, name):
        pm = getattr(QStyle.StandardPixmap, name, None)
        return self.style().standardIcon(pm) if pm is not None else QIcon()

    def _build(self):
        tb = QToolBar("Main")
        tb.setMovable(False)
        tb.setIconSize(QSize(20, 20))
        tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.addToolBar(tb)
        self.act_files = QAction(self._std("SP_FileIcon"), "Add Files", self)
        self.act_files.setShortcut(QKeySequence.StandardKey.Open)
        self.act_files.triggered.connect(self.add_files)
        self.act_folder = QAction(self._std("SP_DirOpenIcon"), "Add Folder", self)
        self.act_folder.triggered.connect(self.add_folder)
        self.act_clear = QAction(self._std("SP_DialogResetButton"), "Clear List", self)
        self.act_clear.triggered.connect(self.clear_all)
        for a in (self.act_files, self.act_folder, self.act_clear):
            tb.addAction(a)
        tb.addSeparator()
        self.btn_save = QPushButton(self._std("SP_DialogSaveButton"), "Save Redacted Files")
        self.btn_save.setProperty("primary", True)
        self.btn_save.clicked.connect(self.save)
        tb.addWidget(self.btn_save)
        sp = QWidget()
        sp.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        tb.addWidget(sp)
        self.act_dark = QAction(self._std("SP_DesktopIcon"), "Dark mode", self)
        self.act_dark.setCheckable(True)
        self.act_dark.setChecked(self.dark)
        self.act_dark.toggled.connect(self.set_dark)
        tb.addAction(self.act_dark)
        about = QAction(self._std("SP_MessageBoxInformation"), "About", self)
        about.triggered.connect(self.about)
        tb.addAction(about)

        # left: files
        left = QWidget()
        ll = QVBoxLayout(left)
        ll.setContentsMargins(4, 4, 4, 4)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["File", "Pages", "Status"])
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setAcceptDrops(False)
        h = self.tree.header()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        h.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        h.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.currentItemChanged.connect(self._on_select)
        ll.addWidget(self.tree, 1)
        self.lbl_count = QLabel()
        self.lbl_count.setProperty("muted", True)
        ll.addWidget(self.lbl_count)
        tip = QLabel("Drag & drop PDF, JPG, PNG or TIFF files or folders here.")
        tip.setWordWrap(True)
        tip.setProperty("muted", True)
        ll.addWidget(tip)
        left.setMinimumWidth(240)

        # centre: page + tools
        mid = QWidget()
        ml = QVBoxLayout(mid)
        ml.setContentsMargins(4, 4, 4, 4)
        r1 = QHBoxLayout()
        self.btn_prev = self._tool("Previous", "SP_ArrowLeft", self.prev_page)
        self.page_jump = PageJump()
        self.page_jump.jump.connect(self.go_to_page)
        self.btn_next = self._tool("Next", "SP_ArrowRight", self.next_page)
        for wdg in (self.btn_prev, self.page_jump, self.btn_next):
            r1.addWidget(wdg)
        r1.addStretch(1)
        r1.addWidget(self._tool("−", None, lambda: self.view.zoom_by(1 / 1.25)))
        self.lbl_zoom = QLabel("100%")
        self.lbl_zoom.setMinimumWidth(46)
        self.lbl_zoom.setAlignment(Qt.AlignmentFlag.AlignCenter)
        r1.addWidget(self.lbl_zoom)
        r1.addWidget(self._tool("+", None, lambda: self.view.zoom_by(1.25)))
        r1.addWidget(self._tool("Fit", None, lambda: self.view.fit()))
        ml.addLayout(r1)

        r2 = QHBoxLayout()
        self.btn_draw = self._tool("Draw boxes", "SP_FileDialogNewFolder", self._set_draw, checkable=True)
        self.btn_draw.setToolTip("Drag on the page to add a redaction box")
        self.btn_move = self._tool("Move / resize", "SP_ArrowUp", lambda on: self._set_draw(not on), checkable=True)
        self.btn_move.setToolTip("Click a box to select it, drag to move, drag an edge to resize, Delete to remove")
        self.btn_del = self._tool("Remove selected", "SP_TrashIcon", self._delete_selected)
        self.btn_clear_page = self._tool("Clear page", "SP_DialogDiscardButton", self._clear_page)
        self.btn_clear_page.setToolTip("Remove every box shown on this page")
        for wdg in (self.btn_draw, self.btn_move, self.btn_del, self.btn_clear_page):
            r2.addWidget(wdg)
        r2.addStretch(1)
        r2.addWidget(QLabel("Box applies to:"))
        self.cmb_scope = QComboBox()
        self.cmb_scope.setMinimumWidth(230)
        for k, v in SCOPES.items():
            self.cmb_scope.addItem(v.format(n=1), k)
        self.cmb_scope.setToolTip("Used for new boxes. If a box is selected, changing this changes that box.\n"
                                  "'All files' options are the same for every file in the batch.")
        self.cmb_scope.currentIndexChanged.connect(self._on_scope)
        r2.addWidget(self.cmb_scope)
        ml.addLayout(r2)

        self.view = AreaPageView("Add files, then drag on the page to mark the areas to black out.")
        self.view.new_scope = "all"
        self._select_after: list[ScopedBox] = []
        self.view.regionsEdited.connect(self._on_edited)
        self.view.scene().selectionChanged.connect(self._on_selection)
        self.view.zoomChanged.connect(lambda z: self.lbl_zoom.setText(f"{int(round(z * 100 * PREVIEW_DPI / 96))}%"))
        ml.addWidget(self.view, 1)
        legend = QLabel("<span style='color:#dc2626'>■</span> every page, all files &nbsp; "
                        "<span style='color:#ea580c'>■</span> one page number, all files &nbsp; "
                        "<span style='color:#0d9488'>■</span> last page, all files &nbsp; "
                        "<span style='color:#9333ea'>■</span> one page of one file &nbsp;·&nbsp; "
                        "a newly drawn box stays selected – change “Box applies to” to change it")
        legend.setWordWrap(True)
        legend.setProperty("muted", True)
        ml.addWidget(legend)

        # bottom options
        opts = QHBoxLayout()
        opts.addWidget(QLabel("Fill:"))
        self.cmb_color = QComboBox()
        self.cmb_color.addItems(["Black", "White"])
        opts.addWidget(self.cmb_color)
        self.chk_meta = QCheckBox("Remove document info (author, title…)")
        opts.addWidget(self.chk_meta)
        opts.addSpacing(16)
        opts.addWidget(QLabel("Save to:"))
        self.ed_out = QLineEdit()
        self.ed_out.setReadOnly(True)
        self.ed_out.setPlaceholderText("Choose a folder…")
        opts.addWidget(self.ed_out, 1)
        b = QToolButton()
        b.setIcon(self._std("SP_DirOpenIcon"))
        b.clicked.connect(self.choose_out)
        opts.addWidget(b)
        self.btn_open = QPushButton(self._std("SP_DirIcon"), "Open")
        self.btn_open.clicked.connect(self.open_out)
        opts.addWidget(self.btn_open)
        ml.addLayout(opts)

        sp = QSplitter(Qt.Orientation.Horizontal)
        sp.addWidget(left)
        sp.addWidget(mid)
        sp.setStretchFactor(1, 1)
        sp.setSizes([280, 1000])
        self.setCentralWidget(sp)

        sb = self.statusBar()
        self.lbl_status = QLabel("Ready.")
        self.progress = QProgressBar()
        self.progress.setFixedWidth(280)
        self.progress.setVisible(False)
        self.btn_cancel = QPushButton(self._std("SP_BrowserStop"), "Cancel")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self.runner.cancel)
        sb.addWidget(self.lbl_status, 1)
        sb.addPermanentWidget(self.progress)
        sb.addPermanentWidget(self.btn_cancel)
        for key, fn in ((Qt.Key.Key_PageDown, self.next_page), (Qt.Key.Key_PageUp, self.prev_page),
                        (Qt.Key.Key_Delete, self._delete_selected)):
            a = QAction(self)
            a.setShortcut(QKeySequence(key))
            a.triggered.connect(fn)
            self.addAction(a)
        a = QAction(self)
        a.setShortcut(QKeySequence("Ctrl+G"))
        a.triggered.connect(lambda: self.page_jump.focus())
        self.addAction(a)

        s = self.settings
        self.cmb_color.setCurrentIndex(1 if s.value("color", "black") == "white" else 0)
        self.chk_meta.setChecked(s.value("meta", "true") in (True, "true"))
        self.ed_out.setText(s.value("out", "") or "")
        self.btn_draw.setChecked(True)

    def _tool(self, text, icon, slot, checkable=False):
        b = QToolButton()
        b.setText(text)
        if icon:
            b.setIcon(self._std(icon))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        b.setCheckable(checkable)
        (b.toggled if checkable else b.clicked).connect(slot)
        return b

    # ------------------------------------------------------------------ files
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        self.add_paths([u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()])

    def add_files(self):
        exts = " ".join(f"*{x}" for x in sorted(SUPPORTED))
        files, _ = QFileDialog.getOpenFileNames(self, "Add documents", self.settings.value("in", ""),
                                                f"Documents ({exts})")
        if files:
            self.settings.setValue("in", str(Path(files[0]).parent))
            self.add_paths(files)

    def add_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Add a folder", self.settings.value("in", ""))
        if d:
            self.settings.setValue("in", d)
            self.add_paths([d])

    def add_paths(self, paths):
        if self.runner.busy:
            return
        known = {it.path.resolve() for it in self.items}
        new = [it for it in collect(paths) if it.path.resolve() not in known]
        if not new:
            self._status("No new PDF/JPG/PNG/TIFF files found.")
            return
        for it in new:
            try:
                with open_document(it.path) as d:
                    it.pages = d.page_count
            except Exception as ex:
                it.error, it.status = str(ex), "Cannot open"
            self.items.append(it)
            self.tree.addTopLevelItem(QTreeWidgetItem([it.path.name, str(it.pages or "–"), it.status]))
        if self.cur < 0:
            self.tree.setCurrentItem(self.tree.topLevelItem(0))
        self._refresh()
        self._status(f"Added {len(new)} file(s). Drag on the page to mark areas, then Save.")

    def clear_all(self):
        if self.runner.busy:
            return
        self._close_doc()
        self.items, self.boxes = [], []
        self.tree.clear()
        self.cur, self.page = -1, 0
        self._show()
        self._refresh()

    def _on_select(self, cur, _prev):
        i = self.tree.indexOfTopLevelItem(cur) if cur is not None else -1
        if i != self.cur:
            self.cur, self.page = i, 0
            self._show(fit=True)

    # ------------------------------------------------------------------ preview
    def _close_doc(self):
        if self._doc is not None:
            self._doc.close()
        self._doc, self._doc_path = None, None

    def _item(self):
        return self.items[self.cur] if 0 <= self.cur < len(self.items) else None

    def _show(self, fit: bool = False):
        it = self._item()
        self._shown = {}
        self._img_ok = False
        if it is None or it.error:
            self.view.set_page(None)
            self.page_jump.set_message("No document" if it is None else "Cannot open")
            self._refresh()
            return
        try:
            if self._doc_path != it.path:
                self._close_doc()
                self._doc, self._doc_path = open_document(it.path), it.path
            self.page = max(0, min(self.page, self._doc.page_count - 1))
            img = self._doc.render(self.page, PREVIEW_DPI).image
        except Exception as ex:
            self.view.set_page(None)
            self.page_jump.set_message("Cannot display")
            self._status(f"Cannot display: {ex}")
            return
        regs = []
        for b in boxes_for(self.boxes, it.path, self.page, it.pages):
            r = Region(b.box.x, b.box.y, b.box.w, b.box.h, method=scope_label(b.scope, b.page))
            r.fmt = b.scope
            self._shown[id(r)] = b
            regs.append(r)
        first = not self.view._has_page
        self.view.scene().blockSignals(True)
        self.view.set_page(numpy_to_qimage(img), regs, keep_view=not (fit or first))
        self.view.set_editable(True)
        self.view.set_draw_mode(self.btn_draw.isChecked())
        self._img_ok = True
        sel, self._select_after = self._select_after, []
        for item in self.view.scene().items():
            reg = getattr(item, "region", None)
            if reg is not None and self._shown.get(id(reg)) in sel:
                item.setSelected(True)
        self.view.scene().blockSignals(False)
        self._update_scope_labels()
        if fit or first:
            QTimer.singleShot(0, self.view.fit)
        self.page_jump.set_state(self.page, it.pages)
        self._refresh()

    def go_to_page(self, index: int):
        it = self._item()
        if it is None or not (0 <= index < it.pages) or index == self.page:
            return
        self.page = index
        self._show()

    def prev_page(self):
        if self._item() and self.page > 0:
            self.page -= 1
            self._show()

    def next_page(self):
        it = self._item()
        if it and self.page < it.pages - 1:
            self.page += 1
            self._show()

    # ------------------------------------------------------------------ boxes
    def _set_draw(self, on: bool):
        self.btn_draw.blockSignals(True)
        self.btn_move.blockSignals(True)
        self.btn_draw.setChecked(on)
        self.btn_move.setChecked(not on)
        self.btn_draw.blockSignals(False)
        self.btn_move.blockSignals(False)
        self.view.set_draw_mode(on)

    def _update_scope_labels(self):
        for i in range(self.cmb_scope.count()):
            key = self.cmb_scope.itemData(i)
            if key in SCOPES:
                self.cmb_scope.setItemText(i, SCOPES[key].format(n=self.page + 1))

    def _selected_boxes(self) -> list[ScopedBox]:
        out = []
        for item in self.view.scene().selectedItems():
            reg = getattr(item, "region", None)
            b = self._shown.get(id(reg)) if reg is not None else None
            if b is not None:
                out.append(b)
        return out

    def _on_selection(self):
        sel = self._selected_boxes()
        if not sel:
            return
        i = self.cmb_scope.findData(sel[0].scope)
        if i >= 0:
            self.cmb_scope.blockSignals(True)
            self.cmb_scope.setCurrentIndex(i)
            self.cmb_scope.blockSignals(False)
            self.view.new_scope = sel[0].scope

    def _assign_scope(self, b: ScopedBox, scope: str, it) -> None:
        b.scope = scope
        b.file = it.path if scope in ("here", "file") else None
        b.page = self.page if scope in ("page", "here") else None

    def _on_scope(self, *_):
        scope = self.cmb_scope.currentData()
        self.view.new_scope = scope
        it = self._item()
        sel = self._selected_boxes()
        if it is None or not sel:
            return
        for b in sel:  # change the selected box(es) too
            self._assign_scope(b, scope, it)
        self._select_after = sel
        self._show()
        self._status(f"{len(sel)} box(es) now apply to: {self.cmb_scope.currentText()}")

    def _on_edited(self):
        it = self._item()
        if it is None:
            return
        current = self.view.regions()
        cur_ids = {id(r) for r in current}
        for rid, b in list(self._shown.items()):  # removed boxes
            if rid not in cur_ids and b in self.boxes:
                self.boxes.remove(b)
        new = []
        for r in current:
            b = self._shown.get(id(r))
            nb = Box(max(0.0, r.x), max(0.0, r.y), min(1.0, r.w), min(1.0, r.h))
            if b is None:  # newly drawn: uses the current "Box applies to" choice
                b = ScopedBox(nb, "all")
                self._assign_scope(b, self.cmb_scope.currentData(), it)
                self.boxes.append(b)
                new.append(b)
            else:  # moved / resized
                b.box = nb
        self._select_after = new or self._selected_boxes()
        self._show()
        if new:
            self._status(f"Box added – applies to: {self.cmb_scope.currentText()}. "
                         "Change “Box applies to” now to change it.")

    def _delete_selected(self):
        if not self.view.delete_selected():
            self._status("Switch to 'Move / resize', click a box, then press Delete.")

    def _clear_page(self):
        it = self._item()
        if it is None:
            return
        shown = list(self._shown.values())
        if any(b.scope != "here" for b in shown):
            r = QMessageBox.question(self, "Clear boxes", "Some boxes on this page also apply to other pages or "
                                     "files. Remove them everywhere?")
            if r != QMessageBox.StandardButton.Yes:
                return
        for b in shown:
            if b in self.boxes:
                self.boxes.remove(b)
        self._show()

    # ------------------------------------------------------------------ save
    def choose_out(self) -> bool:
        d = QFileDialog.getExistingDirectory(self, "Save redacted files to", self.ed_out.text() or str(Path.home()))
        if d:
            self.ed_out.setText(d)
            self.settings.setValue("out", d)
            self._refresh()
            return True
        return False

    def open_out(self):
        if self.ed_out.text():
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.ed_out.text()))

    def save(self):
        if not self.items:
            return
        if not self.boxes:
            QMessageBox.information(self, "No boxes", "Drag on a page to mark at least one area first.")
            return
        if not self.ed_out.text() and not self.choose_out():
            return
        out = Path(self.ed_out.text())
        color = "white" if self.cmb_color.currentIndex() == 1 else "black"
        meta = self.chk_meta.isChecked()
        self.settings.setValue("color", color)
        self.settings.setValue("meta", meta)
        items = [it for it in self.items if not it.error]
        boxes = list(self.boxes)

        def task(w):
            res = save_batch(items, boxes, out, color, meta, is_cancelled=w.is_cancelled,
                             progress=lambda d, t, m: w.progress.emit(d, t, m))
            return {"result": res}

        self.progress.setRange(0, 0)
        self.progress.setVisible(True)
        self.btn_cancel.setVisible(True)
        self.runner.start(task, self._on_progress, lambda i: None, self._on_done, self._on_failed)

    @Slot(int, int, str)
    def _on_progress(self, d, t, m):
        self.progress.setRange(0, t)
        self.progress.setValue(d)
        self._status(m)

    @Slot(object)
    def _on_done(self, r):
        res = r.get("result") if isinstance(r, dict) else None
        for i, it in enumerate(self.items):
            row = self.tree.topLevelItem(i)
            if row is not None:
                row.setText(2, it.status)
        if res is None:
            self._status("Cancelled.")
            return
        if res.cancelled:
            self._status("Cancelled – files already finished were kept.")
            return
        rate = res.pages / res.seconds if res.seconds > 0 else 0
        self._status(f"Saved {res.saved} file(s), {res.pages_redacted} page(s) redacted in {res.seconds:.1f} s "
                     f"({rate:.0f} pages/s).")
        msg = f"Saved {res.saved} redacted file(s) in {res.seconds:.1f} seconds."
        if res.flattened:
            msg += (f"\n{res.flattened} page(s) had text or drawings under a box and were converted to an image "
                    "so nothing can be recovered.")
        if res.skipped:
            msg += f"\n{len(res.skipped)} file(s) had no boxes and were skipped."
        if res.failed:
            msg += "\n\nCould not process:\n" + "\n".join(f"• {n}: {e}" for n, e in res.failed[:10])
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning if res.failed else QMessageBox.Icon.Information)
        box.setWindowTitle("Done")
        box.setText(msg)
        ob = box.addButton("Open folder", QMessageBox.ButtonRole.ActionRole)
        box.addButton(QMessageBox.StandardButton.Ok)
        self._last_summary = msg
        if not getattr(self, "_quiet", False):
            box.exec()
            if box.clickedButton() is ob:
                self.open_out()

    @Slot(str)
    def _on_failed(self, tb):
        QMessageBox.critical(self, "Error", tb.strip().splitlines()[-1])

    @Slot(bool)
    def _on_busy(self, busy):
        if not busy:
            self.progress.setVisible(False)
            self.btn_cancel.setVisible(False)
        self._refresh()

    # ------------------------------------------------------------------ misc
    def _refresh(self):
        busy = self.runner.busy
        has = bool(self.items)
        self.btn_save.setEnabled(has and not busy)
        for a in (self.act_files, self.act_folder):
            a.setEnabled(not busy)
        self.act_clear.setEnabled(has and not busy)
        it = self._item()
        self.btn_prev.setEnabled(bool(it) and self.page > 0)
        self.btn_next.setEnabled(bool(it) and self.page < (it.pages if it else 0) - 1)
        for w in (self.btn_draw, self.btn_move, self.btn_del, self.btn_clear_page, self.cmb_scope):
            w.setEnabled(self._img_ok and not busy)
        self.view.set_editable(self._img_ok and not busy)
        self.btn_open.setEnabled(bool(self.ed_out.text()))
        pages = sum(i.pages for i in self.items)
        self.lbl_count.setText(f"{len(self.items)} file(s) · {pages} page(s) · {len(self.boxes)} box(es)")

    def _status(self, t):
        self.lbl_status.setText(t)

    def set_dark(self, on):
        self.dark = on
        self.settings.setValue("dark", on)
        apply_theme(QApplication.instance(), on)

    def about(self):
        QMessageBox.about(self, "About Area Redactor",
                          f"<b>Area Redactor {__version__}</b><br><br>Mark areas once, black them out on every "
                          "page and file. Scanned pages are edited in place (fast, original quality); pages with "
                          "text or drawings under a box are converted to an image so nothing can be recovered."
                          "<br><br>Everything runs on this computer.")

    def closeEvent(self, e):
        if self.runner.busy:
            if QMessageBox.question(self, "Saving", "Saving is in progress. Cancel and quit?") \
                    != QMessageBox.StandardButton.Yes:
                e.ignore()
                return
            self.runner.wait(15000)
        self._close_doc()
        e.accept()
