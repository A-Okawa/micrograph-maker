"""Data reliability (edsfig/qc.py) on synthetic pictures only (no research data):
a correct picture passes; a bar measured at the image's edge, an uncertain reading, a value changed by hand,
an instrument record that disagrees with the bar, a unit mix-up and a field of view that disagrees inside one
Word report are caught; a picture without a scale is never PASS; a bad check is not outweighed by good ones;
the automatic processing (JPEG, 16-bit, DigitalMicrograph, band, colour bar) is listed; the record is valid
JSON with the files' SHA-256.  Nothing in qc changes a picture or a scale."""
from __future__ import annotations

import copy
import hashlib
import io
import json
import re
import sys
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from edsfig import aztec, i18n, qc, textread  # noqa: E402
from edsfig import figure as F  # noqa: E402

import test_dm  # noqa: E402
import test_sem  # noqa: E402
import test_synthetic  # noqa: E402

JA = re.compile(r"[ぁ-んァ-ヶ一-龥]")
TMP = Path(tempfile.mkdtemp())


def reader():
    r = textread.Reader(store_path=TMP / "ex.json", learn=False)
    r.exemplars = {"element": [], "scale": []}
    return r


def images(files):
    return aztec.read_images([(d, n) for n, d in files], reader=reader())


def items_of(rep):
    return [F.Item(p, p.label, ref=k + 1) for k, p in enumerate(rep.panels) if p.kind in qc.REGULAR]


def check(q, item):
    return next((c for c in q.checks if c.item == item), None)


def hitachi(bar=357, label="50 um"):
    return test_sem.hitachi_like(bar, label)


def test_correct_picture_passes():
    rep = images([("a.tif", hitachi())])
    res = qc.evaluate(rep, items_of(rep))
    q = res[0]
    assert q.verdict == qc.PASS, [(c.item, c.status) for c in q.checks]
    assert check(q, "source").status == qc.PASS and check(q, "reading").status == qc.PASS
    assert check(q, "bar").status == qc.PASS
    assert check(q, "cross").status == qc.NOT_EVALUATED and not check(q, "cross").required  # a single image
    r = check(q, "rounding")
    assert r.status == qc.NOT_EVALUATED and not r.required and "0.3%" in str(i18n.show(r.value, "en"))
    assert qc.overall(res) == qc.PASS


def test_short_bar_rounding_is_reference_only():
    rep = images([("a.tif", hitachi(36, "5 um"))])
    q = qc.evaluate(rep, items_of(rep))[0]
    assert "2.8%" in str(i18n.show(check(q, "rounding").value, "en"))
    assert q.verdict == qc.PASS  # no established limit: not judged


def test_bar_measured_at_the_edge():
    """The 0.12.0 fault: the image's own soft edge (as wide as the image) taken for the bar."""
    rep = images([("a.tif", hitachi())])
    p = rep.panels[0]
    p.scalebar.length_px = p.body_size[0] - 1
    aztec.calibrate(rep)
    q = qc.evaluate(rep, items_of(rep))[0]
    assert check(q, "bar").status == qc.WARNING and q.verdict == qc.WARNING
    assert check(q, "reading").status == qc.PASS  # a good reading does not outweigh it
    # the limit can be changed
    q2 = qc.evaluate(rep, items_of(rep), lim=qc.Limits(bar_max_frac=1.01))[0]
    assert check(q2, "bar").status == qc.PASS


def test_reading_uncertain_or_changed_by_hand():
    rep = images([("a.tif", hitachi())])
    sb = rep.panels[0].scalebar
    auto = qc.evaluate(rep, items_of(rep), {0: (sb.text, 0.70, 0.10)})[0]
    assert check(auto, "reading").status == qc.WARNING and auto.verdict == qc.WARNING
    aztec.set_scale_text(rep.panels[0], "20 µm")  # typed over "50 um"
    aztec.calibrate(rep)
    typed = qc.evaluate(rep, items_of(rep), {0: ("50 um", 0.99, 0.2)})[0]
    assert check(typed, "reading").status == qc.CAUTION and typed.verdict == qc.CAUTION
    assert "50 um" in str(i18n.show(check(typed, "reading").reason, "en"))
    same = qc.evaluate(rep, items_of(rep), {0: ("20µm", 0.99, 0.2)})[0]  # the same value written differently
    assert check(same, "reading").status == qc.PASS


def test_record_against_bar():
    for factor, want in ((1.01, qc.PASS), (1.05, qc.WARNING), (0.94, qc.WARNING), (10.0, qc.FAIL), (0.001, qc.FAIL),
                         (6.0, qc.WARNING)):
        rep = images([("a.tif", hitachi())])
        p = rep.panels[0]
        bar = qc.own_bar_um_per_px(p)
        p.src.meta_um_per_px = bar * factor
        aztec.calibrate(rep)
        q = qc.evaluate(rep, items_of(rep))[0]
        assert check(q, "source").status == qc.PASS and p.scale_source == "metadata"
        assert check(q, "cross").status == want, (factor, check(q, "cross").status)
        assert q.verdict == want, factor
        assert check(q, "reading") is None and check(q, "bar") is None  # the bar is not used for the scale


def word_report(bars=(76, 76, 76)):
    rng = np.random.default_rng(0)
    sem = np.repeat(rng.integers(30, 200, (200, 266, 1), dtype=np.uint8), 3, axis=2)
    ti = np.zeros((200, 266, 3), np.uint8)
    ti[..., 1] = ti[..., 2] = rng.integers(0, 255, (200, 266), dtype=np.uint8)
    o = np.zeros((200, 266, 3), np.uint8)
    o[..., 1] = rng.integers(0, 255, (200, 266), dtype=np.uint8)
    panels = [test_synthetic._panel("Electron Image 1", sem, bars[0], "5µm"),
              test_synthetic._panel("Ti Kα1", ti, bars[1], "5µm"),
              test_synthetic._panel("O Kα1", o, bars[2], "5µm")]
    return aztec.read_report(test_synthetic._docx(panels), "synthetic.docx", reader=reader())


def test_word_report_field_of_view():
    rep = word_report()
    res = qc.evaluate(rep, items_of(rep))
    assert [q.verdict for q in res] == [qc.PASS] * 3, [(q.name, [(c.item, c.status) for c in q.checks]) for q in res]
    assert all(check(q, "cross").status == qc.PASS for q in res)
    # one picture's bar measured 3 times too long: that picture is flagged, the others are not
    rep = word_report()
    rep.panels[0].scalebar.length_px *= 3.0
    aztec.calibrate(rep)
    res = qc.evaluate(rep, items_of(rep))
    assert check(res[0], "cross").status == qc.WARNING and res[0].verdict == qc.WARNING
    assert check(res[1], "cross").status == qc.PASS
    # 10 times: a unit mix-up
    rep = word_report()
    rep.panels[1].scalebar.value = 50.0
    aztec.calibrate(rep)
    res = qc.evaluate(rep, items_of(rep))
    assert check(res[1], "cross").status == qc.FAIL and res[1].verdict == qc.FAIL
    assert qc.overall(res) == qc.FAIL


def test_inherited_and_typed_scales():
    rep = word_report()
    rep.panels[2].scalebar = None  # its bar could not be read: the field is taken over from the others
    aztec.calibrate(rep)
    q = qc.evaluate(rep, items_of(rep))[2]
    assert rep.panels[2].scale_source == "bar" and check(q, "source").status == qc.CAUTION
    assert any("taken over" in str(i18n.show(w, "en")) for r, w, y in qc.automatic(rep, items_of(rep)) if r == 3)
    rep = images([("plain.png", png(np.full((120, 160, 3), 128, np.uint8)))])
    p = rep.panels[0]
    p.um_per_px, p.scale_source = 0.5, "manual"
    q = qc.evaluate(rep, items_of(rep))[0]
    assert check(q, "source").status == qc.CAUTION and q.verdict == qc.CAUTION


def png(a: np.ndarray, mode: str | None = None) -> bytes:
    b = io.BytesIO()
    Image.fromarray(a, mode).save(b, "PNG") if mode else Image.fromarray(a).save(b, "PNG")
    return b.getvalue()


def test_no_scale_is_never_pass():
    rep = images([("a.tif", hitachi()), ("plain.png", png(np.full((120, 160, 3), 128, np.uint8)))])
    res = qc.evaluate(rep, items_of(rep))
    assert [q.verdict for q in res] == [qc.PASS, qc.NOT_EVALUATED]
    assert qc.overall(res) == qc.NOT_EVALUATED  # one picture could not be judged: the figure is not PASS
    assert qc.overall([]) == qc.NOT_EVALUATED


def test_compare_edge_values():
    lim = qc.Limits()
    assert qc.compare(0.0, lim)[0] == qc.FAIL and qc.compare(float("inf"), lim)[0] == qc.FAIL
    assert qc.compare(float("nan"), lim)[0] == qc.FAIL
    assert qc.compare(1.0, lim)[0] == qc.PASS and qc.compare(1.03, lim)[0] == qc.PASS
    assert qc.compare(1.031, lim)[0] == qc.WARNING and qc.compare(100.0, lim)[0] == qc.FAIL
    assert qc.compare(1.5, qc.Limits(tolerance_pct=60))[0] == qc.PASS


def test_automatic_processing_is_listed():
    rgb = np.array(Image.open(io.BytesIO(hitachi())).convert("RGB"))
    jb = io.BytesIO()
    Image.fromarray(rgb).save(jb, "JPEG", quality=90)
    g16 = (np.linspace(1000, 40000, 120 * 160).reshape(120, 160)).astype(np.uint16)
    tb = io.BytesIO()
    Image.fromarray(g16).save(tb, "TIFF")
    dmf = test_dm._file(4, test_dm._image(np.random.default_rng(3).integers(0, 60000, (48, 64), dtype=np.uint16),
                                          2.5, "nm", "HAADF"))
    rep = images([("a.jpg", jb.getvalue()), ("b16.tif", tb.getvalue()), ("c.dm4", dmf)])
    assert [p.src.conversion for p in rep.panels] == ["", "minmax16", "dm"]
    auto = [(r, str(i18n.show(w, "en"))) for r, w, y in qc.automatic(rep, items_of(rep))]
    assert any(r == 1 and "JPEG" in w for r, w in auto)
    assert any(r == 1 and "information band" in w for r, w in auto)
    assert any(r == 2 and "16-bit" in w for r, w in auto)
    assert any(r == 3 and "DigitalMicrograph" in w for r, w in auto)
    q = qc.evaluate(rep, items_of(rep))
    assert check(q[2], "source").status == qc.PASS and rep.panels[2].scale_source == "metadata"


def test_qc_changes_nothing():
    rep = images([("a.tif", hitachi())])
    its = items_of(rep)
    before = (copy.deepcopy(rep.panels[0].um_per_px), rep.panels[0].scale_source, rep.panels[0].body.tobytes())
    qc.evaluate(rep, its)
    qc.automatic(rep, its)
    after = (rep.panels[0].um_per_px, rep.panels[0].scale_source, rep.panels[0].body.tobytes())
    assert before == after


def test_record():
    data = hitachi()
    rep = images([("a.tif", data)])
    its = items_of(rep)
    res = qc.evaluate(rep, its)
    raw = qc.record_json(rep, its, F.Style(), res, qc.automatic(rep, its), [], [("a.tif", data)],
                         {"name": "Micrograph Maker", "version": "test"}, qc.Limits(), "a")
    rec = json.loads(raw)
    assert rec["inputs"] == [{"name": "a.tif", "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}]
    assert rec["reliability"]["overall"] == qc.PASS and rec["reliability"]["limits"]["tolerance_pct"] == 3.0
    assert rec["app"]["version"] == "test" and "numpy" in rec["app"] and "python" in rec["app"]
    row = rec["figure"]["panels"][0]
    assert row["scale_source"] == "bar" and row["reliability"]["verdict"] == qc.PASS
    assert {c["item"] for c in row["reliability"]["checks"]} == {"source", "reading", "bar", "cross", "rounding"}
    texts = json.dumps([rec["reliability"], rec["automatic_processing"], row["reliability"]], ensure_ascii=False)
    assert not JA.search(texts), texts[:200]  # the record is written in English
    assert rec["automatic_processing"] and "information band" in rec["automatic_processing"][0]["what"]


if __name__ == "__main__":
    for name, f in list(globals().items()):
        if name.startswith("test_") and callable(f):
            f()
    print("ok")
