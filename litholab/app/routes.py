import io
import json
import re
import sqlite3
import warnings
import time
import uuid
from pathlib import Path

from flask import Blueprint, current_app, jsonify, redirect, render_template, request, send_file, url_for
from PIL import Image, ImageChops, ImageOps, UnidentifiedImageError
from werkzeug.exceptions import BadRequest, Conflict, NotFound
from pypdfium2 import PdfiumError

from .catalog import IMAGE_EXTENSIONS, connect, discover, file_records, relationships
from . import annotation

api = Blueprint("api", __name__)


def database():
    return connect(current_app.config["DATABASE"])


def source_file(file_id):
    with database() as db:
        item = db.execute("SELECT * FROM files WHERE id=? AND present=1", (file_id,)).fetchone()
    if not item:
        raise NotFound("File is not present in the catalog.")
    root = Path(current_app.config["ARCHIVE"])
    path = root / item["path"]
    if path.is_symlink() or root not in path.resolve().parents:
        raise NotFound("The source path is no longer a safe archive file.")
    try:
        stat = path.stat()
    except OSError as exc:
        raise NotFound(f"Source file is unavailable: {exc}") from exc
    if (stat.st_size, stat.st_mtime_ns) != (item["size"], item["mtime_ns"]):
        raise BadRequest("Source file changed since discovery. Rescan before viewing it.")
    return item, path


@api.get("/")
def index():
    return render_template("index.html")


@api.get("/api/catalog")
def catalog():
    with database() as db:
        files = file_records(db)
        pairs = relationships(db, files)
        last = db.execute("SELECT value FROM settings WHERE key='last_import'").fetchone()
        counts = {r["file_id"]: r["count"] for r in db.execute("""
            SELECT w.file_id, COUNT(*) AS count FROM working_images w
            JOIN files f ON f.id=w.file_id AND f.checksum=w.checksum
            WHERE EXISTS (SELECT 1 FROM mask_tiles m WHERE m.working_id=w.id)
               OR EXISTS (SELECT 1 FROM annotation_shapes s WHERE s.working_id=w.id AND s.data != '[]')
            GROUP BY w.file_id
        """)}
    for file in files:
        file["annotated_pages"] = counts.get(file["id"], 0)
    # Relationships use IDs; files are returned once to keep the response small.
    return jsonify(
        files=files,
        relationships=[{"a": p["a"]["id"], "b": p["b"]["id"],
                        "reasons": p["reasons"], "decision": p["decision"]} for p in pairs],
        last_import=last["value"] if last else None,
    )


@api.post("/api/import")
def import_archive():
    try:
        count = discover(current_app.config["DATABASE"], current_app.config["ARCHIVE"])
    except (OSError, ValueError) as exc:
        current_app.logger.exception("Archive discovery failed")
        return jsonify(error=str(exc)), 400
    return jsonify(count=count)


@api.patch("/api/files/<int:file_id>")
def update_file(file_id):
    data = request.get_json()
    status = data.get("status") if isinstance(data, dict) else None
    if status not in {"unreviewed", "in_review", "processed"}:
        raise BadRequest("Invalid import status.")
    with database() as db:
        cursor = db.execute("UPDATE files SET status=? WHERE id=? AND present=1", (status, file_id))
        if not cursor.rowcount:
            raise NotFound("File not found.")
    return jsonify(status=status)


@api.put("/api/relationships/<int:first>/<int:second>")
def review(first, second):
    data = request.get_json()
    decision = data.get("decision") if isinstance(data, dict) else None
    if decision not in {"pending", "accepted", "rejected"} or first == second:
        raise BadRequest("Invalid relationship review.")
    a, b = sorted((first, second))
    with database() as db:
        pairs = relationships(db, file_records(db))
        pair = next((p for p in pairs if p["a"]["id"] == a and p["b"]["id"] == b), None)
        if not pair or not pair["a"]["checksum"] or not pair["b"]["checksum"]:
            raise BadRequest("Relationship is no longer available for review.")
        db.execute("""
            INSERT INTO reviews VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(file_a, file_b) DO UPDATE SET
                checksum_a=excluded.checksum_a, checksum_b=excluded.checksum_b, decision=excluded.decision
        """, (a, b, pair["a"]["checksum"], pair["b"]["checksum"], decision))
    return jsonify(decision=decision)


@api.get("/api/files/<int:file_id>/preview")
def preview(file_id):
    item, path = source_file(file_id)
    if item["error"]:
        raise BadRequest(item["error"])
    if item["extension"] == ".pdf":
        return send_file(path, mimetype="application/pdf", conditional=True)
    if item["extension"] not in IMAGE_EXTENSIONS:
        raise BadRequest("Preview is not available for this format.")
    page = request.args.get("page", default=1, type=int)
    if page is None or page < 1:
        raise BadRequest("Invalid page number.")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                image.seek(page - 1)
                image.thumbnail((8000, 8000))
                ImageOps.exif_transpose(image, in_place=True)
                if image.mode not in ("1", "P", "RGB", "RGBA", "L", "LA"):
                    image = image.convert("RGB")
                output = io.BytesIO()
                image.save(output, format="PNG")
                output.seek(0)
    except (OSError, ValueError, EOFError, UnidentifiedImageError,
            Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        current_app.logger.warning("Preview failed for %s: %s", item["path"], exc)
        raise BadRequest(f"Unable to render preview: {exc}") from exc
    return send_file(output, mimetype="image/png")


@api.get("/editor/<int:file_id>/<int:page>")
def legacy_editor(file_id, page):
    source_file(file_id)
    if page < 1:
        raise BadRequest("Invalid page number.")
    with database() as db:
        slug = db.execute("SELECT slug FROM editor_slugs WHERE file_id=?", (file_id,)).fetchone()
    return redirect(url_for("api.editor", slug=slug["slug"], page=page))


@api.get("/<slug>/<int:page>")
def editor(slug, page):
    if page < 1:
        raise BadRequest("Invalid page number.")
    with database() as db:
        row = db.execute("SELECT file_id FROM editor_slugs WHERE slug=?", (slug,)).fetchone()
    if not row:
        raise NotFound("File is not present in the catalog.")
    file_id = row["file_id"]
    source_file(file_id)
    return render_template("editor.html", file_id=file_id, page=page)


@api.get("/training")
def training_page():
    return render_template("training.html")


def ml_models():
    root = Path(current_app.config["RUNS"])
    result = []
    if not root.is_dir():
        return result
    with database() as db:
        active = {r["id"] for r in db.execute("SELECT id FROM ml_jobs WHERE kind='train' AND status!='succeeded'")}
    for path in sorted(root.iterdir()):
        if not path.is_dir() or not re.fullmatch(r"run-[a-f0-9]{32}", path.name) or path.name[4:] in active:
            continue
        if not (path / "model.pt").is_file() or not (path / "manifest.json").is_file():
            continue
        try:
            manifest = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            current_app.logger.exception("Cannot read model manifest: %s", path)
            continue
        if manifest.get("background_policy") == "unmarked":
            result.append({"id": path.name, "created": path.stat().st_mtime, "epochs": manifest["epochs"]})
    return result


def worker_available():
    heartbeat = Path(current_app.config["RUNS"]) / ".worker-heartbeat"
    try:
        return time.time() - heartbeat.stat().st_mtime < 20
    except FileNotFoundError:
        return False


def queue_job(kind, payload):
    if not worker_available():
        raise Conflict("The training worker is unavailable. Start the Docker worker service.")
    job_id = uuid.uuid4().hex
    with database() as db:
        db.execute("INSERT INTO ml_jobs (id,kind,status,payload) VALUES (?,?,'queued',?)",
                   (job_id, kind, json.dumps(payload)))
    return jsonify(id=job_id, status="queued"), 202


@api.get("/api/ml")
def ml_status():
    with database() as db:
        rows = db.execute("""
            SELECT w.id, w.file_id, w.page, w.revision, f.path, f.checksum, s.data,
                   (SELECT count(*) FROM mask_tiles m WHERE m.working_id=w.id) AS masks
            FROM working_images w JOIN files f ON f.id=w.file_id AND f.checksum=w.checksum AND f.present=1
            JOIN annotation_shapes s ON s.working_id=w.id WHERE s.data != '[]'
            ORDER BY f.path, w.page
        """).fetchall()
        jobs = [dict(row) for row in db.execute(
            "SELECT * FROM ml_jobs ORDER BY created_at DESC, rowid DESC LIMIT 50")]
    sources = []
    for row in rows:
        item = dict(row)
        item["classes"] = sorted({shape["class_id"] for shape in json.loads(item.pop("data"))})
        sources.append(item)
    for job in jobs:
        job["payload"] = json.loads(job["payload"])
        if job["kind"] == "train":
            metrics = Path(current_app.config["RUNS"]) / f"run-{job['id']}" / "metrics.json"
            if metrics.is_file():
                try:
                    job["metrics"] = json.loads(metrics.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    current_app.logger.exception("Could not read metrics for %s", job["id"])
                    job["metrics_error"] = "Could not read training metrics."
    return jsonify(worker=worker_available(), sources=sources, jobs=jobs, models=ml_models())


@api.post("/api/ml/train")
def ml_train():
    data = request.get_json()
    if (not isinstance(data, dict) or not isinstance(data.get("train"), list) or
            not isinstance(data.get("validation"), list) or not data["train"] or not data["validation"] or
            type(data.get("epochs")) is not int or not 1 <= data["epochs"] <= 50):
        raise BadRequest("Select training and validation pages and 1–50 epochs.")
    ids = data["train"] + data["validation"]
    if any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{32}", item) for item in ids) or len(set(ids)) != len(ids):
        raise BadRequest("Pages must be unique valid working-image IDs.")
    with database() as db:
        rows = {r["id"]: dict(r) for r in db.execute("""
            SELECT w.id,w.file_id,w.revision,w.checksum,f.present,f.checksum AS current_checksum,s.data,
                   (SELECT count(*) FROM mask_tiles m WHERE m.working_id=w.id) AS masks
            FROM working_images w JOIN files f ON f.id=w.file_id
            LEFT JOIN annotation_shapes s ON s.working_id=w.id
        """) if r["id"] in ids}
    if any(i not in rows or not rows[i]["present"] or rows[i]["checksum"] != rows[i]["current_checksum"]
           or not rows[i]["data"] or rows[i]["data"] == "[]" or rows[i]["masks"] for i in ids):
        raise BadRequest("Each page must have saved areas, a current source, and no legacy masks.")
    train_rows, val_rows = [rows[i] for i in data["train"]], [rows[i] for i in data["validation"]]
    if ({r["file_id"] for r in train_rows} & {r["file_id"] for r in val_rows} or
            {r["checksum"] for r in train_rows} & {r["checksum"] for r in val_rows}):
        raise BadRequest("The same source or identical files cannot occur in both splits.")
    return queue_job("train", {"train": data["train"], "validation": data["validation"], "epochs": data["epochs"],
                               "revisions": {i: rows[i]["revision"] for i in ids}})


@api.post("/api/ml/predict")
def ml_predict():
    data = request.get_json()
    if not isinstance(data, dict) or not isinstance(data.get("work_id"), str) or not isinstance(data.get("model"), str):
        raise BadRequest("A working image and model are required.")
    work = working(data["work_id"])
    if data["model"] not in {model["id"] for model in ml_models()}:
        raise BadRequest("Choose a completed model with a background class.")
    return queue_job("predict", {"work_id": work["id"], "checksum": work["checksum"],
                                 "model": data["model"]})


def prediction_image(job_id, name, x=None, y=None):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise NotFound("Prediction not found.")
    with database() as db:
        job = db.execute("SELECT * FROM ml_jobs WHERE id=? AND kind='predict' AND status='succeeded'",
                         (job_id,)).fetchone()
        colors = annotation.palette(db)
    if not job:
        raise NotFound("Prediction not found.")
    work = working(json.loads(job["payload"])["work_id"])
    if x is not None and not annotation.valid_tile(work, x, y):
        raise NotFound("Prediction tile not found.")
    root = Path(current_app.config["RUNS"]) / "predictions" / job_id
    if not (root / f"{name}.png").is_file() or not (root / f"{name}-confidence.png").is_file():
        raise NotFound("Prediction image is missing.")
    with Image.open(root / f"{name}.png") as ids, Image.open(root / f"{name}-confidence.png") as confidence:
        ids = ids.convert("L")
        channels = []
        for offset in (1, 3, 5):
            mapping = [0] + [int(entry["color"][offset:offset + 2], 16) for entry in colors]
            channels.append(ids.point(mapping + [0] * (256 - len(mapping))))
        visible = ids.point([0] + [255] * 255)
        alpha = ImageChops.multiply(confidence.convert("L"), visible)
        image = Image.merge("RGBA", (*channels, alpha))
        output = io.BytesIO()
        image.save(output, format="PNG")
        output.seek(0)
    return send_file(output, mimetype="image/png", max_age=0)


@api.get("/api/ml/predictions/<job_id>/<int:x>/<int:y>")
def ml_prediction_tile(job_id, x, y):
    return prediction_image(job_id, f"{x}-{y}", x, y)


@api.get("/api/ml/predictions/<job_id>/overview")
def ml_prediction_overview(job_id):
    return prediction_image(job_id, "overview")


@api.post("/api/annotations/prepare")
def prepare_annotation():
    data = request.get_json()
    if not isinstance(data, dict) or type(data.get("file_id")) is not int or type(data.get("page")) is not int:
        raise BadRequest("A file ID and page number are required.")
    item, path = source_file(data["file_id"])
    try:
        work = annotation.prepare(current_app.config["DATABASE"], current_app.config["ARTIFACTS"],
                                  item, path, data["page"])
    except (OSError, ValueError, EOFError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, PdfiumError) as exc:
        current_app.logger.warning("Could not prepare %s: %s", item["path"], exc)
        raise BadRequest(f"Unable to prepare image: {exc}") from exc
    return jsonify(work)


def working(work_id):
    if not re.fullmatch(r"[a-f0-9]{32}", work_id):
        raise NotFound("Working image not found.")
    with database() as db:
        work = annotation.get_working(db, work_id)
    if not work:
        raise NotFound("Working image not found.")
    if not work["present"] or work["checksum"] != work["current_checksum"]:
        raise Conflict("The source changed or is no longer in the catalog.")
    source_file(work["file_id"])
    return work


@api.get("/api/annotations/<work_id>")
def annotation_info(work_id):
    work = working(work_id)
    with database() as db:
        tiles = [list(row) for row in db.execute(
            "SELECT x, y FROM mask_tiles WHERE working_id=?", (work_id,))]
        colors = annotation.palette(db)
        row = db.execute("SELECT data FROM annotation_shapes WHERE working_id=?", (work_id,)).fetchone()
        shapes = json.loads(row["data"]) if row else []
    return jsonify(work=dict(work), tiles=tiles, shapes=shapes, palette=colors, tile_size=annotation.TILE_SIZE)


@api.get("/api/annotations/<work_id>/overview")
def annotation_overview(work_id):
    working(work_id)
    path = Path(current_app.config["ARTIFACTS"]) / work_id / "overview.png"
    if not path.is_file():
        raise NotFound("Working image overview is missing.")
    return send_file(path, mimetype="image/png")


@api.get("/api/annotations/<work_id>/image/<int:x>/<int:y>")
def annotation_image_tile(work_id, x, y):
    work = working(work_id)
    if not annotation.valid_tile(work, x, y):
        raise NotFound("Image tile not found.")
    path = Path(current_app.config["ARTIFACTS"]) / work_id / f"{x}-{y}.png"
    if not path.is_file():
        raise NotFound("Working image tile is missing.")
    return send_file(path, mimetype="image/png")


@api.get("/api/annotations/<work_id>/mask/<int:x>/<int:y>")
def annotation_mask_tile(work_id, x, y):
    work = working(work_id)
    if not annotation.valid_tile(work, x, y):
        raise NotFound("Mask tile not found.")
    with database() as db:
        row = db.execute("SELECT png FROM mask_tiles WHERE working_id=? AND x=? AND y=?",
                         (work_id, x, y)).fetchone()
    if not row:
        raise NotFound("Mask tile not found.")
    return send_file(io.BytesIO(row["png"]), mimetype="image/png")


@api.put("/api/annotations/<work_id>/mask")
def save_annotation(work_id):
    work = working(work_id)
    data = request.get_json()
    if (not isinstance(data, dict) or type(data.get("revision")) is not int or
            not isinstance(data.get("tiles"), list) or not 1 <= len(data["tiles"]) <= 512):
        raise BadRequest("A revision and between 1 and 512 mask tiles are required.")
    tiles = []
    seen = set()
    try:
        for tile in data["tiles"]:
            if not isinstance(tile, dict):
                raise ValueError("Invalid tile.")
            x, y = tile.get("x"), tile.get("y")
            if not annotation.valid_tile(work, x, y) or (x, y) in seen:
                raise ValueError("Invalid or repeated tile coordinates.")
            seen.add((x, y))
            tiles.append((work_id, x, y, annotation.decode_mask(tile.get("png"), work, x, y)))
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    try:
        with database() as db:
            db.execute("BEGIN IMMEDIATE")
            current = annotation.get_working(db, work_id)
            if (not current["present"] or current["current_checksum"] != current["checksum"] or
                    current["revision"] != data["revision"]):
                raise Conflict("The source or annotation changed. Reload before saving.")
            db.executemany("""
                INSERT INTO mask_tiles VALUES (?, ?, ?, ?)
                ON CONFLICT(working_id, x, y) DO UPDATE SET png=excluded.png
            """, tiles)
            db.execute("UPDATE working_images SET revision=revision+1 WHERE id=?", (work_id,))
    except sqlite3.Error:
        current_app.logger.exception("Unable to save annotation")
        raise
    return jsonify(revision=data["revision"] + 1)


@api.put("/api/annotations/palette")
def update_palette():
    data = request.get_json()
    try:
        with database() as db:
            result = annotation.save_palette(db, data)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    return jsonify(palette=result)


@api.put("/api/annotations/<work_id>/shapes")
def save_shapes(work_id):
    work = working(work_id)
    data = request.get_json()
    if (not isinstance(data, dict) or type(data.get("revision")) is not int or
            type(data.get("clear_masks", False)) is not bool):
        raise BadRequest("A revision, areas and a valid clear_masks flag are required.")
    try:
        shapes = annotation.validate_shapes(data.get("shapes"), work)
    except ValueError as exc:
        raise BadRequest(str(exc)) from exc
    with database() as db:
        db.execute("BEGIN IMMEDIATE")
        current = annotation.get_working(db, work_id)
        if (not current["present"] or current["current_checksum"] != current["checksum"] or
                current["revision"] != data["revision"]):
            raise Conflict("The source or annotation changed. Reload before saving.")
        db.execute("""
            INSERT INTO annotation_shapes VALUES (?, ?)
            ON CONFLICT(working_id) DO UPDATE SET data=excluded.data
        """, (work_id, json.dumps(shapes)))
        if data.get("clear_masks", False):
            db.execute("DELETE FROM mask_tiles WHERE working_id=?", (work_id,))
        db.execute("UPDATE working_images SET revision=revision+1 WHERE id=?", (work_id,))
    return jsonify(revision=data["revision"] + 1)
