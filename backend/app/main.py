from __future__ import annotations

import io
import threading
from functools import lru_cache
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

from app.core import orient
from app.core.decode import load_preview, load_turbo_preview


def _normalize(folder: str | None) -> str | None:
    if not folder:
        return None
    return str(Path(folder).expanduser().resolve())

from app.config import API_PORT, SKILL_PRESETS, DEFAULT_SKILL, HEIF_EXTS, JPEG_EXTS, RAW_EXTS
from app.core.clarity import cluster_maxima, relative_scores, score_shots, update_cluster_best
from app.core.deleter import delete_photos, list_recent_batches, latest_undoable_batch, restore_batch
from app.core.exif_writer import write_xmp, clear_xmp
from app.core.file_mover import move_photos
from app.core.scanner import ScanProgress, scan_folder
from app.core.wakelock import WakeLock
from app.db.schema import init_db, tx


app = FastAPI(title="tailorbird", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def _startup() -> None:
    init_db()
    _recluster_after_shot_key_migration()
    _drop_old_clarity_scores()
    threading.Thread(target=_backfill_orientation, daemon=True).start()


def _backfill_orientation() -> None:
    """Photos scanned before the orientation column existed: read just the
    Orientation tag (one exiftool call per chunk) so portraits render upright
    without a rescan. Files not on disk right now stay NULL and retry next start."""
    import json as _json
    import subprocess
    from app.core.decode import preview_orientation
    from app.core.exif import EXIFTOOL_BIN
    with tx() as conn:
        rows = conn.execute(
            "SELECT id, path FROM photos WHERE orientation IS NULL AND deleted_at IS NULL"
        ).fetchall()
    todo = [(r["id"], r["path"]) for r in rows if Path(r["path"]).exists()]
    for i in range(0, len(todo), 200):
        chunk = todo[i:i + 200]
        try:
            res = subprocess.run(
                [EXIFTOOL_BIN, "-j", "-n", "-fast2", "-Orientation", *[p for _, p in chunk]],
                capture_output=True, text=True, timeout=300,
            )
            by_path = {d.get("SourceFile"): d.get("Orientation") for d in _json.loads(res.stdout or "[]")}
        except Exception:
            continue
        with tx() as conn:
            for pid, path in chunk:
                conn.execute("UPDATE photos SET orientation=? WHERE id=?",
                             (preview_orientation(Path(path), by_path.get(path)), pid))


def _recluster_after_shot_key_migration() -> None:
    """One-time: cluster_ids written before shot_key existed merged same-named
    files from different sub-folders (102MSDCF/104MSDCF…). Re-cluster the
    folders that have such name collisions; user_version marks it done."""
    from app.core.scanner import _cluster_photos
    with tx() as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 1:
            return
        folder_ids = [r[0] for r in conn.execute(
            """SELECT DISTINCT folder_id FROM photos
               WHERE deleted_at IS NULL
               GROUP BY folder_id, stem
               HAVING COUNT(DISTINCT shot_key) > 1"""
        ).fetchall()]
    for fid in folder_ids:
        _cluster_photos(fid)
    with tx() as conn:
        conn.execute("PRAGMA user_version = 1")


def _drop_old_clarity_scores() -> None:
    """One-time: the body score changed method, so scores from before cannot be
    compared with new ones. Clearing them makes the app compute them again."""
    with tx() as conn:
        if conn.execute("PRAGMA user_version").fetchone()[0] >= 2:
            return
        conn.execute("UPDATE photos SET eye_score=NULL, body_score=NULL, clarity=NULL, "
                     "clarity_source=NULL, clarity_at=NULL, zoom_xy=NULL WHERE clarity_at IS NOT NULL")
        conn.execute("PRAGMA user_version = 2")


_scan_state: dict = {"progress": ScanProgress(), "thread": None, "folder": None}
_scan_lock = threading.Lock()


class ScanReq(BaseModel):
    # Either scan a whole folder, or a subset of files within one. When `files`
    # is given, `folder` is optional (derived from the files' common parent).
    folder: Optional[str] = None
    files: Optional[list[str]] = None
    run_ai: bool = True
    turbo: bool = False  # thumbnails + EXIF only; implies no AI


@app.post("/api/scan")
def start_scan(req: ScanReq) -> dict:
    if not req.folder and not req.files:
        raise HTTPException(400, "either folder or files is required")
    with _scan_lock:
        prev = _scan_state.get("thread")
        if prev and prev.is_alive():
            raise HTTPException(409, "another scan is in progress")
        progress = ScanProgress(run_ai=req.run_ai and not req.turbo, turbo=req.turbo)
        _scan_state["progress"] = progress
        # Resolve the folder up front (from files' common parent if needed) so
        # /api/scan/status reports the right folder even mid-scan.
        _scan_state["folder"] = req.folder or _common_parent(req.files)

        def _runner() -> None:
            with WakeLock():
                try:
                    scan_folder(req.folder, progress=progress, files=req.files)
                except Exception as e:
                    progress.phase = "error"
                    progress.current_path = f"{type(e).__name__}: {e}"

        t = threading.Thread(target=_runner, daemon=True)
        _scan_state["thread"] = t
        t.start()
    return {"started": True, "folder": _scan_state.get("folder"), "files": len(req.files) if req.files else None}


def _common_parent(files: Optional[list[str]]) -> Optional[str]:
    if not files:
        return None
    import os
    try:
        common = os.path.commonpath([str(Path(f).expanduser().resolve()) for f in files])
        p = Path(common)
        return str(p if p.is_dir() else p.parent)
    except (ValueError, OSError):
        return None


@app.post("/api/pick-files")
def pick_files() -> dict:
    """Native multi-select file picker. Returns chosen file paths + their
    common parent folder."""
    import subprocess
    script = (
        'set theFiles to choose file with prompt "选择照片（可多选）" '
        'with multiple selections allowed\n'
        'set out to ""\n'
        'repeat with f in theFiles\n'
        '  set out to out & POSIX path of f & linefeed\n'
        'end repeat\n'
        'return out'
    )
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True, text=True, timeout=300,
        )
    except Exception as e:
        raise HTTPException(500, f"file picker failed: {e}")
    if result.returncode != 0:
        # User canceled.
        return {"files": [], "folder": None}
    paths = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    return {"files": paths, "folder": _common_parent(paths)}


@app.post("/api/scan/cancel")
def cancel_scan() -> dict:
    """Request the in-progress scan to stop at the next safe point. Photos
    already analyzed are kept; clustering/ratings still finalize on them."""
    p: ScanProgress = _scan_state["progress"]
    thread = _scan_state.get("thread")
    if not (thread and thread.is_alive()):
        return {"cancelled": False, "reason": "no scan in progress"}
    p.cancelled = True
    return {"cancelled": True}


@app.get("/api/scan/status")
def scan_status() -> dict:
    p: ScanProgress = _scan_state["progress"]
    return asdict(p) | {"folder": _scan_state.get("folder")}


@app.get("/api/photos")
def list_photos(
    folder: Optional[str] = None,
    min_sharpness: float = 0.0,
    only_cluster_best: bool = False,
    include_deleted: bool = False,
    cluster_id: Optional[int] = None,
    limit: int = 1000,
    offset: int = 0,
) -> dict:
    where = ["1=1"]
    params: list = []
    folder = _normalize(folder)
    if folder:
        where.append("photos.folder_id = (SELECT id FROM folders WHERE path=?)")
        params.append(folder)
    if not include_deleted:
        where.append("deleted_at IS NULL")
    if min_sharpness > 0:
        where.append("(subject_sharpness IS NOT NULL AND subject_sharpness >= ?)")
        params.append(min_sharpness)
    if only_cluster_best:
        where.append("is_cluster_best=1")
    if cluster_id is not None:
        where.append("cluster_id=?")
        params.append(cluster_id)
    sql = f"""
        SELECT id, path, stem, ext, width, height, shot_at, subject_sharpness,
               cluster_id, is_cluster_best, user_mark, thumb_path, error
        FROM photos
        WHERE {' AND '.join(where)}
        ORDER BY shot_at IS NULL, shot_at, id
        LIMIT ? OFFSET ?
    """
    with tx() as conn:
        rows = conn.execute(sql, [*params, limit, offset]).fetchall()
        total = conn.execute(
            f"SELECT COUNT(*) AS n FROM photos WHERE {' AND '.join(where)}", params
        ).fetchone()["n"]
    return {"total": total, "items": [dict(r) for r in rows]}


def _json_or_none(v):
    import json
    try:
        return json.loads(v) if v else None
    except ValueError:
        return None


def _clarity_fields(d: dict, best_of: dict[int, dict]) -> dict:
    """Raw scores plus *_rel (relative to the same burst); clarity_top marks its highest total."""
    best = best_of.get(d.get("cluster_id")) or {}
    rel = relative_scores(d, best)
    out = {"clarity_source": d.get("clarity_source"), "clarity_done": d.get("clarity_at") is not None}
    for c in ("clarity", "eye_score", "body_score"):
        out[c] = d.get(c)
        out[c + "_rel"] = rel[c]
    out["clarity_top"] = rel["clarity"] is not None and rel["clarity"] == best.get("top_rel")
    return out


class ClarityReq(BaseModel):
    photo_ids: list[int]


@app.post("/api/clarity")
def clarity_for_photos(req: ClarityReq) -> dict:
    """Scores for a few photos (compare view); computes only the missing ones."""
    if len(req.photo_ids) > 60:
        raise HTTPException(400, "too many photos")
    ph = ",".join("?" * len(req.photo_ids))
    sql = ("SELECT id, shot_key, eye_score, body_score, clarity, clarity_source, clarity_at, zoom_xy "
           f"FROM photos WHERE id IN ({ph}) AND deleted_at IS NULL")
    with tx() as conn:
        missing = {r["shot_key"] for r in conn.execute(sql, req.photo_ids) if r["clarity_at"] is None}
    if missing:
        score_shots(sorted(missing))
    with tx() as conn:
        rows = conn.execute(sql, req.photo_ids).fetchall()
        zoom = {r["id"]: orient.map_point(_json_or_none(r["zoom_xy"]),
                                          _pick_render_row(conn, r["id"], "orientation")["orientation"])
                for r in rows}
    return {"computed": len(missing), "items": [
        {"primary_id": r["id"], "zoom_xy": zoom[r["id"]],
         **{c: r[c] for c in ("eye_score", "body_score", "clarity", "clarity_source")}}
        for r in rows
    ]}


@app.post("/api/clarity/diff")
def clarity_diff(req: ClarityReq) -> dict:
    """Compare view: outlines of where each shot is clearly sharper than the others."""
    from app.core import diff

    ids = list(dict.fromkeys(req.photo_ids))
    if not 2 <= len(ids) <= diff.MAX_SHOTS:
        raise HTTPException(400, f"pick 2 to {diff.MAX_SHOTS} photos")
    scored = {i["primary_id"]: i for i in clarity_for_photos(ClarityReq(photo_ids=ids))["items"]}
    shots = []
    with tx() as conn:
        for pid in ids:
            row = _pick_render_row(conn, pid, "path, orientation, focus_point") if pid in scored else None
            if not row or not Path(row["path"]).is_file():
                continue
            s = scored[pid]
            shots.append({"id": pid, "total": s["clarity"] or 0, "path": row["path"],
                          "orientation": row["orientation"], "focus": _json_or_none(row["focus_point"]),
                          "eye": s["zoom_xy"] if s["eye_score"] is not None else None})
    shots.sort(key=lambda s: -s["total"])
    try:
        items = diff.compare(shots) if len(shots) > 1 else []
    except Exception as e:
        raise HTTPException(500, f"diff failed: {type(e).__name__}: {e}")
    return {"items": [{"primary_id": s["id"], **r} for s, r in zip(shots, items)]}


class ClarityFolderReq(BaseModel):
    folder: str


@app.post("/api/clarity/folder")
def clarity_for_folder(req: ClarityFolderReq) -> dict:
    """Score every shot of a folder that has no eye/body score yet. Progress
    and cancel go through /api/scan/status and /api/scan/cancel."""
    from app.core.scanner import score_clarity

    folder = _normalize(req.folder)
    with tx() as conn:
        row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
    if not row:
        raise HTTPException(404, "folder not found")
    fid = row["id"]
    with _scan_lock:
        prev = _scan_state.get("thread")
        if prev and prev.is_alive():
            raise HTTPException(409, "another scan/AI is in progress")
        progress = ScanProgress(run_ai=False, phase="scoring")
        _scan_state["progress"] = progress
        _scan_state["folder"] = folder

        def _runner() -> None:
            with WakeLock():
                try:
                    progress.phase = "cancelled" if score_clarity(fid, progress) else "done"
                except Exception as e:
                    progress.phase = "error"
                    progress.current_path = f"{type(e).__name__}: {e}"

        t = threading.Thread(target=_runner, daemon=True)
        _scan_state["thread"] = t
        t.start()
    return {"started": True}


@app.get("/api/similar-groups")
def similar_groups(folder: Optional[str] = None, threshold: int = 16) -> dict:
    """Visually similar photo groups across the whole folder (ignoring time).
    Returns shot-shaped items grouped into clusters of size >= 2."""
    from app.core.similar import find_similar_groups
    folder = _normalize(folder)
    if not folder:
        return {"groups": [], "threshold": threshold}
    with tx() as conn:
        row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
    if not row:
        return {"groups": [], "threshold": threshold}
    raw_groups = find_similar_groups(row["id"], threshold)
    import json as _json
    def _maybe_json(v):
        if not v: return None
        try: return _json.loads(v)
        except Exception: return None
    out_groups = []
    for g in raw_groups:
        items = []
        for s in g["shots"]:
            formats = sorted({e.replace(".", "").upper() for e in s["exts_list"]})
            items.append({
                "primary_id": s["primary_id"],
                "stem": s["stem"],
                "formats": formats,
                "member_ids": s["member_ids_list"],
                "shot_at": s["shot_at"],
                "subject_sharpness": s["subj_sharp"],
                "eye_sharpness": s["eye_sharp"],
                "aesthetic_score": s["aes"],
                "bird_confidence": s["conf"],
                "bird_bbox": orient.map_bbox(_maybe_json(s.get("bird_bbox")), s.get("orientation")),
                "eye_xy": orient.map_point(_maybe_json(s.get("eye_xy")), s.get("orientation")),
                "rating": s["rating"],
                "pick": bool(s["pick"]),
                "is_flying": bool(s["is_flying"]),
                "is_over": bool(s["is_over"]),
                "is_under": bool(s["is_under"]),
                "focus_weight": s["focus_weight"],
                "eye_visibility": s["eye_visibility"],
                "cluster_id": s["cluster_id"],
                "is_cluster_best": bool(s["is_cluster_best"]),
            })
        out_groups.append({"size": g["size"], "shots": items})
    with tx() as conn:
        unscored = conn.execute(
            "SELECT COUNT(DISTINCT shot_key) FROM photos WHERE folder_id=? AND deleted_at IS NULL "
            "AND analyzed_at IS NOT NULL AND phash IS NULL AND error IS NULL",
            (row["id"],),
        ).fetchone()[0]
    return {"groups": out_groups, "threshold": threshold, "unscored": unscored}


@app.get("/api/clusters")
def list_clusters(folder: Optional[str] = None) -> dict:
    where = ["deleted_at IS NULL", "cluster_id IS NOT NULL"]
    params: list = []
    folder = _normalize(folder)
    if folder:
        where.append("folder_id = (SELECT id FROM folders WHERE path=?)")
        params.append(folder)
    sql = f"""
        SELECT cluster_id, COUNT(*) AS size,
               MIN(shot_at) AS earliest,
               MAX(subject_sharpness) AS best_score
        FROM photos
        WHERE {' AND '.join(where)}
        GROUP BY cluster_id
        HAVING size > 1
        ORDER BY earliest
    """
    with tx() as conn:
        rows = conn.execute(sql, params).fetchall()
    return {"clusters": [dict(r) for r in rows]}


@app.get("/api/shots")
def list_shots(
    folder: Optional[str] = None,
    min_sharpness: float = 0.0,
    only_cluster_best: bool = False,
    cluster_id: Optional[int] = None,
    tag_ids: Optional[str] = None,    # comma-separated tag ids
    tag_mode: str = "or",             # 'or' | 'and'
    untagged: bool = False,           # only return shots where no sibling has any tag
    # ── Virtual status filters (post-aggregation; pass none to skip) ──
    # comma-separated; OR-combined across values. examples:
    #   ratings=3,2  → keep 3-star or 2-star shots
    #   ratings=-1   → keep "no bird" shots
    ratings: Optional[str] = None,
    pick: Optional[bool] = None,
    is_flying: Optional[bool] = None,
    is_over: Optional[bool] = None,
    is_under: Optional[bool] = None,
    # focus_state: 'best' (focus_weight >= 1.05) | 'off' (< 0.8) | None
    focus_state: Optional[str] = None,
    # Sort: one of shot_at|rating|iso|focal_length|f_number|subject_sharpness|
    # eye_sharpness|aesthetic_score|bird_confidence; sort_order asc|desc.
    sort_by: str = "shot_at",
    sort_order: str = "asc",
    limit: int = -1,                  # -1 = no limit (SQLite semantics)
    offset: int = 0,
) -> dict:
    """Return one entry per shot (grouped by shot_key = path minus extension).

    If tag_ids is given, shots are filtered so they have at least one (or-mode)
    or all (and-mode) of the given tags on any sibling photo. Works across
    folders when `folder` is omitted."""
    folder = _normalize(folder)
    where = ["deleted_at IS NULL"]
    params: list = []
    if folder:
        where.append("folder_id = (SELECT id FROM folders WHERE path=?)")
        params.append(folder)
    if cluster_id is not None:
        where.append("cluster_id=?")
        params.append(cluster_id)
    tag_id_list: list[int] = []
    if tag_ids:
        try:
            tag_id_list = [int(x) for x in tag_ids.split(",") if x.strip()]
        except ValueError:
            raise HTTPException(400, "tag_ids must be comma-separated integers")
    if untagged:
        where.append(
            """shot_key NOT IN (
                SELECT p2.shot_key FROM photos p2
                JOIN photo_tags pt ON pt.photo_id = p2.id
                WHERE p2.deleted_at IS NULL
            )"""
        )
    if tag_id_list:
        # For AND-mode we need to know which descendant set satisfies each
        # requested tag, so expand them per-tag (not as a flat union).
        with tx() as _conn:
            per_tag_descendants: list[set[int]] = [
                _descendant_tag_ids(_conn, [tid]) for tid in tag_id_list
            ]
        if tag_mode == "and":
            # For each requested tag (with its descendants), the shot must have
            # at least one photo_tags row pointing into that set.
            for desc_set in per_tag_descendants:
                if not desc_set:
                    where.append("0")  # impossible
                    continue
                ph = ",".join(["?"] * len(desc_set))
                where.append(
                    f"""shot_key IN (
                        SELECT p2.shot_key FROM photos p2
                        JOIN photo_tags pt ON pt.photo_id = p2.id
                        WHERE pt.tag_id IN ({ph}) AND p2.deleted_at IS NULL
                    )"""
                )
                params.extend(list(desc_set))
        else:
            # OR-mode: shot is included if any of the descendants of any
            # requested tag is attached.
            all_desc: set[int] = set()
            for s in per_tag_descendants:
                all_desc |= s
            if all_desc:
                ph = ",".join(["?"] * len(all_desc))
                where.append(
                    f"""shot_key IN (
                        SELECT p2.shot_key FROM photos p2
                        JOIN photo_tags pt ON pt.photo_id = p2.id
                        WHERE pt.tag_id IN ({ph}) AND p2.deleted_at IS NULL
                    )"""
                )
                params.extend(list(all_desc))

    # Whitelist sort columns to prevent SQL injection
    _SORT_COLS = {
        "shot_at", "rating", "iso", "focal_length", "f_number",
        "subject_sharpness", "eye_sharpness", "aesthetic_score", "bird_confidence",
        "clarity", "eye_score", "body_score",
    }
    sort_col = sort_by if sort_by in _SORT_COLS else "shot_at"
    sort_dir = "DESC" if str(sort_order).lower() == "desc" else "ASC"
    # NULL last in both directions; secondary sort by primary_id for stability
    order_clause = f"{sort_col} IS NULL, {sort_col} {sort_dir}, primary_id"

    sql = f"""
        SELECT
            stem,
            MIN(id) AS primary_id,
            GROUP_CONCAT(id) AS member_ids,
            GROUP_CONCAT(ext) AS exts,
            MIN(shot_at) AS shot_at,
            MAX(subject_sharpness) AS subject_sharpness,
            MAX(eye_sharpness) AS eye_sharpness,
            MAX(eye_score) AS eye_score,
            MAX(body_score) AS body_score,
            MAX(clarity) AS clarity,
            MAX(clarity_source) AS clarity_source,
            MAX(clarity_at) AS clarity_at,
            MAX(zoom_xy) AS zoom_xy,
            MAX(aesthetic_score) AS aesthetic_score,
            MAX(bird_confidence) AS bird_confidence,
            MAX(bird_bbox) AS bird_bbox,
            MAX(eye_xy) AS eye_xy,
            MAX(orientation) AS orientation,
            MAX(rating) AS rating,
            MAX(pick) AS pick,
            MAX(is_flying) AS is_flying,
            MAX(is_over) AS is_over,
            MAX(is_under) AS is_under,
            MAX(focus_weight) AS focus_weight,
            MAX(eye_visibility) AS eye_visibility,
            MAX(iso) AS iso,
            MAX(f_number) AS f_number,
            MAX(focal_length) AS focal_length,
            MAX(cluster_id) AS cluster_id,
            MAX(is_cluster_best) AS is_cluster_best,
            MAX(user_mark) AS user_mark
        FROM photos
        WHERE {' AND '.join(where)}
        GROUP BY shot_key
        ORDER BY {order_clause}
        LIMIT ? OFFSET ?
    """
    with tx() as conn:
        if folder:
            folder_row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
            if folder_row:
                _reconcile_missing_files(conn, folder_row["id"])
                # Compare / pick view may have scored shots, or the best one was deleted.
                update_cluster_best(conn, folder_row["id"])
        rows = conn.execute(sql, [*params, limit, offset]).fetchall()
        # Cluster ids are only unique within a folder.
        best_of = cluster_maxima(folder_row["id"]) if folder and folder_row else {}
        # Fetch tags for every photo in this page's shots in one shot.
        all_member_ids: list[int] = []
        for r in rows:
            all_member_ids.extend(int(x) for x in r["member_ids"].split(","))
        tags_by_photo: dict[int, list[dict]] = {}
        # Chunked: SQLite caps bound variables per statement (32766 by default),
        # which a big ARW+HIF folder can exceed.
        for i in range(0, len(all_member_ids), 10000):
            chunk = all_member_ids[i:i + 10000]
            placeholders = ",".join(["?"] * len(chunk))
            tag_rows = conn.execute(
                f"""SELECT pt.photo_id, t.id, t.name, t.color
                    FROM photo_tags pt JOIN tags t ON t.id = pt.tag_id
                    WHERE pt.photo_id IN ({placeholders})""",
                chunk,
            ).fetchall()
            for tr in tag_rows:
                tags_by_photo.setdefault(tr["photo_id"], []).append(
                    {"id": tr["id"], "name": tr["name"], "color": tr["color"]}
                )
        # For thumbnail we prefer the ARW member's thumb (most accurate preview)
        items = []
        for r in rows:
            d = dict(r)
            member_ids = [int(x) for x in d["member_ids"].split(",")]
            exts = d["exts"].split(",")
            # Pick primary: prefer .arw, then .hif, then anything
            order = {".arw": 0, ".hif": 1, ".heif": 1, ".heic": 1, ".jpg": 2, ".jpeg": 2}
            pairs = sorted(zip(exts, member_ids), key=lambda p: order.get(p[0], 9))
            primary_ext = pairs[0][0]
            primary_id = pairs[0][1]
            formats = sorted({e.replace(".", "").upper() for e in exts})
            if (
                min_sharpness > 0
                and (d["subject_sharpness"] is None or d["subject_sharpness"] < min_sharpness)
            ):
                continue
            if only_cluster_best and not d["is_cluster_best"]:
                continue
            # Virtual status filters
            if ratings:
                wanted = {int(x) for x in ratings.split(",") if x.strip().lstrip("-").isdigit()}
                r = d["rating"]
                if (r is None and -2 not in wanted) or (r is not None and r not in wanted):
                    continue
            if pick is not None and bool(d["pick"]) != pick:
                continue
            if is_flying is not None and bool(d["is_flying"]) != is_flying:
                continue
            if is_over is not None and bool(d["is_over"]) != is_over:
                continue
            if is_under is not None and bool(d["is_under"]) != is_under:
                continue
            if focus_state:
                fw = d["focus_weight"]
                if focus_state == "best":
                    if fw is None or fw < 1.05: continue
                elif focus_state == "off":
                    if fw is None or fw >= 0.8: continue
            import json as _json
            def _maybe_json(v):
                if not v: return None
                try: return _json.loads(v)
                except Exception: return None
            # Dedup tags across siblings (ARW + HIF should have the same tags,
            # but be defensive in case they drift).
            seen_tag_ids: set[int] = set()
            shot_tags: list[dict] = []
            for mid in member_ids:
                for t in tags_by_photo.get(mid, []):
                    if t["id"] not in seen_tag_ids:
                        seen_tag_ids.add(t["id"])
                        shot_tags.append(t)
            items.append(
                {
                    "primary_id": primary_id,
                    "stem": d["stem"],
                    "formats": formats,
                    "member_ids": member_ids,
                    "tags": shot_tags,
                    "shot_at": d["shot_at"],
                    "subject_sharpness": d["subject_sharpness"],
                    "eye_sharpness": d["eye_sharpness"],
                    **_clarity_fields(d, best_of),
                    "zoom_xy": orient.map_point(_maybe_json(d["zoom_xy"]), d["orientation"]),
                    "aesthetic_score": d["aesthetic_score"],
                    "bird_confidence": d["bird_confidence"],
                    "bird_bbox": orient.map_bbox(_maybe_json(d["bird_bbox"]), d["orientation"]),
                    "eye_xy": orient.map_point(_maybe_json(d["eye_xy"]), d["orientation"]),
                    "rating": d["rating"],
                    "pick": bool(d["pick"]),
                    "is_flying": bool(d["is_flying"]),
                    "is_over": bool(d["is_over"]),
                    "is_under": bool(d["is_under"]),
                    "focus_weight": d["focus_weight"],
                    "eye_visibility": d["eye_visibility"],
                    "iso": d["iso"],
                    "f_number": d["f_number"],
                    "focal_length": d["focal_length"],
                    "cluster_id": d["cluster_id"],
                    "is_cluster_best": bool(d["is_cluster_best"]),
                    "user_mark": d["user_mark"],
                }
            )
    return {"total": len(items), "items": items}


# Rank for picking the best render source among siblings sharing a stem.
# Counter-intuitive: ARW wins because rawpy.extract_thumb pulls Sony's full-res
# in-camera Fine JPEG embedded in the ARW (~500 ms full pipeline). HIF requires
# decoding the entire 60 MP 10-bit HDR image (~2200 ms — 3-4× slower) and Sony
# doesn't embed a preview thumbnail. JPG decode matches ARW's embedded path.
_RENDER_RANK = {
    **{e: 0 for e in RAW_EXTS},
    **{e: 1 for e in JPEG_EXTS},
    **{e: 2 for e in HEIF_EXTS},
}


def _pick_render_row(conn, photo_id: int, columns: str) -> dict | None:
    """Return the DB row to actually render for `photo_id`, picking the
    fastest-decoding sibling when one exists (see _RENDER_RANK)."""
    self_row = conn.execute(
        f"SELECT id, shot_key, ext, {columns} FROM photos WHERE id=?",
        (photo_id,),
    ).fetchone()
    if not self_row:
        return None
    sibs = conn.execute(
        f"""SELECT id, shot_key, ext, {columns} FROM photos
            WHERE shot_key=? AND id!=? AND deleted_at IS NULL""",
        (self_row["shot_key"], photo_id),
    ).fetchall()
    best = self_row
    best_rank = _RENDER_RANK.get(self_row["ext"], 9)
    for s in sibs:
        r = _RENDER_RANK.get(s["ext"], 9)
        if r < best_rank:
            best, best_rank = s, r
    return best


@app.get("/api/thumb/{photo_id}")
def get_thumb(photo_id: int):
    with tx() as conn:
        row = _pick_render_row(conn, photo_id, "thumb_path, orientation")
    if not row or not row["thumb_path"]:
        raise HTTPException(404, "thumbnail missing")
    p = Path(row["thumb_path"])
    if not p.exists():
        raise HTTPException(404, "thumbnail file missing on disk")
    o = orient.norm(row["orientation"])
    if o == 1:
        return FileResponse(p, media_type="image/webp")
    return Response(_rotated_thumb(str(p), o), media_type="image/webp",
                    headers={"Cache-Control": "public, max-age=86400"})


@lru_cache(maxsize=4000)
def _rotated_thumb(path: str, o: int) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    with Image.open(path) as im:
        orient.rotate_image(im, o).save(buf, "WEBP", quality=82)
    return buf.getvalue()


@app.get("/api/photo/{photo_id}/detail")
def get_photo_detail(photo_id: int) -> dict:
    """All per-file fields including focus_point JSON for overlay rendering."""
    with tx() as conn:
        row = conn.execute(
            """SELECT id, path, stem, ext, width, height, shot_at, subject_sharpness,
                      eye_sharpness, aesthetic_score, bird_confidence, bird_bbox, eye_xy,
                      eye_visibility, focus_point, focus_weight, is_flying,
                      is_over, is_under, rating, pick,
                      iso, f_number, exposure_time, focal_length, lens_model, camera_model,
                      cluster_id, is_cluster_best, user_mark, error, orientation, folder_id,
                      eye_score, body_score, clarity, clarity_source, clarity_at
               FROM photos WHERE id=?""",
            (photo_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "photo not found")
    d = dict(row)
    d.update(_clarity_fields(d, cluster_maxima(d["folder_id"])))
    import json
    for k in ("bird_bbox", "eye_xy", "focus_point"):
        if d.get(k):
            try: d[k] = json.loads(d[k])
            except Exception: pass
    # Render orientation comes from the sibling actually displayed (see _pick_render_row)
    with tx() as conn:
        rr = _pick_render_row(conn, photo_id, "orientation")
    o = orient.norm(rr["orientation"] if rr else d.get("orientation"))
    if isinstance(d.get("focus_point"), dict):
        d["focus_point"] = orient.map_focus(d["focus_point"], o, (d.get("width"), d.get("height")))
    d["bird_bbox"] = orient.map_bbox(d.get("bird_bbox"), o)
    d["eye_xy"] = orient.map_point(d.get("eye_xy"), o)
    if orient.swaps_axes(o):
        d["width"], d["height"] = d.get("height"), d.get("width")
    d["orientation"] = o
    return d


@app.get("/api/full/{photo_id}")
def get_full(photo_id: int, max_side: int = 2400, quick: bool = False):
    """Return a JPEG preview. Uses the cached medium preview when available
    (avoiding RAW decode entirely); otherwise decodes on demand. `quick` serves
    the camera's small embedded preview, a placeholder until the big one loads."""
    with tx() as conn:
        row = _pick_render_row(conn, photo_id, "path, medium_path, orientation")
    if not row:
        raise HTTPException(404, "photo not found")
    o = orient.norm(row["orientation"])

    if row["medium_path"] and o == 1:
        mp = Path(row["medium_path"])
        if mp.exists():
            return FileResponse(mp, media_type="image/jpeg",
                                headers={"Cache-Control": "public, max-age=86400"})

    p = Path(row["path"])
    if not p.exists():
        raise HTTPException(404, "file missing on disk")
    try:
        img = load_turbo_preview(p)[0] if quick else load_preview(p)
    except Exception as e:
        raise HTTPException(500, f"decode failed: {type(e).__name__}: {e}")
    if max(img.size) > max_side:
        scale = max_side / max(img.size)
        img = img.resize((int(img.size[0] * scale), int(img.size[1] * scale)))
    img = orient.rotate_image(img, o)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=88)
    # Not StreamingResponse(buf): iterating a BytesIO splits the JPEG at every
    # newline byte, ~17k chunks and over a second per image.
    return Response(buf.getvalue(), media_type="image/jpeg",
                    headers={"Cache-Control": "public, max-age=86400"})


class DeleteReq(BaseModel):
    photo_ids: list[int]
    pair_with_sidecar: bool = True
    mode: str = "trash"          # "trash" or "move"
    subfolder_name: str = "ToReview"


@app.post("/api/delete")
def delete(req: DeleteReq) -> dict:
    if not req.photo_ids:
        raise HTTPException(400, "no photo_ids provided")
    if req.mode == "move":
        return move_photos(req.photo_ids, subfolder_name=req.subfolder_name,
                           pair_with_sidecar=req.pair_with_sidecar)
    return delete_photos(req.photo_ids, pair_with_sidecar=req.pair_with_sidecar)


class UndoReq(BaseModel):
    batch_id: Optional[str] = None   # omit to undo the most recent un-restored batch


@app.post("/api/undo")
def undo(req: UndoReq) -> dict:
    """Undo a move/delete batch: moves files back to their original path and
    un-marks them as deleted. Repeated calls with no batch_id walk further
    back through history, one batch at a time."""
    batch_id = req.batch_id or latest_undoable_batch()
    if not batch_id:
        raise HTTPException(404, "没有可撤销的操作")
    return restore_batch(batch_id)


class WriteXmpReq(BaseModel):
    photo_ids: list[int]


@app.post("/api/exif/write")
def exif_write(req: WriteXmpReq) -> dict:
    """Write tailorbird's rating/label to original files (XMP, in-place)."""
    return write_xmp(req.photo_ids)


@app.post("/api/exif/clear")
def exif_clear(req: WriteXmpReq) -> dict:
    return clear_xmp(req.photo_ids)


# ---------------- Tags ----------------

class TagCreateReq(BaseModel):
    name: str
    color: Optional[str] = None
    is_favorite: bool = False
    parent_id: Optional[int] = None


class TagPatchReq(BaseModel):
    name: Optional[str] = None
    color: Optional[str] = None
    is_favorite: Optional[bool] = None
    parent_id: Optional[int] = None  # use -1 sentinel to set NULL


class PhotoTagsBatchReq(BaseModel):
    photo_ids: list[int]
    add_tag_ids: list[int] = []
    remove_tag_ids: list[int] = []
    add_tag_names: list[str] = []  # creates if missing; supports "A/B/C" path syntax


def _descendant_tag_ids(conn, tag_ids: list[int]) -> set[int]:
    """Return tag_ids ∪ all transitive descendants via recursive CTE."""
    if not tag_ids:
        return set()
    placeholders = ",".join(["?"] * len(tag_ids))
    rows = conn.execute(
        f"""WITH RECURSIVE d(id) AS (
                SELECT id FROM tags WHERE id IN ({placeholders})
                UNION
                SELECT t.id FROM tags t JOIN d ON t.parent_id = d.id
            ) SELECT id FROM d""",
        tag_ids,
    ).fetchall()
    return {r[0] for r in rows}


def _ancestor_tag_ids(conn, tag_id: int) -> list[int]:
    """Return [tag_id, parent, grandparent, ...] for one tag, leaf-first."""
    out: list[int] = []
    seen: set[int] = set()
    cur: int | None = tag_id
    while cur is not None and cur not in seen:
        seen.add(cur)
        out.append(cur)
        row = conn.execute("SELECT parent_id FROM tags WHERE id = ?", (cur,)).fetchone()
        cur = row["parent_id"] if row else None
    return out


def _resolve_tag_path(conn, path: str, *, create_missing: bool = True) -> int | None:
    """Resolve a slash-separated path like "鸟类/水鸟/白鹭" to a leaf tag id,
    creating intermediates as needed. Returns the leaf id, or None on empty."""
    import time
    parts = [p.strip() for p in path.split("/") if p.strip()]
    if not parts:
        return None
    parent_id: int | None = None
    for i, name in enumerate(parts):
        # Look up by (name, parent_id) — siblings under same parent share a namespace.
        if parent_id is None:
            row = conn.execute(
                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE AND parent_id IS NULL",
                (name,),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE AND parent_id = ?",
                (name, parent_id),
            ).fetchone()
        if row:
            parent_id = row["id"]
        elif create_missing:
            # Names are globally unique (UNIQUE constraint). When the same leaf name
            # appears under different parents we suffix to disambiguate.
            actual_name = name
            tries = 0
            while True:
                try:
                    cur = conn.execute(
                        "INSERT INTO tags (name, parent_id, created_at) VALUES (?, ?, ?)",
                        (actual_name, parent_id, time.time()),
                    )
                    parent_id = cur.lastrowid
                    break
                except Exception:
                    tries += 1
                    if tries > 50:
                        raise
                    # name collision: append disambig suffix
                    actual_name = f"{name} ({tries})"
        else:
            return None
    return parent_id


def _expand_to_siblings(conn, photo_ids: list[int]) -> list[int]:
    """Given primary photo_ids, return ids of all live siblings (same shot_key)."""
    if not photo_ids:
        return []
    placeholders = ",".join(["?"] * len(photo_ids))
    rows = conn.execute(
        f"""SELECT DISTINCT p2.id
            FROM photos p1 JOIN photos p2
              ON p1.shot_key = p2.shot_key
            WHERE p1.id IN ({placeholders}) AND p2.deleted_at IS NULL""",
        photo_ids,
    ).fetchall()
    return [r[0] for r in rows]


@app.get("/api/tags")
def list_tags() -> dict:
    with tx() as conn:
        rows = conn.execute(
            """SELECT t.id, t.name, t.color, t.is_favorite, t.parent_id, t.created_at,
                      COUNT(pt.photo_id) AS usage_count
               FROM tags t LEFT JOIN photo_tags pt ON pt.tag_id = t.id
               GROUP BY t.id
               ORDER BY t.is_favorite DESC, t.name COLLATE NOCASE"""
        ).fetchall()
    return {"tags": [dict(r) for r in rows]}


@app.post("/api/tags")
def create_tag(req: TagCreateReq) -> dict:
    import time
    name = req.name.strip()
    if not name:
        raise HTTPException(400, "name is empty")
    with tx() as conn:
        row = conn.execute("SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
        if row:
            tid = row["id"]
            if req.color is not None or req.is_favorite or req.parent_id is not None:
                conn.execute(
                    "UPDATE tags SET color = COALESCE(?, color), is_favorite = MAX(is_favorite, ?), parent_id = COALESCE(?, parent_id) WHERE id = ?",
                    (req.color, 1 if req.is_favorite else 0, req.parent_id, tid),
                )
        else:
            cur = conn.execute(
                "INSERT INTO tags (name, color, is_favorite, parent_id, created_at) VALUES (?, ?, ?, ?, ?)",
                (name, req.color, 1 if req.is_favorite else 0, req.parent_id, time.time()),
            )
            tid = cur.lastrowid
        out = dict(conn.execute(
            "SELECT id, name, color, is_favorite, parent_id, created_at FROM tags WHERE id = ?", (tid,)
        ).fetchone())
    return out


@app.patch("/api/tags/{tag_id}")
def patch_tag(tag_id: int, req: TagPatchReq) -> dict:
    with tx() as conn:
        if conn.execute("SELECT 1 FROM tags WHERE id = ?", (tag_id,)).fetchone() is None:
            raise HTTPException(404, "tag not found")
        if req.name is not None:
            new_name = req.name.strip()
            if not new_name:
                raise HTTPException(400, "name is empty")
            dup = conn.execute(
                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE AND id <> ?",
                (new_name, tag_id),
            ).fetchone()
            if dup:
                raise HTTPException(409, f"tag name already exists (id={dup['id']})")
            conn.execute("UPDATE tags SET name = ? WHERE id = ?", (new_name, tag_id))
        if req.color is not None:
            conn.execute("UPDATE tags SET color = ? WHERE id = ?", (req.color, tag_id))
        if req.is_favorite is not None:
            conn.execute("UPDATE tags SET is_favorite = ? WHERE id = ?", (1 if req.is_favorite else 0, tag_id))
        if req.parent_id is not None:
            # -1 sentinel = set to NULL (move to root)
            new_parent = None if req.parent_id == -1 else req.parent_id
            if new_parent is not None:
                if new_parent == tag_id:
                    raise HTTPException(400, "tag cannot be its own parent")
                if conn.execute("SELECT 1 FROM tags WHERE id = ?", (new_parent,)).fetchone() is None:
                    raise HTTPException(400, f"parent tag {new_parent} does not exist")
                # Cycle check: new_parent must not be a descendant of tag_id
                descendants = _descendant_tag_ids(conn, [tag_id])
                if new_parent in descendants:
                    raise HTTPException(400, "cycle: new parent is a descendant of this tag")
            conn.execute("UPDATE tags SET parent_id = ? WHERE id = ?", (new_parent, tag_id))
        out = dict(conn.execute(
            "SELECT id, name, color, is_favorite, parent_id, created_at FROM tags WHERE id = ?", (tag_id,)
        ).fetchone())
    return out


class MoveTagToSubfolderReq(BaseModel):
    tag_id: int


@app.post("/api/move-tag-to-subfolder")
def move_tag_to_subfolder(req: MoveTagToSubfolderReq) -> dict:
    """Move every photo carrying `tag_id` (or descendant) into a `<tag_name>/`
    subfolder of its OWN source directory. ARW + HIF kept together. Uses the
    same move-to-subfolder convention as the existing 'move to ToReview' flow,
    so photos are marked deleted in tailorbird but visible in Finder right
    next to where they originally lived."""
    with tx() as conn:
        tag_row = conn.execute("SELECT name FROM tags WHERE id = ?", (req.tag_id,)).fetchone()
        if tag_row is None:
            raise HTTPException(404, "tag not found")
        tag_name = tag_row["name"]
        descendants = _descendant_tag_ids(conn, [req.tag_id])
        if not descendants:
            return {"tag_id": req.tag_id, "tag_name": tag_name, "moved": [], "failed": []}
        ph = ",".join(["?"] * len(descendants))
        rows = conn.execute(
            f"""SELECT DISTINCT p.id
                FROM photos p JOIN photo_tags pt ON pt.photo_id = p.id
                WHERE pt.tag_id IN ({ph}) AND p.deleted_at IS NULL""",
            list(descendants),
        ).fetchall()
        photo_ids = [r["id"] for r in rows]
    if not photo_ids:
        return {"tag_id": req.tag_id, "tag_name": tag_name, "moved": [], "failed": []}
    result = move_photos(photo_ids, subfolder_name=tag_name, pair_with_sidecar=True)
    return {"tag_id": req.tag_id, "tag_name": tag_name, **result}


class ExportTagReq(BaseModel):
    tag_id: int
    dest_dir: str
    subfolder_name: Optional[str] = None     # default: tag's own name
    mode: str = "copy"                        # 'copy' | 'move'
    pair_with_sidecar: bool = True


@app.post("/api/export-tag")
def export_tag(req: ExportTagReq) -> dict:
    """Copy or move every photo that carries `tag_id` (or any descendant tag,
    Lightroom-style) into `<dest_dir>/<subfolder_name>/`. ARW + HIF siblings
    are kept together when pair_with_sidecar is true."""
    import shutil
    import time
    import uuid

    if req.mode not in ("copy", "move"):
        raise HTTPException(400, "mode must be 'copy' or 'move'")

    with tx() as conn:
        tag_row = conn.execute("SELECT name FROM tags WHERE id = ?", (req.tag_id,)).fetchone()
        if tag_row is None:
            raise HTTPException(404, "tag not found")
        tag_name = tag_row["name"]
        descendants = _descendant_tag_ids(conn, [req.tag_id])
        if not descendants:
            return {"tag_id": req.tag_id, "destination": None, "exported": [], "failed": []}

        ph = ",".join(["?"] * len(descendants))
        photo_rows = conn.execute(
            f"""SELECT DISTINCT p.id, p.path, p.stem, p.ext, p.folder_id, p.shot_key
                FROM photos p JOIN photo_tags pt ON pt.photo_id = p.id
                WHERE pt.tag_id IN ({ph}) AND p.deleted_at IS NULL""",
            list(descendants),
        ).fetchall()
        targets = [dict(r) for r in photo_rows]

        if req.pair_with_sidecar and targets:
            keys = list({r["shot_key"] for r in targets})
            seen = {r["path"] for r in targets}
            placeholders = ",".join(["?"] * len(keys))
            sidecars = conn.execute(
                f"SELECT id, path, stem, ext, folder_id, shot_key FROM photos "
                f"WHERE shot_key IN ({placeholders}) AND deleted_at IS NULL",
                keys,
            ).fetchall()
            for s in sidecars:
                if s["path"] not in seen:
                    targets.append(dict(s))
                    seen.add(s["path"])

    base = Path(req.dest_dir).expanduser().resolve()
    if not base.exists():
        raise HTTPException(400, f"destination base does not exist: {base}")
    if not base.is_dir():
        raise HTTPException(400, f"destination is not a directory: {base}")
    subfolder = (req.subfolder_name or tag_name).strip().replace("/", "_") or tag_name
    dest = base / subfolder
    dest.mkdir(parents=True, exist_ok=True)

    successes: list[dict] = []
    failures: list[dict] = []
    for rec in targets:
        src = Path(rec["path"])
        if not src.exists():
            failures.append({**rec, "error": "source missing"}); continue
        if src.resolve() == dest.resolve() / src.name:
            successes.append({**rec, "new_path": str(src), "skipped": True}); continue
        dst = dest / src.name
        if dst.exists():
            dst = dest / f"{src.stem}_{int(time.time())}{src.suffix}"
        try:
            if req.mode == "copy":
                shutil.copy2(str(src), str(dst))
            else:
                shutil.move(str(src), str(dst))
            successes.append({**rec, "new_path": str(dst)})
        except Exception as e:
            failures.append({**rec, "error": f"{type(e).__name__}: {e}"})

    # For 'move' mode, mark moved photos as 'deleted' in tailorbird's DB so
    # they disappear from views. (Files still exist on disk, just outside the
    # scanned source folder.) Same convention as the move-to-ToReview flow.
    if req.mode == "move" and successes:
        now = time.time()
        batch_id = uuid.uuid4().hex
        action = f"move:{tag_name}"
        with tx() as conn:
            for rec in successes:
                if rec.get("skipped"):
                    continue
                conn.execute(
                    "INSERT INTO deletion_history(batch_id, photo_id, original_path, new_path, action, deleted_at) "
                    "VALUES(?, ?, ?, ?, ?, ?)",
                    (batch_id, rec["id"], rec["path"], rec.get("new_path"), action, now),
                )
                conn.execute("UPDATE photos SET deleted_at = ? WHERE id = ?", (now, rec["id"]))

    return {
        "tag_id": req.tag_id,
        "tag_name": tag_name,
        "destination": str(dest),
        "mode": req.mode,
        "exported": [r.get("new_path") for r in successes if not r.get("skipped")],
        "skipped": [r["path"] for r in successes if r.get("skipped")],
        "failed": failures,
    }


@app.delete("/api/tags/{tag_id}")
def delete_tag(tag_id: int, children: str = "lift") -> dict:
    """children='lift' (default): re-parent direct children to this tag's parent;
       children='orphan': leave children as roots (parent_id NULL);
       children='cascade': delete all descendants too."""
    if children not in ("lift", "orphan", "cascade"):
        raise HTTPException(400, "children must be one of: lift, orphan, cascade")
    with tx() as conn:
        row = conn.execute("SELECT parent_id FROM tags WHERE id = ?", (tag_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "tag not found")
        if children == "cascade":
            desc = _descendant_tag_ids(conn, [tag_id])
            if desc:
                ph = ",".join(["?"] * len(desc))
                conn.execute(f"DELETE FROM photo_tags WHERE tag_id IN ({ph})", list(desc))
                conn.execute(f"DELETE FROM tags WHERE id IN ({ph})", list(desc))
        else:
            new_parent = row["parent_id"] if children == "lift" else None
            conn.execute("UPDATE tags SET parent_id = ? WHERE parent_id = ?", (new_parent, tag_id))
            conn.execute("DELETE FROM photo_tags WHERE tag_id = ?", (tag_id,))
            conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
    return {"deleted": tag_id, "mode": children}


@app.post("/api/photo-tags/batch")
def batch_photo_tags(req: PhotoTagsBatchReq, background_tasks: BackgroundTasks) -> dict:
    """Attach/detach tags on a set of shots (input is primary photo_ids;
    backend expands to all live siblings sharing the same stem, so ARW+HIF
    move together). add_tag_names creates tags on the fly.

    Also schedules a background XMP write-back so tags land in the actual
    file's Keywords, not just the DB — that's what lets a later rescan
    recover them even after the task/folder was deleted from tailorbird."""
    import time
    if not req.photo_ids:
        raise HTTPException(400, "photo_ids is empty")
    created_ids: list[int] = []
    with tx() as conn:
        sibling_ids = _expand_to_siblings(conn, req.photo_ids)
        if not sibling_ids:
            return {"attached": 0, "detached": 0, "created_tag_ids": [], "affected_photo_ids": []}

        add_ids = set(req.add_tag_ids)
        for raw in req.add_tag_names:
            name = raw.strip()
            if not name:
                continue
            if "/" in name:
                # Slash-separated path: build intermediate tree nodes as needed,
                # attach the leaf to the photo. Newly-created tags are reported.
                before = set(r[0] for r in conn.execute("SELECT id FROM tags").fetchall())
                leaf_id = _resolve_tag_path(conn, name, create_missing=True)
                if leaf_id is not None:
                    add_ids.add(leaf_id)
                    after = set(r[0] for r in conn.execute("SELECT id FROM tags").fetchall())
                    created_ids.extend(sorted(after - before))
            else:
                row = conn.execute("SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)).fetchone()
                if row:
                    add_ids.add(row["id"])
                else:
                    cur = conn.execute(
                        "INSERT INTO tags (name, created_at) VALUES (?, ?)",
                        (name, time.time()),
                    )
                    add_ids.add(cur.lastrowid)
                    created_ids.append(cur.lastrowid)

        attached = 0
        for pid in sibling_ids:
            for tid in add_ids:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO photo_tags (photo_id, tag_id) VALUES (?, ?)",
                    (pid, tid),
                )
                attached += cur.rowcount

        detached = 0
        if req.remove_tag_ids:
            placeholders_p = ",".join(["?"] * len(sibling_ids))
            placeholders_t = ",".join(["?"] * len(req.remove_tag_ids))
            cur = conn.execute(
                f"DELETE FROM photo_tags WHERE photo_id IN ({placeholders_p}) AND tag_id IN ({placeholders_t})",
                [*sibling_ids, *req.remove_tag_ids],
            )
            detached = cur.rowcount

    if sibling_ids:
        background_tasks.add_task(write_xmp, sibling_ids)

    return {
        "attached": attached,
        "detached": detached,
        "created_tag_ids": created_ids,
        "affected_photo_ids": sibling_ids,
    }


@app.get("/api/presets")
def list_presets() -> dict:
    return {"presets": SKILL_PRESETS, "default": DEFAULT_SKILL}


class ApplyPresetReq(BaseModel):
    folder: Optional[str] = None
    preset: str = DEFAULT_SKILL


@app.post("/api/presets/apply")
def apply_preset(req: ApplyPresetReq) -> dict:
    """Re-compute ratings using a different skill preset, without re-scanning."""
    from app.core.scanner import _apply_ratings

    folder = _normalize(req.folder)
    if req.preset not in SKILL_PRESETS:
        raise HTTPException(400, f"unknown preset: {req.preset}")
    with tx() as conn:
        if folder:
            row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
            if not row:
                raise HTTPException(404, "folder not found")
            fids = [row["id"]]
        else:
            fids = [r["id"] for r in conn.execute("SELECT id FROM folders").fetchall()]
    for fid in fids:
        _apply_ratings(fid, skill=req.preset)
    return {"applied": req.preset, "folders": len(fids)}


@app.delete("/api/folders/{folder_id}")
def delete_folder(folder_id: int) -> dict:
    """Remove a folder from tailorbird (DB records + thumbnail cache).
    Does NOT touch the original photo files on disk."""
    import os
    with tx() as conn:
        row = conn.execute("SELECT id, path FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "folder not found")
        folder_path = row["path"]
        thumb_rows = conn.execute(
            "SELECT thumb_path FROM photos WHERE folder_id = ? AND thumb_path IS NOT NULL",
            (folder_id,),
        ).fetchall()
        photo_count = conn.execute(
            "SELECT COUNT(*) FROM photos WHERE folder_id = ?", (folder_id,),
        ).fetchone()[0]
        # photo_tags + deletion_history cleanup via subquery
        conn.execute(
            "DELETE FROM photo_tags WHERE photo_id IN (SELECT id FROM photos WHERE folder_id = ?)",
            (folder_id,),
        )
        conn.execute(
            "DELETE FROM deletion_history WHERE photo_id IN (SELECT id FROM photos WHERE folder_id = ?)",
            (folder_id,),
        )
        conn.execute("DELETE FROM photos WHERE folder_id = ?", (folder_id,))
        conn.execute("DELETE FROM folders WHERE id = ?", (folder_id,))
    # Best-effort thumbnail cleanup (don't fail the request if removal fails)
    removed_thumbs = 0
    for r in thumb_rows:
        tp = r["thumb_path"]
        if not tp:
            continue
        try:
            if os.path.exists(tp):
                os.remove(tp); removed_thumbs += 1
        except Exception:
            pass
    return {
        "deleted_folder_id": folder_id,
        "path": folder_path,
        "photos_removed": photo_count,
        "thumbs_removed": removed_thumbs,
    }


class SetFolderCompleteReq(BaseModel):
    completed: bool


@app.post("/api/folders/{folder_id}/complete")
def set_folder_complete(folder_id: int, req: SetFolderCompleteReq) -> dict:
    """Mark a folder as done (or not) on the home screen. Purely a manual
    flag the user sets — doesn't affect scanning/photos."""
    import time

    with tx() as conn:
        row = conn.execute("SELECT id FROM folders WHERE id = ?", (folder_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "folder not found")
        completed_at = time.time() if req.completed else None
        conn.execute("UPDATE folders SET completed_at = ? WHERE id = ?", (completed_at, folder_id))
    return {"folder_id": folder_id, "completed": req.completed, "completed_at": completed_at}


def _reconcile_missing_files(conn, folder_id: int | None = None) -> int:
    """Soft-delete photo rows whose file no longer exists on disk (e.g. removed
    outside the app via Finder), so counts/listings stay accurate without a
    full rescan. Returns how many were marked gone."""
    import time

    where = "deleted_at IS NULL"
    params: list = []
    if folder_id is not None:
        where += " AND folder_id=?"
        params.append(folder_id)
    rows = conn.execute(f"SELECT id, path FROM photos WHERE {where}", params).fetchall()
    missing_ids = [r["id"] for r in rows if not Path(r["path"]).exists()]
    if missing_ids:
        now = time.time()
        ph = ",".join(["?"] * len(missing_ids))
        conn.execute(f"UPDATE photos SET deleted_at=? WHERE id IN ({ph})", [now, *missing_ids])
    return len(missing_ids)


@app.get("/api/folders")
def list_folders() -> dict:
    with tx() as conn:
        folder_ids = [r["id"] for r in conn.execute("SELECT id FROM folders").fetchall()]
        for fid in folder_ids:
            _reconcile_missing_files(conn, fid)
        rows = conn.execute(
            """
            SELECT folders.id, folders.path, folders.last_scanned_at, folders.completed_at,
                   COUNT(photos.id) AS photo_count,
                   SUM(CASE WHEN photos.deleted_at IS NULL THEN 1 ELSE 0 END) AS alive_count,
                   SUM(CASE WHEN photos.deleted_at IS NULL THEN photos.size ELSE 0 END) AS alive_size
            FROM folders
            LEFT JOIN photos ON photos.folder_id = folders.id
            GROUP BY folders.id
            ORDER BY folders.last_scanned_at DESC NULLS LAST
            """
        ).fetchall()
    return {"folders": [dict(r) for r in rows]}


@app.get("/api/history")
def history(limit: int = 20) -> dict:
    return {"batches": list_recent_batches(limit)}


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "port": API_PORT}


class AnnotateReq(BaseModel):
    photo_id: int
    bird_bbox: list[float]                    # [x, y, w, h] normalized 0-1
    eye_xy: Optional[list[float]] = None      # [x, y] normalized 0-1, optional


@app.post("/api/annotate")
def annotate(req: AnnotateReq) -> dict:
    """Manual override: set bird_bbox (and optional eye position) for a photo
    whose AI detection was wrong or missed. Recomputes eye_sharpness, subject
    sharpness, focus_weight, and rating. Applies to all sidecar members
    (ARW+HIF same stem)."""
    import json as _json
    import numpy as np
    from app.core.ai_pipeline import _focus_weight
    from app.core.decode import load_preview
    from app.core.scanner import _apply_ratings
    from app.core.sharpness import sharpness_score

    if len(req.bird_bbox) != 4:
        raise HTTPException(400, "bird_bbox must be [x, y, w, h]")
    bx, by, bw, bh = req.bird_bbox
    if not (0 <= bx <= 1 and 0 <= by <= 1 and 0 < bw <= 1 and 0 < bh <= 1):
        raise HTTPException(400, "bird_bbox out of range")
    if bx + bw > 1.001 or by + bh > 1.001:
        raise HTTPException(400, "bird_bbox extends outside image")

    # The UI draws on the upright image of the rendered sibling; analysis is
    # stored in that sibling's sensor frame (same file the AI pipeline uses).
    with tx() as conn:
        row = _pick_render_row(conn, req.photo_id, "path, stem, folder_id, focus_point, orientation")
    if not row:
        raise HTTPException(404, "photo not found")
    o = row["orientation"]
    req.bird_bbox = [min(1.0, max(0.0, v)) for v in orient.unmap_bbox(req.bird_bbox, o)]
    bx, by, bw, bh = req.bird_bbox
    if req.eye_xy and len(req.eye_xy) == 2:
        req.eye_xy = orient.unmap_point(req.eye_xy, o)
    p = Path(row["path"])
    if not p.exists():
        raise HTTPException(404, "file missing")

    try:
        img = load_preview(p)
    except Exception as e:
        raise HTTPException(500, f"decode failed: {type(e).__name__}: {e}")
    W, H = img.size
    bbox_px = (int(bx * W), int(by * H), int(bw * W), int(bh * H))

    arr = np.asarray(img.convert("L"))
    bird_crop = arr[bbox_px[1]:bbox_px[1] + bbox_px[3], bbox_px[0]:bbox_px[0] + bbox_px[2]]
    subj_sharp = float(sharpness_score(bird_crop)) if bird_crop.size > 64 else None

    eye_sharp = None
    eye_norm = None
    eye_xy_px = None
    if req.eye_xy and len(req.eye_xy) == 2:
        ex_n, ey_n = req.eye_xy
        if 0 <= ex_n <= 1 and 0 <= ey_n <= 1:
            eye_norm = [ex_n, ey_n]
            eye_xy_px = (ex_n * W, ey_n * H)
            side = max(48, int(min(bbox_px[2], bbox_px[3]) / 8))
            x0 = max(0, int(ex_n * W - side / 2))
            y0 = max(0, int(ey_n * H - side / 2))
            x1 = min(W, x0 + side)
            y1 = min(H, y0 + side)
            eye_crop = arr[y0:y1, x0:x1]
            if eye_crop.size > 64:
                eye_sharp = float(sharpness_score(eye_crop))

    focus = _json.loads(row["focus_point"]) if row["focus_point"] else None
    fw = _focus_weight(focus, bbox_px, eye_xy_px, (W, H)) if focus else 1.0

    with tx() as conn:
        members = conn.execute(
            "SELECT id FROM photos WHERE shot_key=? AND deleted_at IS NULL",
            (row["shot_key"],),
        ).fetchall()
        for m in members:
            conn.execute(
                """UPDATE photos SET
                     bird_confidence = 1.0,
                     bird_bbox = ?,
                     eye_xy = ?,
                     eye_sharpness = ?,
                     subject_sharpness = COALESCE(?, subject_sharpness),
                     focus_weight = ?,
                     eye_visibility = ?,
                     zoom_xy = ?
                   WHERE id=?""",
                (
                    _json.dumps(req.bird_bbox),
                    _json.dumps(eye_norm) if eye_norm else None,
                    eye_sharp,
                    subj_sharp,
                    fw,
                    1.0 if eye_norm else None,
                    _json.dumps(eye_norm or [bx + bw / 2, by + bh / 2]),
                    m["id"],
                ),
            )

    _apply_ratings(row["folder_id"])
    return {
        "photo_id": req.photo_id,
        "members_updated": len(members),
        "subject_sharpness": subj_sharp,
        "eye_sharpness": eye_sharp,
        "focus_weight": fw,
    }


class OpenFolderReq(BaseModel):
    path: str


@app.post("/api/pick-folder")
def pick_folder() -> dict:
    """Launch the native macOS folder picker. Returns the chosen absolute path,
    or {canceled: true} if the user dismissed the dialog. Local-only convenience."""
    import subprocess
    try:
        r = subprocess.run(
            ["osascript", "-e",
             'POSIX path of (choose folder with prompt "选择照片目录")'],
            capture_output=True, text=True, timeout=120,
        )
    except Exception as e:
        raise HTTPException(500, f"picker failed: {type(e).__name__}: {e}")
    if r.returncode != 0:
        # User canceled — osascript returns non-zero on cancel.
        return {"path": None, "canceled": True}
    path = r.stdout.strip().rstrip("/")
    return {"path": path or None, "canceled": False}


class RevealReq(BaseModel):
    photo_id: int


@app.post("/api/reveal")
def reveal_in_finder(req: RevealReq) -> dict:
    """Open Finder with the photo's file highlighted. macOS `open -R`."""
    import subprocess
    with tx() as conn:
        row = conn.execute(
            "SELECT path FROM photos WHERE id = ? AND deleted_at IS NULL",
            (req.photo_id,),
        ).fetchone()
    if not row:
        raise HTTPException(404, "photo not found")
    path = Path(row["path"])
    if not path.exists():
        raise HTTPException(404, f"file missing on disk: {path}")
    try:
        subprocess.run(["open", "-R", str(path)], check=True, timeout=5)
        return {"revealed": str(path)}
    except Exception as e:
        raise HTTPException(500, f"open failed: {type(e).__name__}: {e}")


class RevealPathReq(BaseModel):
    path: str


@app.post("/api/reveal-path")
def reveal_path(req: RevealPathReq) -> dict:
    """Reveal an arbitrary file or folder in Finder. If the path is a file,
    Finder highlights it (`open -R`); if a folder, Finder opens it (`open`).
    Restricted to paths inside scanned folders so the localhost endpoint
    can't be abused to open arbitrary locations."""
    import subprocess
    target = Path(req.path).expanduser().resolve()
    if not target.exists():
        raise HTTPException(404, f"path does not exist: {target}")
    with tx() as conn:
        ok = conn.execute(
            "SELECT 1 FROM folders WHERE ? LIKE path || '%'", (str(target),)
        ).fetchone()
    if not ok:
        raise HTTPException(403, "path is outside any scanned folder")
    try:
        if target.is_dir():
            subprocess.run(["open", str(target)], check=True, timeout=5)
        else:
            subprocess.run(["open", "-R", str(target)], check=True, timeout=5)
        return {"revealed": str(target)}
    except Exception as e:
        raise HTTPException(500, f"open failed: {type(e).__name__}: {e}")


@app.post("/api/open-folder")
def open_folder(req: OpenFolderReq) -> dict:
    """Reveal a folder in Finder. Restricted to subpaths of folders we've scanned
    so the localhost endpoint can't be abused to open arbitrary locations."""
    import subprocess
    target = Path(req.path).expanduser().resolve()
    if not target.exists():
        raise HTTPException(404, f"path does not exist: {target}")
    with tx() as conn:
        ok = conn.execute(
            "SELECT 1 FROM folders WHERE ? LIKE path || '%'", (str(target),)
        ).fetchone()
    if not ok:
        raise HTTPException(403, "path is outside any scanned folder")
    try:
        subprocess.run(["open", str(target)], check=True, timeout=5)
        return {"opened": str(target)}
    except Exception as e:
        raise HTTPException(500, f"open failed: {type(e).__name__}: {e}")


@app.get("/api/find-move-target")
def find_move_target(folder: str = Query(...), name: str = Query("ToReview")) -> dict:
    """Find subdirectories named `name` under `folder` (recursively).

    `move_photos` creates ToReview alongside each photo, so when photos live in
    `<scan>/100MSDCF/`, ToReview ends up at `<scan>/100MSDCF/ToReview/` — not
    `<scan>/ToReview/`. The button needs to discover the real location.
    """
    root = Path(_normalize(folder) or "")
    if not root.exists() or not root.is_dir():
        raise HTTPException(404, f"folder not found: {root}")
    matches: list[dict] = []
    for p in root.rglob(name):
        if p.is_dir():
            try:
                file_count = sum(1 for _ in p.iterdir() if _.is_file())
                mtime = p.stat().st_mtime
            except OSError:
                continue
            matches.append({"path": str(p), "file_count": file_count, "mtime": mtime})
    matches.sort(key=lambda m: m["mtime"], reverse=True)
    return {"matches": matches}


class EmptyMoveTargetReq(BaseModel):
    folder: str
    name: str = "ToReview"
    remove_empty_dirs: bool = True


@app.post("/api/empty-move-target")
def empty_move_target(req: EmptyMoveTargetReq) -> dict:
    """Send every file inside <folder>/**/{name}/ to system trash.

    Use case: user has reviewed the ToReview subfolders in Finder and wants to
    permanently discard them in one click. Files go to system trash (recoverable),
    not direct rm.
    """
    from app.core.deleter import _trash

    root = Path(_normalize(req.folder) or "")
    if not root.exists() or not root.is_dir():
        raise HTTPException(404, f"folder not found: {root}")
    # Safety: only operate inside scanned folders
    with tx() as conn:
        ok = conn.execute(
            "SELECT 1 FROM folders WHERE ? LIKE path || '%'", (str(root),)
        ).fetchone()
    if not ok:
        raise HTTPException(403, "folder is outside any scanned folder")

    trashed: list[str] = []
    failed: list[dict] = []
    emptied_dirs: list[str] = []

    for sub in root.rglob(req.name):
        if not sub.is_dir():
            continue
        for f in sub.iterdir():
            if not f.is_file():
                continue
            try:
                _trash(f)
                trashed.append(str(f))
            except Exception as e:
                failed.append({"path": str(f), "error": f"{type(e).__name__}: {e}"})
        if req.remove_empty_dirs:
            try:
                if not any(sub.iterdir()):
                    sub.rmdir()
                    emptied_dirs.append(str(sub))
            except OSError:
                pass

    return {
        "trashed_count": len(trashed),
        "trashed": trashed,
        "failed": failed,
        "emptied_dirs": emptied_dirs,
    }


class BackfillExifReq(BaseModel):
    folder: Optional[str] = None
    only_missing: bool = True   # skip rows that already have iso AND lens_model


@app.post("/api/backfill-exif")
def backfill_exif(req: BackfillExifReq) -> dict:
    """Re-read EXIF for already-scanned photos and persist iso/lens/etc. Also
    runs auto-tagging (creates ISO 100 / lens model tags). Use after schema
    migration adds new EXIF columns, or after editing EXIF in-place."""
    from app.core.exif import read_exif
    from app.core.scanner import _apply_auto_tags, _parse_basic_exif

    folder = _normalize(req.folder)
    with tx() as conn:
        if folder:
            row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
            if not row:
                raise HTTPException(404, "folder not found")
            folder_ids = [row["id"]]
        else:
            folder_ids = [r["id"] for r in conn.execute("SELECT id FROM folders").fetchall()]

    total = 0
    updated = 0
    failed: list[str] = []
    for fid in folder_ids:
        with tx() as conn:
            where = ["folder_id=?", "deleted_at IS NULL"]
            params: list = [fid]
            if req.only_missing:
                where.append("(iso IS NULL AND lens_model IS NULL)")
            rows = conn.execute(
                f"SELECT id, path FROM photos WHERE {' AND '.join(where)}",
                params,
            ).fetchall()
        for r in rows:
            total += 1
            p = Path(r["path"])
            if not p.exists():
                continue
            try:
                ex = read_exif(p)
                basic = _parse_basic_exif(ex)
                with tx() as conn:
                    conn.execute(
                        """UPDATE photos SET
                             iso=?, f_number=?, exposure_time=?,
                             focal_length=?, lens_model=?, camera_model=?
                           WHERE id=?""",
                        (basic["iso"], basic["f_number"], basic["exposure_time"],
                         basic["focal_length"], basic["lens_model"], basic["camera_model"],
                         r["id"]),
                    )
                updated += 1
            except Exception as e:
                failed.append(f"{p.name}: {type(e).__name__}: {e}")
        _apply_auto_tags(fid)

    return {"folders": len(folder_ids), "scanned": total, "updated": updated,
            "failed_count": len(failed), "failed_sample": failed[:5]}


class RecomputeReq(BaseModel):
    folder: Optional[str] = None
    run_ai: bool = False
    preset: str = DEFAULT_SKILL


@app.post("/api/recompute")
def recompute(req: RecomputeReq) -> dict:
    """Re-run clustering + ratings (optionally re-runs AI) without rescanning files."""
    from app.core.scanner import (
        _apply_ratings, _cluster_photos, analyze_files, score_clarity, unscored_paths,
    )

    folder = _normalize(req.folder)
    with tx() as conn:
        if folder:
            row = conn.execute("SELECT id FROM folders WHERE path=?", (folder,)).fetchone()
            if not row:
                raise HTTPException(404, "folder not found")
            folder_ids = [row["id"]]
        else:
            folder_ids = [r["id"] for r in conn.execute("SELECT id FROM folders").fetchall()]

    for fid in folder_ids:
        _cluster_photos(fid)
        if req.run_ai:
            with _scan_lock:
                prev = _scan_state.get("thread")
                if prev and prev.is_alive():
                    raise HTTPException(409, "another scan/AI is in progress")
                progress = ScanProgress(run_ai=True)
                progress.phase = "ai_analyzing"
                _scan_state["progress"] = progress

                def _runner(fid=fid) -> None:
                    with WakeLock():
                        try:
                            from app.core.ai_pipeline import run_ai_for_folder
                            # Turbo-scanned photos still lack sharpness / phash.
                            todo = unscored_paths(fid)
                            if todo:
                                stopped = analyze_files(fid, todo, progress)
                                _cluster_photos(fid)
                                if stopped:
                                    _apply_ratings(fid, skill=req.preset)
                                    progress.phase = "cancelled"
                                    return
                            if score_clarity(fid, progress):
                                progress.phase = "cancelled"
                                return
                            progress.done = progress.total = 0
                            progress.phase = "ai_analyzing"
                            def _cb(d, t):
                                progress.done = d; progress.total = t
                            run_ai_for_folder(fid, on_progress=_cb)
                            _apply_ratings(fid, skill=req.preset)
                            progress.phase = "done"
                        except Exception as e:
                            progress.phase = "error"
                            progress.current_path = f"{type(e).__name__}: {e}"

                t = threading.Thread(target=_runner, daemon=True)
                _scan_state["thread"] = t
                t.start()
            return {"recomputed": len(folder_ids), "ai_started": True}
        else:
            _apply_ratings(fid, skill=req.preset)
    return {"recomputed": len(folder_ids), "ai_started": False}


# ─── Stacking ────────────────────────────────────────────────────────────────
from app.core.stacker import StackProgress, run_stack, list_stacks, STACKS_DIR

_stack_tasks: dict[str, StackProgress] = {}
_stack_lock = threading.Lock()


class StackReq(BaseModel):
    photo_ids: list[int]
    anchor_id: int
    source: str = "jpeg"        # 'jpeg' | 'raw'
    mode: str = "sigma_clip"    # 'mean' | 'median' | 'sigma_clip'
    align: bool = True
    full_size: bool = False     # RAW only: full-sensor demosaic vs half-size


@app.post("/api/stack")
def start_stack(req: StackReq) -> dict:
    if req.source not in ("jpeg", "raw"):
        raise HTTPException(400, "source must be jpeg or raw")
    if req.mode not in ("mean", "median", "sigma_clip"):
        raise HTTPException(400, "mode must be mean | median | sigma_clip")
    if len(req.photo_ids) < 2:
        raise HTTPException(400, "need at least 2 photos")
    if req.anchor_id not in req.photo_ids:
        raise HTTPException(400, "anchor_id must be in photo_ids")

    import uuid
    task_id = uuid.uuid4().hex[:12]
    progress = StackProgress(task_id=task_id, phase="loading", total=len(req.photo_ids))
    with _stack_lock:
        _stack_tasks[task_id] = progress

    def _runner() -> None:
        with WakeLock():
            run_stack(
                photo_ids=req.photo_ids,
                anchor_id=req.anchor_id,
                source=req.source,
                mode=req.mode,
                align=req.align,
                full_size=req.full_size,
                progress=progress,
            )

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    return {"task_id": task_id}


@app.get("/api/stack/status")
def stack_status(task_id: str) -> dict:
    with _stack_lock:
        p = _stack_tasks.get(task_id)
    if not p:
        raise HTTPException(404, "task not found")
    return asdict(p)


@app.get("/api/stack/result/{task_id}")
def stack_result_image(task_id: str, kind: str = "preview"):
    """kind=preview (browser-safe JPEG, default) | full (main file, may be TIFF
    for RAW mode) | thumb (small JPEG)."""
    with _stack_lock:
        p = _stack_tasks.get(task_id)
    if not p:
        raise HTTPException(404, "task not found")
    if p.phase != "done":
        raise HTTPException(409, f"task not done (phase={p.phase})")
    if kind == "thumb":
        path = p.result_thumb
    elif kind == "preview":
        path = p.result_preview or p.result_path
    else:
        path = p.result_path
    if not path or not Path(path).exists():
        raise HTTPException(404, "result file missing")
    suffix = Path(path).suffix.lower()
    media = "image/tiff" if suffix in (".tif", ".tiff") else "image/jpeg"
    return FileResponse(path, media_type=media)


@app.get("/api/stacks")
def list_saved_stacks() -> dict:
    return {"items": list_stacks()}


@app.get("/api/stacks/file")
def get_stack_file(name: str, kind: str = "full"):
    """Serve a saved stack by filename (under data/stacks/). kind=full|thumb."""
    safe = Path(name).name  # strip any path components
    if kind == "thumb":
        if not safe.endswith("_thumb.jpg"):
            safe = safe[:-4] + "_thumb.jpg" if safe.endswith(".jpg") else safe + "_thumb.jpg"
    target = STACKS_DIR / safe
    if not target.exists():
        raise HTTPException(404, "stack not found")
    return FileResponse(str(target), media_type="image/jpeg")


from app.config import FRONTEND_DIST as _FRONTEND_DIST
if _FRONTEND_DIST.is_dir():
    from fastapi.staticfiles import StaticFiles

    class _Frontend(StaticFiles):
        """HTML must be revalidated on every open; otherwise browsers keep
        showing the previous version for days after an app update."""
        def file_response(self, *args, **kwargs):
            res = super().file_response(*args, **kwargs)
            if not str(args[0]).endswith((".js", ".css")):
                res.headers["Cache-Control"] = "no-cache"
            return res

    app.mount("/", _Frontend(directory=str(_FRONTEND_DIST), html=True), name="frontend")
