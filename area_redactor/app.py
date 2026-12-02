"""Area Redactor entry point: GUI by default; --self-test and --cli for automation."""
from __future__ import annotations

import argparse
import logging
import sys

from barcode_redactor.app import _fix_std_streams


def run_gui() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import __app_name__
    from .gui.main_window import AreaWindow

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    win = AreaWindow()

    def excepthook(etype, value, tb):
        import traceback

        logging.getLogger("area_redactor").error("".join(traceback.format_exception(etype, value, tb)))
        QMessageBox.critical(win, "Unexpected error", f"{etype.__name__}: {value}")

    sys.excepthook = excepthook
    win.show()
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        win.add_paths(args)
    return app.exec()


def run_cli(argv: list[str]) -> int:
    from pathlib import Path

    from .core.batch import ScopedBox, collect, save_batch
    from .core.redact import Box

    p = argparse.ArgumentParser(prog="AreaRedactor --cli",
                                description="Black out the same areas on every page of every file.")
    p.add_argument("inputs", nargs="+")
    p.add_argument("--box", action="append", required=True,
                   help="x,y,w,h as fractions of the page (0-1) measured from the top-left; repeatable")
    p.add_argument("--out", required=True)
    p.add_argument("--white", action="store_true")
    p.add_argument("--keep-metadata", action="store_true")
    a = p.parse_args(argv)
    boxes = [ScopedBox(Box(*[float(v) for v in s.split(",")]), "all") for s in a.box]
    items = collect(a.inputs)
    res = save_batch(items, boxes, Path(a.out), "white" if a.white else "black", not a.keep_metadata)
    print(f"Saved {res.saved} file(s), {res.pages_redacted} page(s) in {res.seconds:.1f}s; "
          f"{res.flattened} page(s) converted to image; failed: {res.failed}")
    return 0 if not res.failed else 1


def main(argv: list[str] | None = None) -> int:
    _fix_std_streams()
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.WARNING)
    if "--version" in argv:
        from . import __version__

        print(__version__)
        return 0
    if "--self-test" in argv:
        from .selftest import run_self_test

        return run_self_test(argv[argv.index("--out") + 1] if "--out" in argv else None)
    if argv and argv[0] == "--cli":
        return run_cli(argv[1:])
    return run_gui()
