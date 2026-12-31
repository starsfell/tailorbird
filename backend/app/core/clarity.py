"""Eye / body / total clarity scores, measured on the bird itself.

`subject_sharpness` covers the whole frame at 1024 px, so background twigs
raise it and fine detail is gone. Here we find the bird and its eye, then
measure gradients at half resolution:

  eye_score   the eye and the feathers right around it
  body_score  fine feather detail over the rest of the bird, noise removed and
              independent of light (outline from the segmentation mask, so
              branches and leaves don't count)
  clarity     weighted total, eye first (about 80/20)

Scores are raw numbers: only comparable between similar shots of one bird.
No eye visible → eye_score None. No bird found → body_score is measured
around the AF point instead (source "af").
"""
from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from PIL import Image, ImageDraw

from app.config import HEIF_EXTS, JPEG_EXTS, RAW_EXTS
from app.core import orient
from app.core.decode import load_scan_preview
from app.db.schema import tx

_DETECT_SIDE = 1616       # the bird and its eye are located on this size
_MIN_EYE_VISIBILITY = 0.8  # real eyes read above 0.95; a tucked-in head still gets 0.4-0.75
_EYE_RADIUS = 0.07        # of the bird's longer side
_EYE_WEIGHT = 0.75
_BODY_SCALE = 224         # keeps body scores in the range the weights expect
_BODY_WEIGHT = 0.5        # body scores run at about half the eye scale

_model_lock = threading.Lock()   # the models are not thread-safe


def _blur(a: np.ndarray, sigma: float) -> np.ndarray:
    r = max(1, int(3 * sigma))
    k = np.exp(-np.arange(-r, r + 1) ** 2 / (2 * sigma * sigma))
    k /= k.sum()
    for axis in (0, 1):
        a = np.apply_along_axis(lambda v: np.convolve(v, k, "same"), axis, a)
    return a


def _grad2(a: np.ndarray) -> np.ndarray:
    gx = a[1:-1, 2:] - a[1:-1, :-2]
    gy = a[2:, 1:-1] - a[:-2, 1:-1]
    return gx * gx + gy * gy


def _detect(img: Image.Image, af: tuple[float, float] | None) -> dict | None:
    """The main bird: big and confident, preferring the one under the AF point."""
    from app.core import ai_yolo

    model = ai_yolo._load()
    arr = np.asarray(img)
    # 640 px is faster but often cuts the bird short, so shots of a burst would be
    # measured on different parts. Retry harder when nothing is found.
    for size, conf in ((960, 0.4), (1280, 0.08)):
        res = model.predict(arr, conf=conf, classes=[ai_yolo._BIRD_CLASS_ID], imgsz=size, verbose=False)[0]
        if res.boxes is None or len(res.boxes) == 0 or res.masks is None:
            continue
        # Unsure pass: a big vague box (rock, foliage) must not beat a likelier bird.
        floor = 0.8 * float(res.boxes.conf.max()) if conf < 0.4 else 0.0
        best, best_rank = None, -1.0
        for box, c, poly in zip(res.boxes.xyxy.cpu().numpy(), res.boxes.conf.cpu().numpy(), res.masks.xy):
            x1, y1, x2, y2 = (float(v) for v in box)
            if float(c) < floor or len(poly) < 3 or x2 - x1 < 8 or y2 - y1 < 8:
                continue
            rank = float(c) * ((x2 - x1) * (y2 - y1)) ** 0.5
            if af and x1 <= af[0] <= x2 and y1 <= af[1] <= y2:
                rank *= 2
            if rank > best_rank:
                best, best_rank = {"box": (x1, y1, x2, y2), "poly": poly}, rank
        if best:
            return best
    return None


def _find_eye(gray: Image.Image, mask: Image.Image, ex: float, ey: float, size: float) -> tuple[float, float]:
    """Snap the rough keypoint to the round dark disc nearby (radial symmetry:
    edge gradients of a disc all point away from its centre)."""
    n = 144
    half = max(8.0, size * 0.16)
    box = (int(ex - half), int(ey - half), int(ex + half), int(ey + half))
    k = n / (box[2] - box[0])
    a = _blur(np.asarray(gray.crop(box).resize((n, n), Image.BILINEAR), np.float32), 1.0)
    inside = np.asarray(mask.crop(box).resize((n, n))) > 0
    gy, gx = np.gradient(a)
    mag = np.hypot(gx, gy) + 1e-6
    top = np.percentile(mag, 90)
    weight = np.minimum(mag, top) / top
    yy, xx = np.mgrid[:n, :n]
    prior = np.exp(-((xx - n / 2) ** 2 + (yy - n / 2) ** 2) / (2 * (n * 0.24) ** 2))
    level = np.percentile(a, 60)
    best, best_xy = -1.0, (ex, ey)
    for r in (6, 8, 10, 13, 16, 20, 25):
        px = np.rint(xx - gx / mag * r).astype(int)
        py = np.rint(yy - gy / mag * r).astype(int)
        ok = (px >= 0) & (px < n) & (py >= 0) & (py < n)
        votes = np.zeros((n, n))
        np.add.at(votes, (py[ok], px[ok]), weight[ok])
        votes = _blur(votes, max(1.0, 0.18 * r)) / r
        dark = np.clip((level - _blur(a, r * 0.45)) / 60 + 0.35, 0.1, 1.2)
        votes = votes * prior * inside * dark
        i = np.unravel_index(votes.argmax(), votes.shape)
        if votes[i] > best:
            best, best_xy = float(votes[i]), (box[0] + i[1] / k, box[1] + i[0] / k)
    return best_xy


def _eye_score(full: np.ndarray, x: float, y: float, r: float) -> float | None:
    r = max(16.0, r)
    c = full[max(0, int(y - r)):int(y + r), max(0, int(x - r)):int(x + r)]
    if min(c.shape) < 8:
        return None
    g = np.sort(_grad2(c.astype(np.float32)).ravel())
    return float(np.sqrt(g[-max(1, g.size // 10):].mean()))


def _fine(a: np.ndarray) -> np.ndarray:
    """Finest feather detail: energy between ~1 and ~2 px."""
    return (cv2.GaussianBlur(a, (0, 0), 0.7) - cv2.GaussianBlur(a, (0, 0), 1.4)) ** 2


def _noise_floor(full: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Sensor noise per brightness level, read off the smoothest parts of the frame."""
    a, t = full.astype(np.float32), 24
    grid = np.s_[t // 2::t, t // 2::t]
    e, mu = cv2.blur(_fine(a), (t, t))[grid].ravel(), cv2.blur(a, (t, t))[grid].ravel()
    level = np.arange(8, 256, 16)
    noise = np.array([np.percentile(q, 10) if (q := e[(mu >= v - 8) & (mu < v + 8)]).size >= 30 else np.nan
                      for v in level])
    ok = ~np.isnan(noise)
    return level[ok], noise[ok]


def _body_score(full, mask, k, box, eye, size) -> float | None:
    """Fine feather detail over the whole body, away from the eye. Geometric mean of
    detail relative to local contrast (ignores light and bold wing stripes) and detail
    relative to brightness in the best 40% (a soft body cannot hide behind a sharp head)."""
    pad = int(size * k * 0.05)
    x0, y0 = max(0, int(box[0] * k) - pad), max(0, int(box[1] * k) - pad)
    a = full[y0:int(box[3] * k) + pad, x0:int(box[2] * k) + pad].astype(np.float32)
    h, w = a.shape
    t = max(24, int(size * k * 0.03))
    m = cv2.resize(np.asarray(mask), (full.shape[1], full.shape[0]), interpolation=cv2.INTER_NEAREST)
    m = m[y0:y0 + h, x0:x0 + w].copy()
    edge = 2 * max(2, int(size * k * 0.012)) + 1
    m = cv2.erode(m, np.ones((edge, edge), np.uint8))
    if eye:
        cv2.circle(m, (int(eye[0] * k) - x0, int(eye[1] * k) - y0), int(size * k * 0.12), 0, -1)
    grid = np.s_[t // 2::t // 2, t // 2::t // 2]
    inside = cv2.erode(m, np.ones((t // 2, t // 2), np.uint8))[grid] > 0
    if inside.sum() < 12:
        return None
    fine, coarse, mu = (cv2.blur(v, (t, t))[grid][inside] for v in (
        _fine(a), (cv2.GaussianBlur(a, (0, 0), 2) - cv2.GaussianBlur(a, (0, 0), 6)) ** 2, a))
    level, noise = _noise_floor(full)
    n = np.interp(mu, level, noise) * 1.3 if level.size else 0.0
    fine = np.maximum(fine - n, 0)
    weight = np.sqrt(np.maximum(coarse - n * 0.5, 0))
    by_contrast = (weight * np.sqrt(fine / (coarse + 4))).sum() / (weight.sum() + 1e-6)
    by_light = np.sort(np.sqrt(fine) / (mu + 10))
    by_light = by_light[-max(1, int(by_light.size * 0.4)):].mean()
    return float(_BODY_SCALE * np.sqrt(by_contrast * by_light))


def _af_point(focus: dict | None, orientation, size: tuple[int, int]) -> tuple[float, float] | None:
    """The camera's AF point in pixels of the upright image."""
    if not (focus and focus.get("image_w") and focus.get("image_h")):
        return None
    nx, ny = orient.map_point([focus["x"] / focus["image_w"], focus["y"] / focus["image_h"]], orientation)
    return nx * size[0], ny * size[1]


def score_image(path: Path, orientation=None, focus: dict | None = None) -> dict:
    img, _ = load_scan_preview(path)
    img = orient.rotate_image(img, orientation)     # the detectors expect upright birds
    small = img.copy()
    small.thumbnail((_DETECT_SIDE, _DETECT_SIDE), Image.BILINEAR)
    full = np.asarray(img.convert("L"))
    k = img.size[0] / small.size[0]

    af = _af_point(focus, orientation, small.size)

    kp = None
    with _model_lock:
        bird = _detect(small, af)
        if bird:
            from app.core import ai_keypoint
            kp = ai_keypoint.detect_keypoints(small.crop(tuple(int(v) for v in bird["box"])))

    if not bird:
        body = None
        if af:
            r = max(img.size) * 0.04
            x, y = af[0] * k, af[1] * k
            tile = full[max(0, int(y - r)):int(y + r), max(0, int(x - r)):int(x + r)]
            if min(tile.shape) >= 8:
                body = float(np.sqrt(_grad2(tile.astype(np.float32)).mean()))
        return _result(None, body, "af", _to_sensor(af, small.size, orientation))

    x1, y1, x2, y2 = bird["box"]
    size = max(x2 - x1, y2 - y1)
    mask = Image.new("L", small.size)
    ImageDraw.Draw(mask).polygon([(float(px), float(py)) for px, py in bird["poly"]], fill=1)
    eye = eye_score = None
    if kp["best_eye_visibility"] >= _MIN_EYE_VISIBILITY:
        ex, ey = kp["left_eye"] if kp["left_eye_vis"] >= kp["right_eye_vis"] else kp["right_eye"]
        eye = _find_eye(small.convert("L"), mask, x1 + ex * (x2 - x1), y1 + ey * (y2 - y1), size)
        eye_score = _eye_score(full, eye[0] * k, eye[1] * k, size * k * _EYE_RADIUS)
    zoom = _to_sensor(eye or ((x1 + x2) / 2, (y1 + y2) / 2), small.size, orientation)
    return _result(eye_score, _body_score(full, mask, k, bird["box"], eye, size), "bird", zoom)


def _to_sensor(pt, size: tuple[int, int], orientation) -> list[float] | None:
    """Upright pixels → normalized sensor frame, how all points are stored."""
    return orient.unmap_point([pt[0] / size[0], pt[1] / size[1]], orientation) if pt else None


def _result(eye: float | None, body: float | None, source: str, zoom: list[float] | None = None) -> dict:
    total = None
    if eye is not None or body is not None:
        total = _EYE_WEIGHT * (eye or 0.0) + _BODY_WEIGHT * (body or 0.0)
    return {"eye_score": eye, "body_score": body, "clarity": total, "source": source, "zoom_xy": zoom}


def _rank(ext: str) -> int:
    return 0 if ext in RAW_EXTS else 1 if ext in JPEG_EXTS else 2 if ext in HEIF_EXTS else 9


def score_shots(
    shot_keys: list[str],
    on_progress: Callable[[int, int], None] | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    workers: int = 4,
) -> bool:
    """Score each shot once and store the result on all its files (ARW+HIF).
    Returns True if cancelled part-way (whatever finished is kept)."""
    def one(key: str) -> None:
        with tx() as conn:
            rows = [dict(r) for r in conn.execute(
                "SELECT path, ext, orientation, focus_point FROM photos WHERE shot_key=? AND deleted_at IS NULL",
                (key,),
            ).fetchall()]
        rows = sorted((r for r in rows if Path(r["path"]).is_file()), key=lambda r: _rank(r["ext"]))
        if not rows:
            return
        r = rows[0]
        try:
            focus = json.loads(r["focus_point"]) if r["focus_point"] else None
            s = score_image(Path(r["path"]), r["orientation"], focus)
        except Exception as e:
            print(f"clarity: {r['path']}: {type(e).__name__}: {e}")
            s = _result(None, None, "error")
        with tx() as conn:
            conn.execute(
                "UPDATE photos SET eye_score=?, body_score=?, clarity=?, clarity_source=?, clarity_at=?, "
                "zoom_xy=? "
                "WHERE shot_key=? AND deleted_at IS NULL",
                (s["eye_score"], s["body_score"], s["clarity"], s["source"], time.time(),
                 json.dumps(s["zoom_xy"]) if s["zoom_xy"] else None, key),
            )

    total = len(shot_keys)
    if on_progress:
        on_progress(0, total)
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futures = [ex.submit(one, k) for k in shot_keys]
        for i, fut in enumerate(as_completed(futures), 1):
            if is_cancelled and is_cancelled():
                for f in futures:
                    f.cancel()
                return True
            fut.result()
            if on_progress:
                on_progress(i, total)
    return False


def unscored_shots(folder_id: int) -> list[str]:
    with tx() as conn:
        return [r[0] for r in conn.execute(
            "SELECT shot_key FROM photos WHERE folder_id=? AND deleted_at IS NULL AND error IS NULL "
            "GROUP BY shot_key HAVING MAX(clarity_at) IS NULL ORDER BY MIN(shot_at) IS NULL, MIN(shot_at)",
            (folder_id,),
        ).fetchall()]


def relative_scores(d: dict, best: dict) -> dict:
    """Percent of the best eye / body in the group. The total is the weighted mean of
    those two, rounded down, so it is 100 only when both are. Mirrors clarity.js."""
    eye, body = (round(100 * d[c] / best[c]) if d.get(c) is not None and best.get(c) else None
                 for c in ("eye_score", "body_score"))
    total = None
    if eye is not None or body is not None:
        if not best.get("eye_score"):       # no eye visible in the whole group
            total = body
        elif not best.get("body_score"):
            total = eye
        else:
            total = (3 * (eye or 0) + (body or 0)) // 4
    return {"clarity": total, "eye_score": eye, "body_score": body}


def cluster_maxima(folder_id: int) -> dict[int, dict]:
    """Best raw scores per burst, for groups with at least two scored shots;
    top_rel is the highest relative total in the burst."""
    with tx() as conn:
        out = {r["cluster_id"]: dict(r) for r in conn.execute(
            "SELECT cluster_id, MAX(eye_score) AS eye_score, MAX(body_score) AS body_score, "
            "MAX(clarity) AS clarity FROM photos "
            "WHERE folder_id=? AND deleted_at IS NULL AND cluster_id IS NOT NULL AND clarity IS NOT NULL "
            "GROUP BY cluster_id HAVING COUNT(DISTINCT shot_key) > 1",
            (folder_id,),
        ).fetchall()}
        for r in conn.execute(
            "SELECT cluster_id, eye_score, body_score FROM photos "
            "WHERE folder_id=? AND deleted_at IS NULL AND cluster_id IS NOT NULL AND clarity IS NOT NULL",
            (folder_id,),
        ):
            best = out.get(r["cluster_id"])
            if best:
                best["top_rel"] = max(best.get("top_rel", 0), relative_scores(dict(r), best)["clarity"] or 0)
        return out


def update_cluster_best(conn, folder_id: int) -> None:
    """Point is_cluster_best at the highest total in each burst. Bursts with a shot
    not scored yet keep the sharpness-based choice made by _cluster_photos."""
    clusters: dict[int, dict[str, dict]] = {}
    for r in conn.execute(
        "SELECT cluster_id, shot_key, MAX(eye_score) AS eye_score, MAX(body_score) AS body_score, "
        "MAX(clarity) AS clarity, MAX(clarity_at) AS clarity_at, MAX(is_cluster_best) AS was "
        "FROM photos WHERE folder_id=? AND deleted_at IS NULL AND cluster_id IS NOT NULL "
        "GROUP BY cluster_id, shot_key ORDER BY MIN(shot_at), shot_key",
        (folder_id,),
    ):
        clusters.setdefault(r["cluster_id"], {})[r["shot_key"]] = dict(r)
    for cid, shots in clusters.items():
        if any(s["clarity_at"] is None for s in shots.values()):
            continue
        best = {c: max(s[c] or 0 for s in shots.values()) for c in ("eye_score", "body_score")}
        ranked = {k: (t, s["clarity"] or 0) for k, s in shots.items()
                  if (t := relative_scores(s, best)["clarity"]) is not None}
        if not ranked:
            continue
        top = max(ranked, key=ranked.get)    # equal totals: the higher raw score
        if [k for k, s in shots.items() if s["was"]] != [top]:
            conn.execute(
                "UPDATE photos SET is_cluster_best=(shot_key=?) "
                "WHERE folder_id=? AND cluster_id=? AND deleted_at IS NULL",
                (top, folder_id, cid),
            )
