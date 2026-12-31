"""Where on the bird is one shot clearly sharper than the others?

Lines similar shots up on the bird, compares the same patch of feathers in each
and outlines the patches where one shot is visibly ahead. Display only: nothing
here feeds the scores. Shots that cannot be lined up (bird moved, wings open)
are reported as such, never guessed at.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.core import clarity, orient
from app.core.decode import load_scan_preview

MAX_SHOTS = 9
_GAIN = 1.2            # how much finer a patch must be to count as visibly sharper
_MIN_INLIERS = 25
_MIN_OVERLAP = 0.85
_MAX_SHIFT = 0.08      # of the bird's size: how far a body part may have moved on its own
_MIN_MATCH = 0.5       # local similarity below this: not the same feathers (water, moved wing)
_MIN_DETAIL = 1.2      # weaker detail or darker patches are not visible on screen
_MIN_LIGHT = 18


def _prepare(path: Path, orientation, focus: dict | None, eye: list[float] | None) -> dict | None:
    """Detail map and matching features of one shot; `eye` is normalized, upright."""
    img = orient.rotate_image(load_scan_preview(path)[0], orientation)
    small = img.copy()
    small.thumbnail((clarity._DETECT_SIDE, clarity._DETECT_SIDE), Image.BILINEAR)
    with clarity._model_lock:
        bird = clarity._detect(small, clarity._af_point(focus, orientation, small.size))
    if not bird:
        return None
    g = np.asarray(img.convert("L")).astype(np.float32)
    h, w = g.shape
    k = w / small.size[0]
    box = [v * k for v in bird["box"]]
    size = max(box[2] - box[0], box[3] - box[1])
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [(np.asarray(bird["poly"]) * k).astype(np.int32)], 1)
    edge = 2 * int(size * 0.012) + 1
    mask = cv2.erode(mask, np.ones((edge, edge), np.uint8))

    t = max(24, int(size * 0.03))
    mu = cv2.blur(g, (t, t))
    level, noise = clarity._noise_floor(g)
    n = np.interp(mu, level, noise).astype(np.float32) * 1.3 if level.size else np.zeros_like(mu)
    fine = np.sqrt(np.maximum(cv2.blur(clarity._fine(g), (t, t)) - n, 0))

    half = cv2.resize(cv2.GaussianBlur(g, (0, 0), 1.5), None, fx=0.5, fy=0.5).astype(np.uint8)
    pts, desc = cv2.SIFT_create(4000).detectAndCompute(
        half, cv2.resize(mask, half.shape[::-1], interpolation=cv2.INTER_NEAREST))
    return {
        "shape": (h, w), "small": cv2.resize(g, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA).astype(np.uint8),
        "box": box, "size": size, "tile": t, "mask": mask,
        "eye": (eye[0] * w, eye[1] * h) if eye else None,
        "fine": fine, "noise": np.sqrt(n), "light": mu,
        "shape_band": cv2.GaussianBlur(g, (0, 0), 3) - cv2.GaussianBlur(g, (0, 0), 10),
        "pts": np.float32([p.pt for p in pts]).reshape(-1, 2) * 2, "desc": desc,
    }


def _align(ref: dict, other: dict) -> np.ndarray | None:
    """2x3 matrix taking points of `ref` to `other`, or None when the pose differs."""
    if ref["desc"] is None or other["desc"] is None or len(other["desc"]) < 2:
        return None
    pairs = [m[0] for m in cv2.BFMatcher().knnMatch(ref["desc"], other["desc"], k=2)
             if len(m) == 2 and m[0].distance < 0.75 * m[1].distance]
    if len(pairs) < _MIN_INLIERS:
        return None
    m, inliers = cv2.estimateAffinePartial2D(
        ref["pts"][[p.queryIdx for p in pairs]], other["pts"][[p.trainIdx for p in pairs]],
        ransacReprojThreshold=5)
    if m is None or int(inliers.sum()) < _MIN_INLIERS or not 0.9 < np.hypot(m[0, 0], m[1, 0]) < 1.1:
        return None
    both = (ref["mask"] > 0) & (_warp(other["mask"], m, ref["shape"]) > 0.5)
    return m if both.sum() >= _MIN_OVERLAP * max(1, (ref["mask"] > 0).sum()) else None


def _warp(a: np.ndarray, m: np.ndarray, shape: tuple[int, int]) -> np.ndarray:
    return cv2.warpAffine(a.astype(np.float32), m, shape[::-1], flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


def _follow(ref: dict, other: dict, m: np.ndarray) -> np.ndarray:
    """Per-pixel positions of `ref` in `other`: the overall fit plus small local moves,
    as a body turns a little while the head stays put."""
    h, w = ref["shape"]
    sh, sw = ref["small"].shape
    q = m.astype(np.float32).copy()
    q[:, 2] *= sw / w
    near = _warp(other["small"], q, (sh, sw)).clip(0, 255).astype(np.uint8)
    flow = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM).calc(ref["small"], near, None)
    flow = cv2.GaussianBlur(flow, (0, 0), 3)
    limit = _MAX_SHIFT * ref["size"] * sw / w
    flow *= np.minimum(1, limit / (np.hypot(flow[..., 0], flow[..., 1]) + 1e-6))[..., None]
    flow = cv2.resize(flow, (w, h), interpolation=cv2.INTER_LINEAR) * (w / sw)
    yy, xx = np.mgrid[:h, :w].astype(np.float32)
    x, y = xx + flow[..., 0], yy + flow[..., 1]
    return np.dstack([m[0, 0] * x + m[0, 1] * y + m[0, 2], m[1, 0] * x + m[1, 1] * y + m[1, 2]]).astype(np.float32)


def _similarity(a: np.ndarray, b: np.ndarray, t: int) -> np.ndarray:
    def mean(v):
        return cv2.blur(v, (3 * t, 3 * t))
    return mean(a * b) / np.sqrt(mean(a * a) * mean(b * b) + 1e-3)


def _importance(ref: dict) -> np.ndarray:
    """1 on the body beside the head, less far from it, least along the outline."""
    inner = cv2.distanceTransform(np.pad(ref["mask"], 1), cv2.DIST_L2, 5)[1:-1, 1:-1] / ref["size"]
    w = 0.15 + 0.85 * np.clip(inner / min(0.10, 0.5 * float(inner.max()) + 1e-6), 0, 1)   # slim birds: no all-edge body
    if ref["eye"]:
        h, wd = ref["shape"]
        yy, xx = np.ogrid[:h, :wd]
        d = np.hypot(xx - ref["eye"][0], yy - ref["eye"][1]) / ref["size"]
        w = w * (0.4 + 0.6 * np.exp(-(np.maximum(d - 0.2, 0) / 0.3) ** 2))
    return w


def _regions(gain: np.ndarray, weight: np.ndarray, where: np.ndarray, shape, tile: int) -> list[dict]:
    """Outlines of the clearly sharper patches, in the normalized frame of their own shot."""
    step = 4     # outlines need no more precision than this, and it is far quicker
    gain, weight, where, tile = gain[::step, ::step], weight[::step, ::step], where[::step, ::step], tile // step
    on = (gain > np.log(_GAIN)).astype(np.uint8)
    r = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (tile | 1, tile | 1))
    on = cv2.morphologyEx(cv2.morphologyEx(on, cv2.MORPH_OPEN, r), cv2.MORPH_CLOSE, r)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(on)
    out = []
    for i in range(1, count):
        x, y, w, h, area = stats[i]
        if area < 2 * tile * tile:
            continue
        s = np.s_[y:y + h, x:x + w]
        part = labels[s] == i
        lead = float(np.median(gain[s][part]))
        line = max(cv2.findContours(part.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0],
                   key=cv2.contourArea)
        line = cv2.approxPolyDP(line, tile * 0.08, True).reshape(-1, 2) + (x, y)
        pts = where[line[:, 1], line[:, 0]] / (shape[1], shape[0])
        out.append({
            "points": pts.round(4).tolist(),
            "center": ((pts.min(0) + pts.max(0)) / 2).round(4).tolist(),
            "gain": round((float(np.exp(lead)) - 1) * 100),
            "weight": round(float(weight[s][part].mean()), 2),
            "_rank": float(weight[s][part].sum()) * lead,
        })
    out.sort(key=lambda q: -q.pop("_rank"))
    return out


def compare(shots: list[dict]) -> list[dict]:
    """`shots`: dicts with path, orientation, focus, eye; best shot first. Per shot, in the
    same order: aligned, box (normalized x, y, w, h) and the regions where it is the sharpest."""
    with ThreadPoolExecutor(max_workers=3) as ex:
        prep = list(ex.map(lambda s: _prepare(Path(s["path"]), s["orientation"], s["focus"], s["eye"]), shots))
    out = [{"aligned": False, "box": None, "regions": []} for _ in shots]
    for o, p in zip(out, prep):
        if p:
            h, w = p["shape"]
            x1, y1, x2, y2 = p["box"]
            o["box"] = [x1 / w, y1 / h, (x2 - x1) / w, (y2 - y1) / h]

    # Line everything up on whichever of the first few shots fits the most others.
    best: tuple[int, dict[int, np.ndarray]] | None = None
    birds = [i for i, p in enumerate(prep) if p]
    for i in birds[:3]:
        fits = {j: m for j in birds if j != i and (m := _align(prep[i], prep[j])) is not None}
        if fits and (best is None or len(fits) > len(best[1])):
            best = (i, fits)
        if len(fits) == len(birds) - 1:
            break
    if best is None:
        return out

    i, mats = best
    ref = prep[i]
    h, w = ref["shape"]
    maps = {i: np.dstack(np.meshgrid(np.arange(w), np.arange(h))).astype(np.float32),
            **{j: _follow(ref, prep[j], m) for j, m in mats.items()}}
    ids = list(maps)
    ok = ref["mask"] > 0
    if ref["eye"]:
        eye = np.ones(ok.shape, np.uint8)
        cv2.circle(eye, tuple(int(v) for v in ref["eye"]), int(ref["size"] * 0.12), 0, -1)
        ok &= eye > 0
    level, seen, light = {}, np.zeros(ok.shape, np.float32), np.zeros(ok.shape, np.float32)
    for j in ids:
        fine, noise, mu, band, mask = (
            ref[c] if j == i else cv2.remap(prep[j][c].astype(np.float32), maps[j], None, cv2.INTER_LINEAR)
            for c in ("fine", "noise", "light", "shape_band", "mask"))
        ok &= mask > 0.5
        if j != i:
            ok &= _similarity(ref["shape_band"], band, ref["tile"]) > _MIN_MATCH
        level[j] = np.log((fine + 0.2 * noise + 1e-3) / (mu + 10))
        seen = np.maximum(seen, np.where(fine > 0.7 * noise, fine, 0))
        light = np.maximum(light, mu)
    ok &= (seen > _MIN_DETAIL) & (light > _MIN_LIGHT)
    weight = _importance(ref)
    for j in ids:
        lead = level[j] - np.max([level[q] for q in ids if q != j], axis=0)
        out[j]["aligned"] = True
        out[j]["regions"] = _regions(np.where(ok, lead, 0), weight, maps[j], prep[j]["shape"], ref["tile"])
    return out
