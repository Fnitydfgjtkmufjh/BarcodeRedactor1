"""'Page [ n ] of N' control: type a page number and press Enter to jump there (Ctrl+G)."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QAbstractSpinBox, QHBoxLayout, QLabel, QSpinBox, QWidget


class PageJump(QWidget):
    jump = Signal(int)  # 0-based page index

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self.lbl_page = QLabel("Page")
        self.spin = QSpinBox()
        self.spin.setRange(1, 1)
        self.spin.setKeyboardTracking(False)  # jump on Enter / arrows, not on every keystroke
        self.spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setMinimumWidth(56)
        self.spin.setToolTip("Type a page number and press Enter (Ctrl+G)")
        self.spin.valueChanged.connect(lambda v: self.jump.emit(v - 1))
        self.lbl_of = QLabel("of –")
        self.lbl_msg = QLabel("No document")
        for w in (self.lbl_page, self.spin, self.lbl_of, self.lbl_msg):
            lay.addWidget(w)
        self.set_message("No document")

    def set_state(self, index: int, count: int):
        self.spin.blockSignals(True)
        self.spin.setRange(1, max(1, count))
        self.spin.setValue(index + 1)
        self.spin.blockSignals(False)
        self.lbl_of.setText(f"of {count}")
        for w in (self.lbl_page, self.spin, self.lbl_of):
            w.setVisible(True)
        self.lbl_msg.setVisible(False)
        self.spin.setEnabled(count > 1)

    def set_message(self, text: str):
        for w in (self.lbl_page, self.spin, self.lbl_of):
            w.setVisible(False)
        self.lbl_msg.setText(text)
        self.lbl_msg.setVisible(True)

    def focus(self):
        if self.spin.isVisible() and self.spin.isEnabled():
            self.spin.setFocus()
            self.spin.selectAll()

    def text(self) -> str:  # for tests / status
        return self.lbl_msg.text() if self.lbl_msg.isVisible() else f"Page {self.spin.value()} {self.lbl_of.text()}"
