"""Full-resolution working tiles and independently stored segmentation masks."""

import base64
import binascii
import io
import json
import math
import os
import re
import tempfile
import threading
import uuid
import warnings
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageOps

from .catalog import IMAGE_EXTENSIONS, checksum_file, connect

TILE_SIZE = 512
PDF_DPI = 200
MAX_PIXELS = 350_000_000
PALETTE = [
    {"id": 1, "name": "Coal", "color": "#d6a5ff"},
    {"id": 2, "name": "Conglomerate", "color": "#c78750"},
    {"id": 3, "name": "Sandstone", "color": "#e6b94c"},
    {"id": 4, "name": "Siltstone", "color": "#7c9a65"},
    {"id": 5, "name": "Claystone", "color": "#7895bb"},
]
_prepare_lock = threading.Lock()


def palette(db):
    row = db.execute("SELECT value FROM settings WHERE key='palette'").fetchone()
    return json.loads(row["value"]) if row else PALETTE


def save_palette(db, colors):
    if not isinstance(colors, dict) or set(colors) != {str(p["id"]) for p in PALETTE}:
        raise ValueError("A color is required for every class.")
    if any(not isinstance(value, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", value) for value in colors.values()):
        raise ValueError("Colors must be six-digit hexadecimal values.")
    result = [{**entry, "color": colors[str(entry["id"])].lower()} for entry in PALETTE]
    db.execute("INSERT OR REPLACE INTO settings VALUES ('palette', ?)", (json.dumps(result),))
    return result


def _render_pdf(path, page):
    document = pdfium.PdfDocument(path)
    try:
        if page < 1 or page > len(document):
            raise ValueError("Page number is outside this PDF.")
        pdf_page = document[page - 1]
        try:
            width, height = pdf_page.get_size()
            scale = PDF_DPI / 72
            if math.ceil(width * scale) * math.ceil(height * scale) > MAX_PIXELS:
                raise ValueError("PDF page exceeds the 350 million pixel safety limit at 200 dpi.")
            bitmap = pdf_page.render(scale=scale)
            try:
                return bitmap.to_pil().copy()
            finally:
                bitmap.close()
        finally:
            pdf_page.close()
    finally:
        document.close()


def prepare(database, artifacts, item, path, page):
    if not item["checksum"] or item["error"]:
        raise ValueError("This file must be read successfully during discovery before annotation.")
    if item["extension"] not in IMAGE_EXTENSIONS | {".pdf"}:
        raise ValueError("This file format cannot be annotated.")
    if page < 1:
        raise ValueError("Invalid page number.")
    with _prepare_lock:
        with connect(database) as db:
            existing = db.execute(
                "SELECT * FROM working_images WHERE file_id=? AND checksum=? AND page=?",
                (item["id"], item["checksum"], page),
            ).fetchone()
        if existing:
            if not (Path(artifacts) / existing["id"] / "overview.png").is_file():
                raise ValueError("Working image files are missing. Restore the artifacts backup.")
            return dict(existing)
        if checksum_file(path) != item["checksum"]:
            raise ValueError("Source content changed since discovery. Rescan before annotating.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            if item["extension"] == ".pdf":
                image = _render_pdf(path, page)
            else:
                with Image.open(path) as source:
                    source.seek(page - 1)
                    image = ImageOps.exif_transpose(source)
            try:
                if image.width * image.height > MAX_PIXELS:
                    raise ValueError("Image exceeds the 350 million pixel safety limit.")
                width, height = image.size
                if image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA"):
                    converted = image.convert("RGB")
                    image.close()
                    image = converted
                work_id = uuid.uuid4().hex
                root = Path(artifacts)
                root.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".preparing-", dir=root) as temp:
                    directory = Path(temp)
                    overview = image.copy()
                    overview.thumbnail((2048, 2048))
                    overview.save(directory / "overview.png")
                    overview.close()
                    for y in range(math.ceil(height / TILE_SIZE)):
                        for x in range(math.ceil(width / TILE_SIZE)):
                            box = (x * TILE_SIZE, y * TILE_SIZE,
                                   min((x + 1) * TILE_SIZE, width),
                                   min((y + 1) * TILE_SIZE, height))
                            with image.crop(box) as tile:
                                tile.save(directory / f"{x}-{y}.png")
                    if checksum_file(path) != item["checksum"]:
                        raise ValueError("Source content changed during preparation. Rescan and try again.")
                    os.rename(directory, root / work_id)
                with connect(database) as db:
                    db.execute("""
                        INSERT INTO working_images (id, file_id, checksum, page, width, height, dpi)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                    """, (work_id, item["id"], item["checksum"], page, width, height,
                          PDF_DPI if item["extension"] == ".pdf" else None))
                    return dict(db.execute("SELECT * FROM working_images WHERE id=?", (work_id,)).fetchone())
            finally:
                image.close()


def get_working(db, work_id):
    return db.execute("""
        SELECT w.*, f.path, f.present, f.checksum AS current_checksum
        FROM working_images w JOIN files f ON f.id=w.file_id WHERE w.id=?
    """, (work_id,)).fetchone()


def valid_tile(work, x, y):
    return (isinstance(x, int) and not isinstance(x, bool) and
            isinstance(y, int) and not isinstance(y, bool) and
            0 <= x < math.ceil(work["width"] / TILE_SIZE) and
            0 <= y < math.ceil(work["height"] / TILE_SIZE))


def decode_mask(data, work, x, y):
    if not isinstance(data, str) or not data.startswith("data:image/png;base64,"):
        raise ValueError("Mask tiles must be PNG images.")
    try:
        raw = base64.b64decode(data.split(",", 1)[1], validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            if image.format != "PNG" or image.size != (TILE_SIZE, TILE_SIZE):
                raise ValueError("Invalid mask tile dimensions or format.")
            image = image.convert("RGBA")
            r, g, b, a = image.getextrema()
            if r[1] > len(PALETTE) or g != (0, 0) or b != (0, 0) or a != (255, 255):
                raise ValueError("Mask contains invalid class values.")
            valid_width = min(TILE_SIZE, work["width"] - x * TILE_SIZE)
            valid_height = min(TILE_SIZE, work["height"] - y * TILE_SIZE)
            channel = image.getchannel("R")
            if ((valid_width < TILE_SIZE and channel.crop((valid_width, 0, TILE_SIZE, TILE_SIZE)).getbbox()) or
                    (valid_height < TILE_SIZE and channel.crop((0, valid_height, TILE_SIZE, TILE_SIZE)).getbbox())):
                raise ValueError("Mask extends beyond the source page.")
            return raw
    except (binascii.Error, OSError) as exc:
        raise ValueError(f"Invalid mask image: {exc}") from exc


def validate_shapes(shapes, work):
    if not isinstance(shapes, list) or len(shapes) > 5000:
        raise ValueError("A list of up to 5,000 areas is required.")
    seen = set()
    result = []
    for shape in shapes:
        if not isinstance(shape, dict):
            raise ValueError("Invalid area.")
        shape_id, class_id, points = shape.get("id"), shape.get("class_id"), shape.get("points")
        if not isinstance(shape_id, str) or not re.fullmatch(r"[a-f0-9-]{36}", shape_id) or shape_id in seen:
            raise ValueError("Invalid or repeated area ID.")
        if type(class_id) is not int or not 1 <= class_id <= len(PALETTE):
            raise ValueError("Invalid area class.")
        if not isinstance(points, list) or len(points) != 4:
            raise ValueError("Each area must have four corners.")
        for point in points:
            if (not isinstance(point, list) or len(point) != 2 or
                    any(type(value) not in (int, float) or not math.isfinite(value) for value in point) or
                    not 0 <= point[0] <= work["width"] or not 0 <= point[1] <= work["height"]):
                raise ValueError("Area corners must lie within the working image.")
        crosses = []
        for i in range(4):
            a, b, c = points[i], points[(i + 1) % 4], points[(i + 2) % 4]
            crosses.append((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0]))
        if not (all(cross > 1e-6 for cross in crosses) or all(cross < -1e-6 for cross in crosses)):
            raise ValueError("Areas must be non-degenerate convex quadrilaterals.")
        seen.add(shape_id)
        result.append({"id": shape_id, "class_id": class_id, "points": points})
    return result
