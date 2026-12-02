"""Data reliability of a figure: how far the scale of each picture can be trusted, what was done to the
pictures automatically, and a record of how the figure was made.

The only quantity the app derives from the data is the length of one pixel (the scale).  It decides the
length of every scale bar and every field width, so it is checked from several sides, each giving one of
five verdicts:

  PASS           meets the criterion
  CAUTION        a minor point to know (e.g. a value typed by hand)
  WARNING        check or redo before using the figure
  FAIL           the scale is very likely wrong (e.g. a unit mix-up)
  NOT EVALUATED  cannot be judged (e.g. no scale at all)

A picture's verdict is the worst of its required checks; a bad check is never outweighed by good ones.
A picture without a scale is NOT EVALUATED, never PASS.  The rounding of a short bar is shown as a value
for reference only: there is no established limit for it.

The limits are provisional (they come from the pictures seen so far, not from a standard) and can be
changed (Limits).  Nothing here changes a picture or a scale: it only reads what the app has done.
"""
from __future__ import annotations

import hashlib
import json
import math
import platform
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

import numpy as np

from .i18n import Joined, Msg, msg, show

PASS, CAUTION, WARNING, FAIL, NOT_EVALUATED = "PASS", "CAUTION", "WARNING", "FAIL", "NOT EVALUATED"
VERDICTS = (PASS, CAUTION, WARNING, FAIL, NOT_EVALUATED)
# worst first when pictures are combined: a picture that could not be judged keeps a figure from PASS
RANK = {PASS: 0, NOT_EVALUATED: 1, CAUTION: 2, WARNING: 3, FAIL: 4}
REGULAR = ("electron", "map", "layered")
READ_SCORE, READ_MARGIN = 0.80, 0.03  # the reader's own "✓" (the same as the table's 読み取り): not changed here


@dataclass
class Limits:
    """Provisional limits (changeable on screen)."""
    tolerance_pct: float = 3.0     # two scales of one field of view may differ by this much (the app's old warning)
    bar_max_frac: float = 0.98     # a "bar" this long against the picture's width is most likely its edge
    unit_tol_pct: float = 10.0     # a ratio within this of 10, 100, 1000 ... is taken for a unit mix-up


@dataclass
class Check:
    item: str            # source | reading | bar | cross | rounding
    status: str
    value: object = ""   # str or Msg: the measured value
    criterion: object = ""
    reason: object = ""
    required: bool = True  # False: shown, but the picture's verdict does not depend on it


@dataclass
class PictureQC:
    index: int           # the panel's index in the report
    ref: int | None      # its number in the figure ("順")
    name: str
    checks: list[Check] = field(default_factory=list)

    @property
    def verdict(self) -> str:
        src = next((c for c in self.checks if c.item == "source"), None)
        if src is None or src.status == NOT_EVALUATED:
            return NOT_EVALUATED
        judged = [c.status for c in self.checks if c.required and c.status != NOT_EVALUATED]
        return max(judged, key=RANK.get) if judged else NOT_EVALUATED


def overall(pictures: list[PictureQC]) -> str:
    return max((p.verdict for p in pictures), key=RANK.get) if pictures else NOT_EVALUATED


# ---------------------------------------------------------------------------------------------- checks
def _length(text: str):
    from .textread import UNIT_TO_UM, parse_length

    v, u = parse_length(text or "")
    return None if v is None else v * UNIT_TO_UM[u]


def own_bar_um_per_px(p) -> float | None:
    """The pixel size from the picture's own bar (None: no bar, or its value is unknown)."""
    sb = p.scalebar
    if sb is None or not sb.length_um or sb.length_px <= 0:
        return None
    return sb.length_um / sb.length_px


def own_um_per_px(p) -> float | None:
    return p.src.meta_um_per_px or own_bar_um_per_px(p)


def compare(ratio: float, lim: Limits) -> tuple[str, object]:
    """Verdict for two values that should be equal (ratio = one / the other)."""
    if not (ratio > 0 and math.isfinite(ratio)):
        return FAIL, msg("比を計算できません")
    lr = math.log10(ratio)
    k = round(lr)
    if k != 0 and abs(lr - k) <= math.log10(1 + lim.unit_tol_pct / 100):
        return FAIL, msg("約 {0:g} 倍違います（単位の取り違えの疑い）", 10.0 ** k)
    diff = abs(ratio - 1) * 100
    if diff > lim.tolerance_pct + 1e-9:  # (1.03 is 3.0000000000000027 % in floating point: still within 3 %)
        return WARNING, msg("{0:.1f}% 違います（基準 {1:g}% 以内）", diff, lim.tolerance_pct)
    return PASS, msg("差 {0:.1f}%", diff)


def _set_key(rep, p) -> str | None:
    """Pictures that show one field of view: one EDS set (Word file) or one EPMA map window."""
    if p.set_id:
        return p.set_id
    return "" if rep.kind == "aztec" else None


def check_picture(rep, i: int, ref: int | None, name: str, auto_reading: dict | None, lim: Limits) -> PictureQC:
    p = rep.panels[i]
    q = PictureQC(i, ref, name)
    sb = p.scalebar
    own_bar = own_bar_um_per_px(p)

    # 1. where the scale comes from
    src = p.scale_source
    if src == "metadata":
        q.checks.append(Check("source", PASS, msg("機器の記録"), msg("機器の記録・自分のバー＝PASS、引き継ぎ・手入力＝CAUTION"),
                              msg("画像ファイルに記録された画素寸法（{0:.4g} nm/画素）", p.src.meta_um_per_px * 1000)))
    elif src == "bar" and own_bar is not None:
        q.checks.append(Check("source", PASS, msg("スケールバー"), msg("機器の記録・自分のバー＝PASS、引き継ぎ・手入力＝CAUTION"),
                              msg("この画像のスケールバーの長さと数値から")))
    elif src == "bar":
        q.checks.append(Check("source", CAUTION, msg("引き継ぎ"), msg("機器の記録・自分のバー＝PASS、引き継ぎ・手入力＝CAUTION"),
                              msg("この画像のバーは読めていないため、同じ視野の他の画像の視野幅を使っています")))
    elif src == "manual":
        q.checks.append(Check("source", CAUTION, msg("手入力"), msg("機器の記録・自分のバー＝PASS、引き継ぎ・手入力＝CAUTION"),
                              msg("入力された視野幅を使っています")))
    else:
        why = msg("逆空間の単位（回折像など）のため、実空間のスケールはありません") if p.src.reciprocal else \
            msg("スケールが分からないため、スケールバーは付きません")
        q.checks.append(Check("source", NOT_EVALUATED, msg("なし"), "", why))
        return q

    # 2. the number read on the bar (only where the scale comes from the bar)
    if src == "bar" and own_bar is not None:
        auto = (auto_reading or {}).get(i)
        crit = msg("読み取りの確からしさ {0:.2f} 以上・次点との差 {1:.2f} 以上（表の「✓」と同じ）", READ_SCORE, READ_MARGIN)
        if auto is not None and _length(auto[0]) is not None and _length(sb.text) is not None \
                and abs(_length(auto[0]) / _length(sb.text) - 1) > 1e-9:
            q.checks.append(Check("reading", CAUTION, sb.text, crit, msg("手で直した値です（自動の読み取り：{0}）", auto[0])))
        elif auto is not None and not auto[0]:
            q.checks.append(Check("reading", CAUTION, sb.text, crit, msg("読み取れなかったため、手で入力した値です")))
        else:
            score, margin = (auto[1], auto[2]) if auto is not None else (sb.score, sb.margin)
            ok = score >= READ_SCORE and margin >= READ_MARGIN
            q.checks.append(Check("reading", PASS if ok else WARNING, msg("{0}（{1:.2f}／差 {2:.2f}）", sb.text, score, margin), crit,
                                  msg("確かな読み取りです") if ok else msg("読み取りが確かではありません（要確認）。元の表示と見比べてください")))

        # 3. the length measured for the bar
        w = p.body_size[0]
        frac = sb.length_px / w if w else float("inf")
        bad = frac >= lim.bar_max_frac
        q.checks.append(Check("bar", WARNING if bad else PASS, msg("{0:.1f} px（画像の幅の {1:.0f}%）", sb.length_px, frac * 100),
                              msg("画像の幅の {0:.0f}% 未満", lim.bar_max_frac * 100),
                              msg("画像の幅とほぼ同じ長さです。スケールバーではなく画像の縁を測った疑いがあります") if bad
                              else msg("バーの長さとして妥当です")))

    # 4. cross-checks: the instrument's record against the bar, and the pictures of one field of view
    cross: list[tuple[str, object, object]] = []
    if p.src.meta_um_per_px and own_bar is not None:
        st, why = compare(own_bar / p.src.meta_um_per_px, lim)
        cross.append((st, msg("記録とバー：{0}", why), msg("機器の記録とスケールバーを比較")))
    sk = _set_key(rep, p)
    mine = own_um_per_px(p)
    if sk is not None and mine and p.kind in REGULAR:
        widths = [o.body_size[0] * own_um_per_px(o) for o in rep.panels
                  if o.kind in REGULAR and _set_key(rep, o) == sk and own_um_per_px(o)]
        if len(widths) >= 2:
            med = float(np.median(widths))
            st, why = compare(p.body_size[0] * mine / med, lim)
            cross.append((st, msg("同じ視野の {0} 枚の視野幅（中央値 {1:.4g} µm）と：{2}", len(widths), med, why),
                          msg("同じ視野の画像どうしの視野幅を比較")))
    if cross:
        worst = max(cross, key=lambda c: RANK[c[0]])
        q.checks.append(Check("cross", worst[0], Joined("／", [c[1] for c in cross]),
                              msg("差 {0:g}% 以内、約 10 倍・100 倍…の違い（±{1:g}%）は単位の取り違えとして FAIL",
                                  lim.tolerance_pct, lim.unit_tol_pct),
                              Joined("／", [c[2] for c in cross])))
    else:
        q.checks.append(Check("cross", NOT_EVALUATED, "", "", msg("照合する相手がありません（単独の画像、または他の画像にスケールがない）"),
                              required=False))

    # 5. rounding of the bar length (reference only)
    if src == "bar" and own_bar is not None:
        q.checks.append(Check("rounding", NOT_EVALUATED, msg("±{0:.1f}%", 100 / sb.length_px),
                              msg("参考値（確立した基準がないため判定しません）"),
                              msg("バーの長さを 1 画素単位で測ることによる誤差の目安"), required=False))
    return q


def evaluate(rep, items, auto_reading: dict | None = None, lim: Limits | None = None,
             names: dict | None = None) -> list[PictureQC]:
    """One PictureQC per placed picture (in the figure's order).  auto_reading = {panel index: (text, score,
    margin)} as read before the user typed anything (None: the panel's own reading is taken as automatic)."""
    lim = lim or Limits()
    index = {id(p): k for k, p in enumerate(rep.panels)}
    out = []
    for it in items:
        i = index.get(id(it.panel))
        if i is None or it.panel.kind not in REGULAR:
            continue
        nm = (names or {}).get(i) or it.label or it.panel.src.name
        out.append(check_picture(rep, i, it.ref, nm, auto_reading, lim))
    return out


# ---------------------------------------------------------------------------------- automatic processing
def automatic(rep, items) -> list[tuple[int | None, object, object]]:
    """What was done to the pictures without the user asking for it in so many words: (number, what, why)."""
    out = []
    for it in items:
        p = it.panel
        ref = it.ref
        ext = Path(p.src.name).suffix.lower()
        if ext in (".jpg", ".jpeg"):
            out.append((ref, msg("JPEG の画像をそのまま使っています"),
                        msg("JPEG は非可逆圧縮のため、元の画素には保存時の圧縮の影響が含まれます")))
        if p.src.conversion == "minmax16":
            out.append((ref, msg("16 ビット（または小数）の画素値を、最小〜最大の範囲で 256 階調に変換しました"),
                        msg("図は 8 ビットで描くため。明るさの絶対値は残りません")))
        elif p.src.conversion == "dm":
            out.append((ref, msg("DigitalMicrograph の画素値の 0.1〜99.9% を 256 階調に割り当てました"),
                        msg("表示のため。両端 0.1% の画素は白・黒に飽和します")))
        band = p.band
        if band is not None and p.band_px:
            side = msg("下端") if band.side == "bottom" else msg("上端")
            if getattr(band, "legend", False):
                what = msg("色見本（凡例）の行を切り落としました（{0} {1} px）", side, p.band_px)
            elif getattr(band, "overlay", False):
                what = msg("画像に重ねて書かれた文字の行を切り落としました（{0} {1} px）", side, p.band_px)
            else:
                what = msg("装置の情報帯を切り落としました（{0} {1} px）", side, p.band_px)
            out.append((ref, what, msg("表の「帯 (px)」で変えられます（0 で切らない）")))
        if p.crop_lr != (0, 0):
            out.append((ref, msg("端のカラーバーの列を切り落としました（左 {0} px・右 {1} px）", *p.crop_lr),
                        msg("マップの強度カラーバーは画像ではないため")))
        if p.scale_source == "bar" and own_bar_um_per_px(p) is None:
            out.append((ref, msg("スケールを同じ視野の他の画像から引き継ぎました"), msg("この画像のスケールバーが読めなかったため")))
        if p.turned and (p.rotation % 90) != 0:
            out.append((ref, msg("{0:g}° の回転で画素を補間しました（{1}）", p.rotation,
                                 msg("バイキュービック") if p.rotate_resample == "bicubic" else msg("最近傍")),
                        msg("90° 単位でない回転は画素を作り直します")))
        if it.adjust.auto:
            out.append((ref, msg("自動レベル補正（オンにした画像）"),
                        msg("画素値の分布から明るさの範囲を決めて広げます。元の画素は「画像ごと（ZIP）」の original/ に入ります")))
    return out


# --------------------------------------------------------------------------------------------- record
def _versions() -> dict:
    out = {"python": platform.python_version(), "platform": platform.platform()}
    try:
        from importlib.metadata import version
    except ImportError:  # pragma: no cover
        return out
    for dist in ("streamlit", "numpy", "pillow", "matplotlib", "pandas"):
        try:
            out[dist] = version(dist)
        except Exception:  # noqa: BLE001
            pass
    return out


def _text(x, lang: str = "en"):
    if isinstance(x, (Msg, Joined)):
        return show(x, lang)
    return x


def _jsonable(o):
    if isinstance(o, (Msg, Joined)):
        return show(o, "en")
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating,)):
        return float(o)
    if isinstance(o, (tuple, set)):
        return list(o)
    return str(o)


def record(rep, items, style, pictures: list[PictureQC], auto: list, figure_notes: list, inputs: list,
           app: dict, lim: Limits, report_name: str = "") -> dict:
    """Everything needed to trace the figure back to its files and settings (JSON-ready, texts in English)."""
    from . import figure as F

    geom = F.info(items, style, report_name)
    by_ref = {q.ref: q for q in pictures}
    for row in geom["panels"]:
        it = next((x for x in items if x.ref == row["number"]), None)
        row["scale_source"] = (it.panel.scale_source or None) if it is not None else None
        q = by_ref.get(row["number"])
        row["reliability"] = None if q is None else {
            "verdict": q.verdict,
            "checks": [{"item": c.item, "status": c.status, "value": _text(c.value), "criterion": _text(c.criterion),
                        "reason": _text(c.reason), "required": c.required} for c in q.checks]}
    return {
        "record": "Micrograph Maker processing record",
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "app": {**app, **_versions()},
        "inputs": [{"name": n, "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in inputs],
        "reliability": {"overall": overall(pictures), "limits": asdict(lim),
                        "limits_note": "provisional limits (not from a standard); reading: score >= "
                                       f"{READ_SCORE}, margin >= {READ_MARGIN} (the reader's own, fixed)"},
        "automatic_processing": [{"number": r, "what": _text(w), "why": _text(y)} for r, w, y in auto]
                                + [{"number": None, "what": _text(w), "why": _text(y)} for w, y in figure_notes],
        "warnings": [str(_text(w)).replace("[scale] ", "") for w in rep.warnings],
        "figure": geom,
    }


def record_json(*args, **kwargs) -> bytes:
    return json.dumps(record(*args, **kwargs), ensure_ascii=False, indent=2, default=_jsonable).encode("utf-8")


if __name__ == "__main__":  # pragma: no cover
    sys.exit("edsfig.qc is used by the app and the tests")
