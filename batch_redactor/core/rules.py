"""Rule engine: turns a page image + its OCR words into redaction boxes for a profile."""
from __future__ import annotations

import base64
import math
import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher

import cv2
import numpy as np

from barcode_redactor.core.detector import BarcodeDetector, DetectorConfig

from .ocr import OcrError, Word, estimate_skew, flatten_background, ocr_words
from .profile import PATTERN_PRESETS, Profile, Rule

TEXT_RULES = {"label_value", "words", "pattern", "signature"}
STOP = {"the", "of", "a", "an", "s", "by", "for", "to"}
FIELD_KEYS = {"signature", "sign", "signed", "initials", "initial", "thumb", "date", "name", "time"}


# --------------------------------------------------------------------------- data
@dataclass
class Box:
    x0: float
    y0: float
    x1: float
    y1: float

    def union(self, o: "Box") -> "Box":
        return Box(min(self.x0, o.x0), min(self.y0, o.y0), max(self.x1, o.x1), max(self.y1, o.y1))

    def pad(self, p: float) -> "Box":
        return Box(self.x0 - p, self.y0 - p, self.x1 + p, self.y1 + p)

    @property
    def h(self) -> float:
        return self.y1 - self.y0

    def poly(self) -> np.ndarray:
        return np.array([[self.x0, self.y0], [self.x1, self.y0], [self.x1, self.y1], [self.x0, self.y1]], np.float32)


@dataclass
class Hit:
    polygon: np.ndarray
    rule: str
    confidence: float = 1.0
    kind: str = "text"


@dataclass
class PageAnalysis:
    hits: list[Hit] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    ocr_used: bool = False
    mean_conf: float = 0.0


# --------------------------------------------------------------------------- text helpers
def _tok(t: str) -> str:
    t = t.lower().replace("’", "'").replace("`", "'")
    t = re.sub(r"'s\b", "", t)
    return re.sub(r"[^0-9a-zऀ-෿]+", "", t)


def phrase_tokens(s: str, drop_stop: bool = True) -> list[str]:
    toks = [_tok(w) for w in re.split(r"[\s/]+", s)]
    return [t for t in toks if t and (not drop_stop or t not in STOP)]


def _split_glued(words: list[Word]) -> list[Word]:
    """'Name:Asha' -> 'Name:' + 'Asha' and ':54Y' -> ':' + '54Y' (proportional boxes)."""
    out: list[Word] = []
    for w in words:
        m = re.match(r"^([A-Za-z][A-Za-z.'’/ ]*:)(.+)$", w.text) or re.match(r"^(:)(.+)$", w.text)
        if not m:
            out.append(w)
            continue
        a, b = m.group(1), m.group(2)
        frac = len(a) / max(1, len(w.text))
        xm = w.x0 + (w.x1 - w.x0) * frac
        out.append(Word(a, w.conf, w.x0, w.y0, xm, w.y1, w.line))
        out.append(Word(b, w.conf, xm, w.y0, w.x1, w.y1, w.line))
    return out


def group_lines(words: list[Word]) -> list[list[Word]]:
    lines: dict[tuple, list[Word]] = {}
    for w in words:
        lines.setdefault(w.line, []).append(w)
    return [sorted(v, key=lambda w: w.x0) for v in lines.values()]


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, a, b).ratio()


def _bigrams(s: str) -> frozenset:
    return frozenset(s[i:i + 2] for i in range(len(s) - 1))


def _sim_min(a: str, b: str, thr: float) -> float:
    """Similarity, or 0 as soon as cheap upper bounds show it cannot reach ``thr``."""
    la, lb = len(a), len(b)
    if not la or not lb or 2.0 * min(la, lb) / (la + lb) < thr:
        return 0.0
    ba, bb = _bigrams(a), _bigrams(b)
    if ba and bb and 2.0 * len(ba & bb) / (len(ba) + len(bb)) < thr - 0.45:
        return 0.0  # hardly any letter pairs in common: cannot be a near-match
    sm = SequenceMatcher(None, a, b, autojunk=False)
    if sm.real_quick_ratio() < thr or sm.quick_ratio() < thr:
        return 0.0
    return sm.ratio()


@dataclass
class LabelMatch:
    line: list[Word]
    i0: int
    i1: int  # exclusive
    score: float

    @property
    def box(self) -> Box:
        """Label box; the vertical extent is the median of its words so that one word merged with
        nearby handwriting by the OCR cannot make the label look several lines tall."""
        ws = self.line[self.i0:self.i1]
        return Box(min(w.x0 for w in ws), float(np.median([w.y0 for w in ws])),
                   max(w.x1 for w in ws), float(np.median([w.y1 for w in ws])))


def find_phrase(lines: list[list[Word]], phrase: str, fuzzy: bool = True, drop_stop: bool = True,
                min_ratio: float = 0.84, line_toks: list[list[str]] | None = None) -> list[LabelMatch]:
    target = phrase_tokens(phrase, drop_stop)
    if not target:
        return []
    tgt = " ".join(target)
    n = len(target)
    exact_only = len(tgt.replace(" ", "")) <= 4 or not fuzzy
    found: list[LabelMatch] = []
    for li, line in enumerate(lines):
        toks = line_toks[li] if line_toks is not None else [_tok(w.text) for w in line]
        idx = [i for i, t in enumerate(toks) if t and (not drop_stop or t not in STOP)]
        best_for_start: list[LabelMatch] = []
        for si in range(len(idx)):
            for k in (n, n - 1, n + 1):
                if k < 1 or si + k > len(idx):
                    continue
                # dropping a word is only tolerated for long labels ("hospital" must not match "Hospital ID")
                # - except when the OCR glued the label's words together ("PatientName")
                if k == n - 1 and n < 3:
                    j = idx[si:si + k]
                    glued = "".join(toks[i] for i in j)
                    if not exact_only and _sim_min(glued, tgt.replace(" ", ""), 0.92) >= 0.92:
                        best_for_start.append(LabelMatch(line, j[0], j[-1] + 1, 0.9))
                    continue
                ids = idx[si:si + k]
                # a label never continues past its ':' (that is where the value starts)
                if any(line[j].text.rstrip().endswith(":") for j in ids[:-1]):
                    continue
                win = [toks[j] for j in ids]
                cand = " ".join(win)
                if exact_only:
                    score = 1.0 if cand == tgt else 0.0
                else:
                    score = 1.0 if sorted(win) == sorted(target) else _sim_min(cand, tgt, min_ratio)
                    # the label's last word must really be there ('participant bncan' is not 'participant name')
                    if score < 1.0 and _sim(win[-1], target[-1]) < 0.75 and _sim(win[0], target[0]) < 0.75:
                        score = 0.0
                    elif score < 1.0 and _sim(win[-1], target[-1]) < 0.6:
                        score = 0.0
                if score >= (1.0 if exact_only else min_ratio):
                    best_for_start.append(LabelMatch(line, idx[si], idx[si + k - 1] + 1, score))
        # labels ending in a small word ('Referred by'): include it in the label, not the value
        raw_last = phrase.strip().split()[-1].lower().rstrip(":") if phrase.strip() else ""
        if raw_last in STOP:
            for mm in best_for_start:
                if mm.i1 < len(line) and line[mm.i1].text.lower().rstrip(":") == raw_last:
                    mm.i1 += 1
        # keep the best, non-overlapping matches
        best_for_start.sort(key=lambda m: (-m.score, -(m.i1 - m.i0)))
        taken: list[LabelMatch] = []
        for m in best_for_start:
            if all(m.i1 <= t.i0 or m.i0 >= t.i1 for t in taken):
                taken.append(m)
        found += taken
    return found


def _is_label_end(m: LabelMatch) -> bool:
    """Reject 'Name' inside 'Name of Investigator' (unless the label itself ends with ':')."""
    if m.line[m.i1 - 1].text.rstrip().endswith(":"):
        return True
    for w in m.line[m.i1:m.i1 + 2]:
        t = w.text.strip().lower()
        if not _tok(t):
            continue
        return t not in {"of", "the", "and", "or", "&"}
    return True


def _context_tokens(m: LabelMatch, ppmm: float) -> list[str]:
    """Words of the label plus close neighbours (stops at the next field label)."""
    line = m.line
    toks = [_tok(w.text) for w in line[m.i0:m.i1]]
    last = line[m.i1 - 1]
    for w in line[m.i1:m.i1 + 3]:
        if w.x0 - last.x1 > 25 * ppmm:
            break
        t = _tok(w.text)
        if t in FIELD_KEYS:
            break
        toks.append(t)
        if w.text.rstrip().endswith(":"):
            break
    first = line[m.i0]
    for w in reversed(line[max(0, m.i0 - 2):m.i0]):
        if first.x0 - w.x1 > 20 * ppmm or w.text.rstrip().endswith(":"):
            break
        toks.insert(0, _tok(w.text))
    return [t for t in toks if t]


def _excluded(m: LabelMatch, exclude: list[str], ppmm: float) -> bool:
    if not exclude:
        return False
    ctx = _context_tokens(m, ppmm)
    joined = " " + " ".join(ctx) + " "
    for e in exclude:
        et = phrase_tokens(e, drop_stop=False)
        if not et:
            continue
        if len(et) > 1:
            if " " + " ".join(et) + " " in joined:
                return True
            continue
        e0 = et[0]
        for t in ctx:
            if t == e0 or (len(e0) >= 5 and _sim(t, e0) >= 0.85) or (len(e0) >= 4 and t.startswith(e0)):
                return True
    return False


# --------------------------------------------------------------------------- page context
class PageContext:
    def __init__(self, image: np.ndarray, dpi: float, words: list[Word] | None):
        self.gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        self.H, self.W = self.gray.shape
        self.dpi = dpi
        self.ppmm = dpi / 25.4
        self.words = _split_glued(words or [])
        self.lines = group_lines(self.words)
        self.line_toks = [[_tok(w.text) for w in line] for line in self.lines]
        self._phrase_cache: dict[tuple, list] = {}
        self._ink = None

    def find(self, phrase: str, fuzzy: bool = True, drop_stop: bool = True, min_ratio: float = 0.84):
        """find_phrase with per-page caching (the same labels are searched by several rules)."""
        key = (phrase, fuzzy, drop_stop, min_ratio)
        if key not in self._phrase_cache:
            self._phrase_cache[key] = find_phrase(self.lines, phrase, fuzzy, drop_stop, min_ratio, self.line_toks)
        return self._phrase_cache[key]

    # ---- ink analysis (lazy)
    def _build_ink(self):
        g = self.gray
        thr, _ = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        thr = max(100.0, min(thr + 25.0, 215.0))
        ink = (g < thr).astype(np.uint8)
        p = self.ppmm
        hk = cv2.getStructuringElement(cv2.MORPH_RECT, (max(3, int(12 * p)), 1))
        vk = cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(3, int(8 * p))))
        self.hlines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, hk)
        self.vlines = cv2.morphologyEx(ink, cv2.MORPH_OPEN, vk)
        lines = cv2.dilate(self.hlines | self.vlines, np.ones((3, 3), np.uint8))
        text = ink & (1 - lines)
        # punctuation-only words (':', '-', '|', '___') are not values
        for w in self.words:
            if not re.search(r"[0-9A-Za-zऀ-෿]", w.text):
                text[int(w.y0):int(w.y1) + 1, int(w.x0):int(w.x1) + 1] = 0
        min_area = max(4, int((0.25 * p) ** 2))
        n, lab, stats, _ = cv2.connectedComponentsWithStats(text, connectivity=8)
        keep = stats[:, cv2.CC_STAT_AREA] >= min_area
        keep[0] = False
        self.text_ink = keep[lab].astype(np.uint8)
        self.cc_labels, self.cc_stats, self.cc_keep = lab, stats, keep
        self._ink = ink

    @property
    def ink(self):
        if self._ink is None:
            self._build_ink()
        return self._ink

    def components_in(self, b: Box, exclude_printed: bool = False) -> list[Box]:
        """Ink components (lines removed) whose centre lies in box b."""
        _ = self.ink
        x0, y0 = max(0, int(b.x0)), max(0, int(b.y0))
        x1, y1 = min(self.W, int(b.x1)), min(self.H, int(b.y1))
        if x1 <= x0 or y1 <= y0:
            return []
        ids = np.unique(self.cc_labels[y0:y1, x0:x1])
        out = []
        for i in ids:
            if i == 0 or not self.cc_keep[i]:
                continue
            sx, sy, sw, sh, _a = self.cc_stats[i]
            cx, cy = sx + sw / 2, sy + sh / 2
            if not (b.x0 <= cx <= b.x1 and b.y0 <= cy <= b.y1):
                continue
            bx = Box(sx, sy, sx + sw, sy + sh)
            if exclude_printed and self.in_printed(bx):
                continue
            out.append(bx)
        return out

    def tighten(self, b: Box) -> Box:
        """Shrink a label box vertically to its letters (OCR boxes can include nearby handwriting)."""
        _ = self.ink
        x0, x1 = max(0, int(b.x0)), min(self.W, int(b.x1))
        y0, y1 = max(0, int(b.y0)), min(self.H, int(b.y1))
        if x1 - x0 < 2 or y1 - y0 < 3:
            return b
        rows = self.text_ink[y0:y1, x0:x1].sum(1)
        on = rows > max(1, 0.01 * (x1 - x0))
        best, cur, best_rng, start = 0.0, 0.0, None, None
        for i, v in enumerate(list(on) + [False]):
            if v:
                if start is None:
                    start, cur = i, 0.0
                cur += float(rows[i])
            elif start is not None:
                if cur > best:
                    best, best_rng = cur, (start, i)
                start = None
        if best_rng is None or best_rng[1] - best_rng[0] < 0.25 * (y1 - y0) and (y1 - y0) < 2.5 * self.ppmm:
            return b
        return Box(b.x0, y0 + best_rng[0], b.x1, y0 + best_rng[1])

    def printed_words(self) -> list[Word]:
        """Words that are confidently machine-printed: high OCR confidence on a line with several
        such words. (Handwriting is sometimes 'read' as a word, but rarely as a whole printed line.)"""
        if not hasattr(self, "_printed"):
            self._printed_lines: list[Box] = []
            good = lambda w: w.conf >= 80 and len(re.sub(r"[^A-Za-z0-9]", "", w.text)) >= 2  # noqa: E731
            self._printed = []
            for line in self.lines:
                g = [w for w in line if good(w)]
                if len(g) >= 3:
                    mh = float(np.median([w.h for w in g]))
                    keep = [w for w in g if 0.45 * mh <= w.h <= 1.35 * mh]
                    self._printed += keep
                    # runs of printed words (split at wide gaps, where handwriting may sit) are off-limits
                    run: list[Word] = []
                    for w in sorted(keep, key=lambda w: w.x0) + [None]:
                        if w is not None and (not run or w.x0 - run[-1].x1 <= 2.0 * mh):
                            run.append(w)
                            continue
                        if len(run) >= 2:
                            self._printed_lines.append(Box(run[0].x0, float(np.median([r.y0 for r in run])),
                                                           run[-1].x1, float(np.median([r.y1 for r in run]))))
                        run = [w] if w is not None else []
        return self._printed

    def in_printed(self, b: Box) -> bool:
        self.printed_words()
        cx, cy = (b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2
        if any(w.x0 - 2 <= cx <= w.x1 + 2 and w.y0 - 2 <= cy <= w.y1 + 2 for w in self._printed):
            return True
        # small marks (letters, dots) inside a printed line; tall strokes crossing it are handwriting
        return any(L.x0 - 2 <= cx <= L.x1 + 2 and L.y0 - 2 <= cy <= L.y1 + 2 and b.h <= 1.5 * L.h
                   for L in self._printed_lines)

    def raw_components_touching(self, b: Box, max_w: float) -> list[Box]:
        """Raw ink components (lines NOT removed) intersecting b, narrower than max_w."""
        if not hasattr(self, "_raw_cc"):
            n, lab, stats, _ = cv2.connectedComponentsWithStats(self.ink, connectivity=8)
            self._raw_cc = (lab, stats)
        lab, stats = self._raw_cc
        x0, y0 = max(0, int(b.x0)), max(0, int(b.y0))
        x1, y1 = min(self.W, int(b.x1)), min(self.H, int(b.y1))
        out = []
        for i in np.unique(lab[y0:y1, x0:x1]):
            if i == 0:
                continue
            sx, sy, sw, sh, _a = stats[i]
            if sw <= max_w and sh <= max_w:
                out.append(Box(sx, sy, sx + sw, sy + sh))
        return out

    def vline_xs(self, b: Box) -> list[int]:
        _ = self.ink
        x0, y0 = max(0, int(b.x0)), max(0, int(b.y0))
        x1, y1 = min(self.W, int(b.x1)), min(self.H, int(b.y1))
        if x1 <= x0 or y1 <= y0:
            return []
        cols = self.vlines[y0:y1, x0:x1].max(0)
        return [x0 + int(i) for i in np.nonzero(cols)[0]]

    def words_in(self, b: Box) -> list[Word]:
        return [w for w in self.words if w.cx >= b.x0 and w.cx <= b.x1 and w.cy >= b.y0 and w.cy <= b.y1]


# --------------------------------------------------------------------------- engine
class RuleEngine:
    def __init__(self, profile: Profile):
        self.profile = profile
        self._barcode: dict[bool, BarcodeDetector] = {}
        self._templates: dict[str, np.ndarray] = {}

    def needs_ocr(self) -> bool:
        return any(r.enabled and r.type in TEXT_RULES for r in self.profile.rules)

    def analyze(self, image: np.ndarray, dpi: float, page_index: int = 0, page_count: int = 1,
                words: list[Word] | None = None) -> PageAnalysis:
        res = PageAnalysis()
        gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        gray = flatten_background(gray, dpi)
        # Work on a straightened copy so lines of text are horizontal; map results back afterwards.
        Minv = None
        if words is None:
            ang = estimate_skew(gray, dpi)
            if abs(ang) >= 0.4:
                h, w = gray.shape
                M = cv2.getRotationMatrix2D((w / 2, h / 2), ang, 1.0)
                gray = cv2.warpAffine(gray, M, (w, h), flags=cv2.INTER_LINEAR, borderValue=255)
                Minv = cv2.invertAffineTransform(M)
        if words is None and self.needs_ocr():
            try:
                words = ocr_words(gray, dpi, "+".join(self.profile.ocr_languages or ["eng"]), deskew=False)
                res.ocr_used = True
            except OcrError as e:
                res.flags.append(f"Text recognition unavailable: {e}")
                words = []
        ctx = PageContext(gray, dpi, words)
        self._run_rules(ctx, res, page_index, page_count, words)
        if Minv is not None:
            for hit in res.hits:
                pts = np.hstack([hit.polygon.astype(np.float64), np.ones((len(hit.polygon), 1))]) @ Minv.T
                hit.polygon = pts.astype(np.float32)
        return res

    def _run_rules(self, ctx: "PageContext", res: PageAnalysis, page_index: int, page_count: int, words):
        if words:
            confs = [w.conf for w in words if w.conf >= 0 and re.search(r"[A-Za-z0-9]", w.text)]
            res.mean_conf = float(np.mean(confs)) if confs else 0.0
            if confs and res.mean_conf < 55:
                res.flags.append("Poor text recognition (faint or blurred scan) - check page")
        elif res.ocr_used and float(ctx.ink.mean()) > 0.01:
            res.flags.append("No text recognised on a page with content - check page")
        all_labels = self._all_label_boxes(ctx)
        for rule in self.profile.rules:
            if not rule.enabled:
                continue
            fn = getattr(self, f"_rule_{rule.type}", None)
            if fn is None:
                continue
            try:
                fn(rule, ctx, res, all_labels, page_index, page_count)
            except Exception as e:  # one broken rule must not stop the others
                res.flags.append(f"Rule '{rule.title}' failed: {type(e).__name__}: {e}")

    def _all_label_boxes(self, ctx: PageContext) -> list[Box]:
        boxes = []
        for r in self.profile.rules:
            if r.enabled and r.type in ("label_value", "signature"):
                for lab in r.labels:
                    boxes += [m.box for m in ctx.find(lab)]
        return boxes

    # ------------------------------------------------------------------ label → value
    def _rule_label_value(self, rule: Rule, ctx: PageContext, res: PageAnalysis, all_labels, *_):
        p = ctx.ppmm
        seen: list[Box] = []
        matches: list[LabelMatch] = []
        for lab in rule.labels:
            matches += ctx.find(lab)
        # prefer longer/better labels when several overlap ("Patient name" over "Name")
        matches.sort(key=lambda m: (-(m.i1 - m.i0), -m.score))
        used: list[LabelMatch] = []
        for m in matches:
            if any(u.line is m.line and not (m.i1 <= u.i0 or m.i0 >= u.i1) for u in used):
                continue
            if not _is_label_end(m) or _excluded(m, rule.exclude, p):
                continue
            used.append(m)
            lb = ctx.tighten(m.box)
            val = None
            if rule.direction in ("right", "auto"):
                val = self._value_right(ctx, lb, all_labels, rule.max_distance_mm)
            if val is None and rule.direction in ("below", "auto"):
                val = self._value_below(ctx, lb, rule.max_distance_mm, all_labels)
            if val is None:
                continue
            if rule.include_label:
                val = val.union(lb)
            if any(_iou(val, s) > 0.8 for s in seen):
                continue
            seen.append(val)
            conf = 1.0 if m.score >= 0.95 else 0.65
            res.hits.append(Hit(val.pad(rule.padding_mm * p).poly(), rule.title, conf))
            if conf < 0.7:
                res.flags.append(f"Uncertain label match for '{rule.title}'")

    def _value_right(self, ctx: PageContext, lb: Box, all_labels: list[Box], max_mm: float) -> Box | None:
        p = ctx.ppmm
        h = max(lb.h, 2.0 * p)
        band = Box(lb.x1 + 0.3 * p, lb.y0 - 0.45 * h, min(ctx.W - 1, lb.x1 + max_mm * p), lb.y1 + 0.45 * h)
        # stop at the next field label on the same line or at a table border
        stops = [b.x0 for b in all_labels if b.x0 > lb.x1 + 2 * p and abs((b.y0 + b.y1) / 2 - (lb.y0 + lb.y1) / 2) < h]
        for w in ctx.words_in(band):
            t = w.text.rstrip()
            # a confidently printed 'Something:' is the next field; low-confidence ones are handwriting
            if t.endswith(":") and re.match(r"^[A-Za-z]{2}", t) and w.conf >= 50 and w.x0 > lb.x1 + 2 * p:
                stops.append(w.x0)
        if stops:
            band.x1 = min(band.x1, min(stops) - 0.5 * p)
        if band.x1 - band.x0 < 2 * p:
            return None
        comps = ctx.components_in(band)
        if not comps:
            return None
        comps.sort(key=lambda c: c.x0)
        # a table border ends the value - but only one AFTER the value starts (not the label cell's)
        vx = [x for x in ctx.vline_xs(band) if x > comps[0].x0]
        if vx:
            comps = [c for c in comps if c.x1 <= min(vx)]
            if not comps:
                return None
        if comps[0].x0 - band.x0 > 45 * p:  # nothing near the label: value is elsewhere
            return None
        gap = 9.0 * p
        sel = [comps[0]]
        right = comps[0].x1
        for c in comps[1:]:
            if c.x0 - right > gap:
                break
            sel.append(c)
            right = max(right, c.x1)
        out = sel[0]
        for c in sel[1:]:
            out = out.union(c)
        if out.x1 - out.x0 < 1.0 * p:
            return None
        for w in ctx.words_in(Box(out.x0, band.y0, out.x1, band.y1)):
            out = out.union(Box(w.x0, w.y0, w.x1, w.y1))
        # keep handwriting that rises above/below the line, but not neighbouring lines
        out.y0 = max(out.y0, lb.y0 - 1.3 * h)
        out.y1 = min(out.y1, lb.y1 + 1.3 * h)
        return out

    def _value_below(self, ctx: PageContext, lb: Box, max_mm: float, all_labels=()) -> Box | None:
        p = ctx.ppmm
        h = max(lb.h, 2.0 * p)
        area = Box(lb.x0 - 2 * p, lb.y1 + 0.15 * h, min(ctx.W - 1, lb.x0 + max_mm * p), lb.y1 + 12 * p)
        _ = ctx.ink
        # a horizontal rule under the label (table row border) means 'below' is another field
        y0, y1 = int(max(0, area.y0)), int(min(ctx.H, area.y1))
        x0, x1 = int(max(0, lb.x0)), int(min(ctx.W, lb.x1))
        if y1 > y0 and x1 > x0:
            rows = np.nonzero(ctx.hlines[y0:y1, x0:x1].mean(1) > 0.5)[0]
            if len(rows):
                area.y1 = y0 + int(rows[0])
        if area.y1 - area.y0 < 0.6 * h:
            return None
        comps = [c for c in ctx.components_in(area)
                 if not any(L.x0 - 2 <= (c.x0 + c.x1) / 2 <= L.x1 + 2 and L.y0 - 2 <= (c.y0 + c.y1) / 2 <= L.y1 + 2
                            for L in all_labels)]
        if not comps:
            return None
        top = min(c.y0 for c in comps)
        line = [c for c in comps if c.y0 < top + 1.2 * h]
        line.sort(key=lambda c: c.x0)
        if line[0].x0 - lb.x0 > 30 * p:
            return None
        sel = [line[0]]
        right = line[0].x1
        for c in line[1:]:
            if c.x0 - right > 9 * p:
                break
            sel.append(c)
            right = max(right, c.x1)
        out = sel[0]
        for c in sel[1:]:
            out = out.union(c)
        for w in ctx.words_in(out.pad(0.5 * p)):
            out = out.union(Box(w.x0, w.y0, w.x1, w.y1))
        return out

    # ------------------------------------------------------------------ signatures / initials
    def _rule_signature(self, rule: Rule, ctx: PageContext, res: PageAnalysis, all_labels, *_):
        p = ctx.ppmm
        accepted: list[LabelMatch] = []
        for lab in rule.labels:
            for m in ctx.find(lab):
                if any(a.line is m.line and not (m.i1 <= a.i0 or m.i0 >= a.i1) for a in accepted):
                    continue
                if _excluded(m, rule.exclude, p):
                    continue
                accepted.append(m)
        if not accepted:
            return
        # every other signature-type label on the page competes for nearby ink (e.g. the PI's)
        others: list[Box] = []
        for line in ctx.lines:
            for i, w in enumerate(line):
                if _tok(w.text) in {"signature", "sign", "signed", "initials", "initial", "thumb"}:
                    if not any(a.line is line and a.i0 <= i < a.i1 for a in accepted):
                        others.append(_phrase_box(line, i, p))
        for m in accepted:
            lb = ctx.tighten(m.box)
            h = max(lb.h, 2.0 * p)
            above = Box(lb.x0 - 15 * p, lb.y0 - rule.search_mm * p, lb.x1 + 45 * p, lb.y0 - 0.1 * h)
            below = Box(lb.x0 - 15 * p, lb.y1 + 0.1 * h, lb.x1 + 45 * p, lb.y1 + rule.search_mm * p)
            # a signature sits between its label and the neighbouring printed line - never beyond it
            solid = ctx.printed_words() + [w for w in ctx.words if w.conf >= 80 and len(w.text) >= 2
                                            and w.h <= 1.6 * h]
            ups = [w.y1 for w in solid if w.y1 < lb.y0 - 0.5 * h and w.x1 > above.x0 and w.x0 < above.x1]
            if ups:
                above.y0 = max(above.y0, max(ups) + 0.3 * h)
            downs = [w.y0 for w in solid if w.y0 > lb.y1 + 0.5 * h and w.x1 > below.x0 and w.x0 < below.x1]
            if downs:
                below.y1 = min(below.y1, min(downs) - 0.3 * h)
            areas = {
                "right": self._sig_right_area(ctx, m, lb, h),
                "above": above if above.y1 - above.y0 > 0.5 * h else None,
                "below": below if below.y1 - below.y0 > 0.5 * h else None,
            }
            found: dict[str, list[Box]] = {}
            for k, a in areas.items():
                if a is None:
                    continue
                comps = [c for c in ctx.components_in(a, exclude_printed=True)
                         if (c.x1 - c.x0) * (c.y1 - c.y0) >= (0.8 * p) ** 2]
                comps = [c for c in comps if _dist(c, lb) <= min([_dist(c, o) for o in others] + [1e18])]
                if comps:
                    found[k] = comps
            if not found:
                res.flags.append(f"'{rule.title}': label found but no signature/initials ink - check page")
                continue
            amount = {k: sum((c.x1 - c.x0) * (c.y1 - c.y0) for c in cs) for k, cs in found.items()}
            best = max(amount, key=amount.get)
            if "right" in amount and amount["right"] >= 0.5 * amount[best]:
                best = "right"  # beside the label on the same line wins unless clearly smaller
            comps = found[best]
            zone = areas[best].pad(2 * p)
            out = comps[0]
            for c in comps[1:]:
                out = out.union(c)
            for c in ctx.raw_components_touching(out, max_w=max(2.0 * (out.x1 - out.x0), 90 * p)):
                if ctx.in_printed(c):
                    continue  # never swallow printed text (e.g. the investigator's name line above)
                if not (zone.x0 <= (c.x0 + c.x1) / 2 <= zone.x1 and zone.y0 <= (c.y0 + c.y1) / 2 <= zone.y1):
                    continue
                if (c.x1 - c.x0) * (c.y1 - c.y0) < (0.5 * p) ** 2:
                    continue  # scanner speckle
                if _dist(c, lb) <= min([_dist(c, o) for o in others] + [1e18]):
                    out = out.union(c)
            res.hits.append(Hit(out.pad(max(rule.padding_mm, 1.5) * p).poly(), rule.title, 0.9, "signature"))

    def _sig_right_area(self, ctx: PageContext, m: LabelMatch, lb: Box, h: float) -> Box | None:
        p = ctx.ppmm
        x1 = min(ctx.W - 1, lb.x1 + 90 * p)
        for w in m.line[m.i1:]:
            if w.x0 <= lb.x1 + 3 * p:
                continue
            t = _tok(w.text)
            if t in FIELD_KEYS or (w.text.rstrip().endswith(":") and re.match(r"^[A-Za-z]", w.text)):
                x1 = min(x1, w.x0 - 0.5 * p)
                break
        if x1 - lb.x1 < 5 * p:
            return None
        return Box(lb.x1 + 0.5 * p, lb.y0 - 1.2 * h, x1, lb.y1 + 1.0 * h)

    # ------------------------------------------------------------------ words & patterns
    def _rule_words(self, rule: Rule, ctx: PageContext, res: PageAnalysis, *_):
        p = ctx.ppmm
        for term in rule.terms:
            for m in ctx.find(term, fuzzy=rule.fuzzy, drop_stop=False, min_ratio=0.86):
                res.hits.append(Hit(m.box.pad(rule.padding_mm * p).poly(), rule.title, 1.0 if m.score >= 0.95 else 0.75))

    def _rule_pattern(self, rule: Rule, ctx: PageContext, res: PageAnalysis, *_):
        p = ctx.ppmm
        pats = [PATTERN_PRESETS[k][1] for k in rule.presets if k in PATTERN_PRESETS] + list(rule.regexes)
        compiled = []
        for s in pats:
            try:
                compiled.append(re.compile(s, re.IGNORECASE))
            except re.error as e:
                res.flags.append(f"Invalid pattern in '{rule.title}': {e}")
        for line in ctx.lines:
            text, spans = "", []
            for w in line:
                if text:
                    text += " "
                spans.append((len(text), len(text) + len(w.text)))
                text += w.text
            for rx in compiled:
                for mt in rx.finditer(text):
                    ws = [w for w, (a, b) in zip(line, spans) if a < mt.end() and b > mt.start()]
                    if not ws or max(w.conf for w in ws) < 20:  # unreadable OCR garbage, not a number
                        continue
                    b = Box(min(w.x0 for w in ws), min(w.y0 for w in ws), max(w.x1 for w in ws), max(w.y1 for w in ws))
                    res.hits.append(Hit(b.pad(rule.padding_mm * p).poly(), rule.title, 1.0))

    # ------------------------------------------------------------------ barcodes, images, areas
    def _rule_barcode(self, rule: Rule, ctx: PageContext, res: PageAnalysis, *_):
        det = self._barcode.get(rule.include_2d)
        if det is None:
            det = BarcodeDetector(DetectorConfig(detect_2d=rule.include_2d, include_hri_text=True))
            self._barcode[rule.include_2d] = det
        img, f = ctx.gray, 1.0
        if ctx.dpi > 210:  # the detector analyses at <=200 dpi anyway: hand it a smaller page (faster)
            f = 200.0 / ctx.dpi
            img = cv2.resize(ctx.gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA)
        r = det.detect(img, ctx.dpi * f)
        for c in r.candidates:
            res.hits.append(Hit((c.polygon / f).astype(np.float32), rule.title, c.confidence, "barcode"))
        if r.near_misses:
            res.flags.append(f"{r.near_misses} barcode-like area(s) not redacted")

    def _template(self, rule: Rule) -> np.ndarray | None:
        if not rule.image_png_b64:
            return None
        t = self._templates.get(rule.id)
        if t is None:
            buf = np.frombuffer(base64.b64decode(rule.image_png_b64), np.uint8)
            t = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
            self._templates[rule.id] = t
        return t

    def _rule_image(self, rule: Rule, ctx: PageContext, res: PageAnalysis, *_):
        tpl = self._template(rule)
        if tpl is None or tpl.size == 0:
            res.flags.append(f"'{rule.title}': no image sample set")
            return
        work_dpi = 100.0
        f_page = work_dpi / ctx.dpi
        page = cv2.resize(ctx.gray, None, fx=f_page, fy=f_page, interpolation=cv2.INTER_AREA)
        page = cv2.GaussianBlur(page, (0, 0), 0.8)
        best: list[tuple[float, Box]] = []
        for s in (0.85, 0.92, 1.0, 1.08, 1.16):
            f_t = work_dpi / max(rule.image_dpi, 1.0) * s
            t = cv2.resize(tpl, None, fx=f_t, fy=f_t, interpolation=cv2.INTER_AREA)
            if t.shape[0] < 6 or t.shape[1] < 6 or t.shape[0] >= page.shape[0] or t.shape[1] >= page.shape[1]:
                continue
            if float(t.std()) < 5:
                continue
            t = cv2.GaussianBlur(t, (0, 0), 0.8)
            r = cv2.matchTemplate(page, t, cv2.TM_CCOEFF_NORMED)
            r = np.nan_to_num(r, nan=0.0)
            for _ in range(20):
                _mn, mx, _ml, loc = cv2.minMaxLoc(r)
                if mx < rule.threshold:
                    break
                x, y = loc
                b = Box(x / f_page, y / f_page, (x + t.shape[1]) / f_page, (y + t.shape[0]) / f_page)
                best.append((mx, b))
                r[max(0, y - t.shape[0] // 2):y + t.shape[0] // 2 + 1, max(0, x - t.shape[1] // 2):x + t.shape[1] // 2 + 1] = 0
        best.sort(key=lambda sb: -sb[0])
        kept: list[tuple[float, Box]] = []
        for sc, b in best:
            if all(_iou(b, k) < 0.3 for _s, k in kept):
                kept.append((sc, b))
        for sc, b in kept:
            conf = 1.0 if sc >= rule.threshold + 0.08 else 0.65
            res.hits.append(Hit(b.pad(rule.padding_mm * ctx.ppmm).poly(), rule.title, conf, "image"))
            if conf < 0.7:
                res.flags.append(f"Weak match for '{rule.title}'")

    def _rule_fixed_area(self, rule: Rule, ctx: PageContext, res: PageAnalysis, _labels, page_index, page_count):
        if len(rule.rect) != 4:
            return
        if rule.pages == "first" and page_index != 0:
            return
        if rule.pages == "last" and page_index != page_count - 1:
            return
        x, y, w, h = rule.rect
        b = Box(x * ctx.W, y * ctx.H, (x + w) * ctx.W, (y + h) * ctx.H)
        res.hits.append(Hit(b.poly(), rule.title, 1.0, "area"))


def _phrase_box(line: list[Word], i: int, ppmm: float) -> Box:
    """Box of the label phrase around word i: back to the previous field, forward to the ':'."""
    j0 = i
    while j0 > 0 and i - j0 < 3 and not line[j0 - 1].text.rstrip().endswith(":") \
            and line[j0].x0 - line[j0 - 1].x1 < 4 * ppmm and _tok(line[j0 - 1].text):
        j0 -= 1
    j1 = i
    while j1 + 1 < len(line) and j1 - i < 4 and not line[j1].text.rstrip().endswith(":") \
            and line[j1 + 1].x0 - line[j1].x1 < 4 * ppmm and _tok(line[j1 + 1].text):
        j1 += 1
    ws = line[j0:j1 + 1]
    return Box(min(w.x0 for w in ws), min(w.y0 for w in ws), max(w.x1 for w in ws), max(w.y1 for w in ws))


def _iou(a: Box, b: Box) -> float:
    ix = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0))
    iy = max(0.0, min(a.y1, b.y1) - max(a.y0, b.y0))
    inter = ix * iy
    ua = (a.x1 - a.x0) * (a.y1 - a.y0) + (b.x1 - b.x0) * (b.y1 - b.y0) - inter
    return inter / ua if ua > 0 else 0.0


def _dist(a: Box, b: Box) -> float:
    dx = max(0.0, max(a.x0, b.x0) - min(a.x1, b.x1))
    dy = max(0.0, max(a.y0, b.y0) - min(a.y1, b.y1))
    return math.hypot(0.6 * dx, 2.0 * dy)  # same-line neighbours are much closer than lines above/below
