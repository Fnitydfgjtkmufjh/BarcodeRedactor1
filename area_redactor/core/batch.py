"""Boxes with a scope (all files / one file / one page) and a parallel, cancellable batch save."""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .redact import SUPPORTED, Box, Cancelled, output_path, redact_file

SCOPES = {"all": "All pages of all files", "file": "All pages of this file", "page": "This page only"}


@dataclass
class ScopedBox:
    box: Box
    scope: str  # all | file | page
    file: Path | None = None
    page: int | None = None


@dataclass
class FileItem:
    path: Path
    base_dir: Path | None = None
    pages: int = 0
    error: str = ""
    output: Path | None = None
    status: str = ""


@dataclass
class BatchResult:
    saved: int = 0
    skipped: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    pages: int = 0
    pages_redacted: int = 0
    flattened: int = 0
    seconds: float = 0.0
    cancelled: bool = False


def boxes_for(boxes: list[ScopedBox], file: Path, page: int) -> list[ScopedBox]:
    return [b for b in boxes if b.scope == "all" or (b.scope == "file" and b.file == file)
            or (b.scope == "page" and b.file == file and b.page == page)]


def collect(paths) -> list[FileItem]:
    seen, out = set(), []
    for p in paths:
        p = Path(p)
        cands = [(f, p) for f in sorted(p.rglob("*"))] if p.is_dir() else [(p, None)]
        for f, base in cands:
            if f.is_file() and f.suffix.lower() in SUPPORTED and "_redacted" not in f.stem:
                r = f.resolve()
                if r not in seen:
                    seen.add(r)
                    out.append(FileItem(f, base))
    return out


def save_batch(items: list[FileItem], boxes: list[ScopedBox], out_dir: Path, color: str = "black",
               strip_metadata: bool = True, is_cancelled: Callable[[], bool] = lambda: False,
               progress: Callable[[int, int, str], None] | None = None, workers: int | None = None) -> BatchResult:
    t0 = time.time()
    res = BatchResult()
    todo = []
    for it in items:
        has_any = any(b.scope == "all" for b in boxes) or any(b.file == it.path for b in boxes)
        if not has_any:
            res.skipped.append(it.path.name)
            it.status = "No boxes – skipped"
        else:
            todo.append(it)
    total = max(1, sum(max(1, it.pages) for it in todo))
    done = [0]
    lock = threading.Lock()

    def one(it: FileItem):
        def per_page(i, n):
            return [b.box for b in boxes_for(boxes, it.path, i)]

        def tick(i, n):
            with lock:
                done[0] += 1
                d = done[0]
            if progress:
                progress(min(d, total), total, f"Saving {it.path.name} – page {i + 1}/{n}")

        dst = output_path(it.path, out_dir, it.base_dir)
        st = redact_file(it.path, dst, per_page, color, strip_metadata, is_cancelled=is_cancelled, on_page=tick)
        return it, dst, st

    workers = workers or max(1, min(4, os.cpu_count() or 1))
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(one, it) for it in todo]
        for f in as_completed(futs):
            try:
                it, dst, st = f.result()
                it.output, it.status = dst, "Saved"
                res.saved += 1
                res.pages += st.pages
                res.pages_redacted += st.pages_redacted
                res.flattened += st.flattened_pages
            except Cancelled:
                res.cancelled = True
            except Exception as e:  # one bad file never stops the batch
                bad = next((it for it, ff in zip(todo, futs) if ff is f), None)
                name = bad.path.name if bad else "?"
                if bad:
                    bad.status, bad.error = "Error", f"{type(e).__name__}: {e}"
                res.failed.append((name, f"{type(e).__name__}: {e}"))
    res.seconds = time.time() - t0
    return res
