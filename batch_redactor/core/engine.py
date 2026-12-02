"""Batch processing with a profile.

Speed:
* pages are analysed in parallel (one Tesseract OCR process per CPU core);
* saving uses Area Redactor's in-place engine: scanned pages only have the pixels inside the boxes
  rewritten (no re-rendering), pages without boxes are copied untouched.
"""
from __future__ import annotations

import os
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Callable

from barcode_redactor.core.documents import DocumentError, RenderedPage, open_document
from barcode_redactor.core.models import DocumentEntry, PageResult, Region
from barcode_redactor.core.processing import Cancelled, Engine, Options

from .profile import Profile
from .rules import RuleEngine


def default_workers() -> int:
    return max(1, min(8, (os.cpu_count() or 2) - 1))


class ProfileEngine(Engine):
    def __init__(self, profile: Profile, options: Options, is_cancelled: Callable[[], bool] = lambda: False,
                 workers: int | None = None):
        options.redaction_color = profile.redaction_color
        options.padding_mm = 0.0  # the margin is added to the boxes themselves (preview == saved file)
        super().__init__(options, is_cancelled)
        self.profile = profile
        self.rules = RuleEngine(profile)
        self.workers = workers or default_workers()
        self._page_count = 1

    # ------------------------------------------------------------------ detection
    def _analyse(self, page: PageResult, rp: RenderedPage, page_count: int) -> PageResult:
        if page.edited:
            return page
        res = self.rules.analyze(rp.image, rp.dpi, page.index, page_count)
        H, W = rp.image.shape[:2]
        pad = self.profile.padding_mm / 25.4 * rp.dpi
        regions = []
        for h in res.hits:
            r = Region.from_polygon(h.polygon, W, H, method=h.rule, kind=h.kind, confidence=h.confidence)
            x0, y0 = max(0.0, r.x - pad / W), max(0.0, r.y - pad / H)
            x1, y1 = min(1.0, r.x + r.w + pad / W), min(1.0, r.y + r.h + pad / H)
            r.set_rect(x0, y0, x1 - x0, y1 - y0)  # axis-aligned: the preview shows exactly what is saved
            regions.append(r)
        page.regions = regions
        page.suspects = []
        reasons = list(dict.fromkeys(res.flags))
        if any(r.confidence < self.options.low_confidence for r in regions):
            reasons.append("Low-confidence match")
        page.review_reasons = list(dict.fromkeys(reasons))
        page.detected, page.reviewed, page.error = True, False, ""
        page.decoder_used = res.ocr_used
        return page

    def detect_rendered(self, page: PageResult, rp: RenderedPage) -> PageResult:
        return self._analyse(page, rp, self._page_count)

    def detect_entry(self, entry: DocumentEntry, force: bool = False, on_page=None) -> None:
        try:
            doc = open_document(entry.path)
        except DocumentError as e:
            entry.error, entry.status = str(e), "Error"
            raise
        with doc:
            n = entry.page_count = doc.page_count
            self._page_count = n
            todo = []
            for i in range(n):
                p = entry.page(i)
                if p.edited or (p.detected and not force):
                    if on_page:
                        on_page(entry, i)
                else:
                    todo.append(i)
            pending: dict = {}
            with ThreadPoolExecutor(max_workers=self.workers) as ex:
                it = iter(todo)
                exhausted = False
                while pending or not exhausted:
                    # keep a few pages in flight (memory stays bounded for huge files)
                    while not exhausted and len(pending) < self.workers * 2:
                        i = next(it, None)
                        if i is None:
                            exhausted = True
                            break
                        if self.is_cancelled():
                            raise Cancelled()
                        page = entry.page(i)
                        try:
                            rp = doc.render(i, min(doc.native_dpi(i), self.options.max_detect_dpi))
                        except Exception as e:
                            page.error, page.detected = f"{type(e).__name__}: {e}", True
                            page.regions, page.review_reasons = [], ["Processing error"]
                            if on_page:
                                on_page(entry, i)
                            continue
                        pending[ex.submit(self._analyse, page, rp, n)] = i
                    if not pending:
                        continue
                    done, _ = wait(list(pending), return_when=FIRST_COMPLETED)
                    for fut in done:
                        i = pending.pop(fut)
                        try:
                            fut.result()
                        except Exception as e:  # one page never stops the document
                            p = entry.page(i)
                            p.error, p.detected = f"{type(e).__name__}: {e}", True
                            p.regions, p.review_reasons = [], ["Processing error"]
                        if on_page:
                            on_page(entry, i)
                    if self.is_cancelled():
                        for f in pending:
                            f.cancel()
                        raise Cancelled()
        entry.error = ""
        entry.status = "Review" if entry.pages_needing_review else "Detected"
        self._flag_empty(entry)

    # ------------------------------------------------------------------ saving (fast, in place)
    def save_entry(self, entry: DocumentEntry, out_dir, on_page=None):
        from area_redactor.core.redact import Box, redact_file

        ticked: set[int] = set()

        def tick(e, i):
            ticked.add(i)
            if on_page:
                on_page(e, i)

        self.detect_entry(entry, on_page=lambda e, i: None if entry.page(i).detected and i in ticked else tick(e, i))
        out = self.output_path_for(entry, Path(out_dir))

        def boxes(i, n):
            return [Box(r.x, r.y, r.w, r.h) for r in entry.page(i).regions if r.w > 0 and r.h > 0]

        def save_tick(i, n):
            if i not in ticked and on_page:
                on_page(entry, i)

        redact_file(entry.path, out, boxes, color=self.profile.redaction_color, strip_metadata=True,
                    is_cancelled=self.is_cancelled, on_page=save_tick)
        entry.output_path = out
        entry.status = "Saved (review)" if entry.pages_needing_review else "Saved"
        return out

    def _flag_empty(self, entry: DocumentEntry) -> None:
        if not self.profile.flag_documents_without_redactions or entry.page_count == 0:
            return
        if entry.barcode_count == 0 and 0 in entry.pages and not entry.pages[0].edited:
            p0 = entry.pages[0]
            msg = "Nothing matched the profile anywhere in this document - check it"
            if msg not in p0.review_reasons:
                p0.review_reasons.append(msg)
