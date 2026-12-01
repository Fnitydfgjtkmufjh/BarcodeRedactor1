"""Batch processing with a profile: reuses Barcode Redactor's page-by-page pipeline
(lazy rendering, permanent pixel redaction, image-only PDF output, CSV report)."""
from __future__ import annotations

from typing import Callable

from barcode_redactor.core.documents import RenderedPage
from barcode_redactor.core.models import DocumentEntry, PageResult, Region
from barcode_redactor.core.processing import Engine, Options

from .profile import Profile
from .rules import RuleEngine


class ProfileEngine(Engine):
    def __init__(self, profile: Profile, options: Options, is_cancelled: Callable[[], bool] = lambda: False):
        options.redaction_color = profile.redaction_color
        options.padding_mm = profile.padding_mm
        super().__init__(options, is_cancelled)
        self.profile = profile
        self.rules = RuleEngine(profile)
        self._page_count = 1

    def detect_rendered(self, page: PageResult, rp: RenderedPage) -> PageResult:
        if page.edited:
            return page
        res = self.rules.analyze(rp.image, rp.dpi, page.index, self._page_count)
        H, W = rp.image.shape[:2]
        page.regions = [Region.from_polygon(h.polygon, W, H, method=h.rule, kind=h.kind,
                                            confidence=h.confidence) for h in res.hits]
        page.suspects = []
        reasons = list(dict.fromkeys(res.flags))
        if any(r.confidence < self.options.low_confidence for r in page.regions):
            reasons.append("Low-confidence match")
        page.review_reasons = list(dict.fromkeys(reasons))
        page.detected, page.reviewed, page.error = True, False, ""
        page.decoder_used = res.ocr_used
        return page

    def detect_entry(self, entry: DocumentEntry, force: bool = False, on_page=None) -> None:
        if not entry.page_count:
            from barcode_redactor.core.documents import open_document

            with open_document(entry.path) as d:
                entry.page_count = d.page_count
        self._page_count = entry.page_count
        super().detect_entry(entry, force=force, on_page=on_page)
        self._flag_empty(entry)

    def save_entry(self, entry: DocumentEntry, out_dir, on_page=None):
        self._page_count = max(1, entry.page_count)
        out = super().save_entry(entry, out_dir, on_page=on_page)
        self._flag_empty(entry)
        return out

    def _flag_empty(self, entry: DocumentEntry) -> None:
        if not self.profile.flag_documents_without_redactions or entry.page_count == 0:
            return
        if entry.barcode_count == 0 and 0 in entry.pages and not entry.pages[0].edited:
            p0 = entry.pages[0]
            msg = "Nothing matched the profile anywhere in this document - check it"
            if msg not in p0.review_reasons:
                p0.review_reasons.append(msg)
