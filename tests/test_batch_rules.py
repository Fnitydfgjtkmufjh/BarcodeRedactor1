"""Batch Redactor: profile rules on simulated consent forms (needs Tesseract OCR)."""
import base64
import io

import cv2
import numpy as np
import pytest

from batch_redactor.core.ocr import find_tesseract
from batch_redactor.core.profile import Profile, Rule, starter_profiles
from batch_redactor.core.rules import RuleEngine
from batch_redactor.core.synth_forms import degrade_form, make_form, score_form

needs_ocr = pytest.mark.skipif(find_tesseract() is None, reason="Tesseract OCR not installed")

CONDITIONS = {
    "clean": {},
    "bw": dict(bw=True, blur_sigma=0.7),
    "tilted_noisy_jpeg": dict(rotate_deg=2, noise_std=8, jpeg_quality=40),
    "200dpi": dict(scale_to_dpi=200, blur_sigma=0.6),
    "faded": dict(contrast=0.45, noise_std=6),
    "shadow": dict(jpeg_quality=30, shadow=True, rotate_deg=1),
}


def _check(pg, hits, min_cov=0.95):
    sc = score_form(pg, [h.polygon for h in hits])
    missed = {k: v for k, v in sc["sensitive"].items() if v < min_cov and k != "logo"}
    touched = {k: v for k, v in sc["protected"].items() if v > 0.02}
    assert not missed, f"not redacted: {missed}"
    assert not touched, f"investigator data touched: {touched}"


@needs_ocr
@pytest.mark.parametrize("layout", ["inline", "lines", "table"])
@pytest.mark.parametrize("cond", list(CONDITIONS))
def test_consent_form_participant_redacted_pi_kept(layout, cond):
    pg = degrade_form(make_form(300, seed=1, layout=layout, logo=False), seed=1, **CONDITIONS[cond])
    res = RuleEngine(starter_profiles()[0]).analyze(pg.image, pg.dpi)
    _check(pg, res.hits)


@needs_ocr
@pytest.mark.parametrize("layout", ["inline", "lines", "table"])
def test_typed_values(layout):
    pg = make_form(300, seed=4, layout=layout, handwritten=False, logo=False)
    _check(pg, RuleEngine(starter_profiles()[0]).analyze(pg.image, 300).hits)


@needs_ocr
def test_unsigned_form_is_flagged():
    pg = make_form(300, seed=3)
    img = pg.image.copy()
    x0, y0, x1, y1 = [int(v) for v in pg.sensitive["participant_sig"]]
    img[y0:y1, x0:x1] = 255
    res = RuleEngine(starter_profiles()[0]).analyze(img, 300)
    assert any("no signature" in f for f in res.flags)


@needs_ocr
def test_name_label_does_not_take_investigator_name():
    prof = Profile("t", rules=[Rule("label_value", labels=["Name"])])
    pg = make_form(300, seed=2, logo=False)
    res = RuleEngine(prof).analyze(pg.image, 300)
    sc = score_form(pg, [h.polygon for h in res.hits])
    assert sc["protected"]["pi_name"] < 0.02


@needs_ocr
def test_words_and_patterns():
    prof = Profile("t", rules=[Rule("words", terms=["Shree Hospital"]),
                               Rule("pattern", presets=["phone", "long_number"])])
    pg = make_form(300, seed=5, logo=True)
    res = RuleEngine(prof).analyze(pg.image, 300)
    sc = score_form(pg, [h.polygon for h in res.hits])
    assert sc["sensitive"]["phone"] > 0.95 and sc["sensitive"]["uhid"] > 0.95
    rules = {h.rule for h in res.hits}
    assert "Specific words / names" in rules


def test_logo_template_rule_no_ocr_needed():
    ref = make_form(300, seed=9)
    x0, y0, x1, y1 = [int(v) for v in ref.sensitive["logo"]]
    ok, png = cv2.imencode(".png", ref.image[y0 - 4:y1 + 4, x0 - 4:x1 + 4])
    prof = Profile("logo", rules=[Rule("image", image_png_b64=base64.b64encode(png.tobytes()).decode(),
                                       image_dpi=300)])
    eng = RuleEngine(prof)
    assert not eng.needs_ocr()
    for kw in ({}, dict(scale_to_dpi=200, bw=True), dict(rotate_deg=1.5, noise_std=6)):
        pg = degrade_form(make_form(300, seed=10), seed=10, **kw)
        res = eng.analyze(pg.image, pg.dpi)
        sc = score_form(pg, [h.polygon for h in res.hits])
        assert sc["sensitive"]["logo"] > 0.95
        assert len(res.hits) == 1


def test_fixed_area_pages():
    prof = Profile("fa", rules=[Rule("fixed_area", rect=[0.1, 0.1, 0.2, 0.1], pages="first")])
    img = np.full((1000, 700), 255, np.uint8)
    eng = RuleEngine(prof)
    assert len(eng.analyze(img, 100, 0, 3).hits) == 1
    assert len(eng.analyze(img, 100, 1, 3).hits) == 0


def test_profile_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("BATCHREDACTOR_PROFILES", str(tmp_path))
    from batch_redactor.core.profile import ensure_starter_profiles, list_profiles

    ensure_starter_profiles()
    paths = list_profiles()
    assert len(paths) == 2
    p = Profile.load(paths[0])
    p.rules.append(Rule("words", terms=["X"]))
    p.save(tmp_path / "copy.json")
    q = Profile.load(tmp_path / "copy.json")
    assert [r.type for r in q.rules] == [r.type for r in p.rules]
    # unknown keys from future versions are ignored
    import json

    d = json.loads((tmp_path / "copy.json").read_text())
    d["future_option"] = 1
    d["rules"][0]["future_field"] = 2
    assert Profile.from_dict(d).name == p.name


@needs_ocr
def test_batch_pdf_end_to_end(tmp_path):
    import img2pdf
    from PIL import Image

    from barcode_redactor.core.models import DocumentEntry
    from barcode_redactor.core.processing import Options
    from batch_redactor.core.engine import ProfileEngine

    pages = []
    for i, lay in enumerate(["inline", "lines", "table"]):
        b = io.BytesIO()
        Image.fromarray(make_form(300, seed=i, layout=lay).image).convert("1").save(
            b, "TIFF", compression="group4", dpi=(300, 300))
        pages.append(b.getvalue())
    blank = io.BytesIO()
    Image.new("1", (2480, 3508), 1).save(blank, "TIFF", compression="group4", dpi=(300, 300))
    (tmp_path / "icf.pdf").write_bytes(img2pdf.convert(pages))
    (tmp_path / "blank.pdf").write_bytes(img2pdf.convert([blank.getvalue()]))
    eng = ProfileEngine(starter_profiles()[0], Options())
    e = DocumentEntry(tmp_path / "icf.pdf")
    out = eng.save_entry(e, tmp_path / "out")
    assert out.name == "icf_redacted.pdf"
    assert all(len(e.page(i).regions) >= 6 for i in range(3))
    b = DocumentEntry(tmp_path / "blank.pdf")
    eng.save_entry(b, tmp_path / "out")
    assert b.page(0).review_required  # nothing matched -> flagged, never assumed safe
