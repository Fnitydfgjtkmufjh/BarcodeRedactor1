"""Batch Redactor entry point: GUI by default; --self-test and --cli for automation."""
from __future__ import annotations

import argparse
import logging
import sys

from barcode_redactor.app import _fix_std_streams


def run_gui() -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QMessageBox

    from . import __app_name__
    from .gui.main_window import BatchWindow

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    app.setOrganizationName("BatchRedactor")
    win = BatchWindow()

    def excepthook(etype, value, tb):
        import traceback

        logging.getLogger("batch_redactor").error("".join(traceback.format_exception(etype, value, tb)))
        QMessageBox.critical(win, "Unexpected error", f"{etype.__name__}: {value}")

    sys.excepthook = excepthook
    win.show()
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    if args:
        win.add_paths(args)
    return app.exec()


def run_cli(argv: list[str]) -> int:
    from pathlib import Path

    from barcode_redactor.core.models import DocumentEntry
    from barcode_redactor.core.processing import Options, collect_files, write_report

    from .core.engine import ProfileEngine
    from .core.profile import Profile, list_profiles

    p = argparse.ArgumentParser(prog="BatchRedactor --cli")
    p.add_argument("inputs", nargs="+")
    p.add_argument("--profile", required=True, help="profile name or path to a profile .json")
    p.add_argument("--out", required=True)
    a = p.parse_args(argv)
    pp = Path(a.profile)
    if not pp.is_file():
        match = [q for q in list_profiles() if Profile.load(q).name == a.profile]
        if not match:
            print(f"Profile not found: {a.profile}", file=sys.stderr)
            return 2
        pp = match[0]
    prof = Profile.load(pp)
    eng = ProfileEngine(prof, Options())
    out = Path(a.out)
    entries = [DocumentEntry(f, base) for f, base in collect_files(a.inputs)]
    for e in entries:
        try:
            dst = eng.save_entry(e, out)
            print(f"{e.path} -> {dst}  ({e.barcode_count} regions, {e.pages_needing_review} page(s) to review)")
        except Exception as ex:
            e.error = e.error or str(ex)
            print(f"{e.path}: ERROR {e.error}", file=sys.stderr)
    rep = write_report(entries, out / "redaction_report.csv", "Regions redacted", "Matched rules")
    print(f"Report: {rep}")
    return 0 if all(not e.error for e in entries) else 1


def main(argv: list[str] | None = None) -> int:
    _fix_std_streams()
    argv = sys.argv[1:] if argv is None else argv
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    if "--version" in argv:
        from . import __version__

        print(__version__)
        return 0
    if "--self-test" in argv:
        from .selftest import run_self_test

        out = argv[argv.index("--out") + 1] if "--out" in argv else None
        return run_self_test(out)
    if argv and argv[0] == "--cli":
        return run_cli(argv[1:])
    return run_gui()
