"""Read-only archive discovery and the independent local catalog."""

import hashlib
import json
import os
import re
import sqlite3
import warnings
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.errors import PdfReadError

# The archive contains long, mostly monochrome scans exceeding Pillow's default.
# Keep a finite limit; decoding a large image can still require substantial RAM.
Image.MAX_IMAGE_PIXELS = 350_000_000
IMAGE_EXTENSIONS = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp"}
PDF_EXTENSIONS = {".pdf"}


def connect(database):
    db = sqlite3.connect(database, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def initialize(database, archive):
    with connect(database) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
                extension TEXT NOT NULL, size INTEGER, mtime_ns INTEGER, checksum TEXT,
                metadata TEXT NOT NULL DEFAULT '{}', error TEXT, present INTEGER NOT NULL DEFAULT 1,
                status TEXT NOT NULL DEFAULT 'unreviewed'
            );
            CREATE TABLE IF NOT EXISTS reviews (
                file_a INTEGER NOT NULL REFERENCES files(id), file_b INTEGER NOT NULL REFERENCES files(id),
                checksum_a TEXT NOT NULL, checksum_b TEXT NOT NULL, decision TEXT NOT NULL,
                PRIMARY KEY (file_a, file_b)
            );
            CREATE TABLE IF NOT EXISTS editor_slugs (
                file_id INTEGER PRIMARY KEY REFERENCES files(id),
                slug TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS working_images (
                id TEXT PRIMARY KEY, file_id INTEGER NOT NULL REFERENCES files(id),
                checksum TEXT NOT NULL, page INTEGER NOT NULL, width INTEGER NOT NULL,
                height INTEGER NOT NULL, dpi INTEGER, revision INTEGER NOT NULL DEFAULT 0,
                UNIQUE(file_id, checksum, page)
            );
            CREATE TABLE IF NOT EXISTS mask_tiles (
                working_id TEXT NOT NULL REFERENCES working_images(id),
                x INTEGER NOT NULL, y INTEGER NOT NULL, png BLOB NOT NULL,
                PRIMARY KEY (working_id, x, y)
            );
            CREATE TABLE IF NOT EXISTS annotation_shapes (
                working_id TEXT PRIMARY KEY REFERENCES working_images(id),
                data TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ml_jobs (
                id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
                payload TEXT NOT NULL, error TEXT, progress TEXT,
                created_at TEXT NOT NULL DEFAULT (datetime('now')),
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            );
        """)
        saved = db.execute("SELECT value FROM settings WHERE key='archive'").fetchone()
        if saved and saved["value"] != str(archive):
            raise ValueError("This catalog belongs to a different archive; choose a different database.")
        db.execute("INSERT OR IGNORE INTO settings VALUES ('archive', ?)", (str(archive),))
        assign_editor_slugs(db)


def assign_editor_slugs(db):
    rows = db.execute("""
        SELECT f.id, f.name FROM files f
        LEFT JOIN editor_slugs s ON s.file_id=f.id
        WHERE s.file_id IS NULL ORDER BY f.id
    """).fetchall()
    for row in rows:
        stem = Path(row["name"]).stem
        slug = re.sub(r"[\W_]+", "-", stem, flags=re.UNICODE).strip("-")
        if not slug or slug.lower() in {"api", "static", "editor"}:
            slug = f"file-{row['id']}"
        if db.execute("SELECT 1 FROM editor_slugs WHERE slug=?", (slug,)).fetchone():
            slug = f"{slug}~{row['id']}"
        db.execute("INSERT INTO editor_slugs (file_id, slug) VALUES (?, ?)", (row["id"], slug))


def inspect_file(path):
    metadata = {}
    extension = path.suffix.lower()
    if extension in IMAGE_EXTENSIONS:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                dpi = image.info.get("dpi")
                metadata = {
                    "format": image.format, "width": image.width, "height": image.height,
                    "mode": image.mode, "pages": getattr(image, "n_frames", 1),
                    "dpi": [float(value) for value in dpi] if dpi else None,
                    "bits_per_sample": image.tag_v2.get(258) if hasattr(image, "tag_v2") else None,
                }
    elif extension in PDF_EXTENSIONS:
        reader = PdfReader(path, strict=False)
        if reader.is_encrypted:
            raise ValueError("Encrypted PDF cannot be inspected.")
        metadata = {"format": "PDF", "pages": len(reader.pages)}
    return metadata


def checksum_file(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def discover(database, archive):
    archive = Path(archive)
    if not archive.is_dir():
        raise ValueError(f"Archive directory does not exist: {archive}")
    records = []

    def walk_error(error):
        raise error

    for root, dirs, names in os.walk(archive, followlinks=False, onerror=walk_error):
        dirs[:] = sorted(d for d in dirs if not (Path(root) / d).is_symlink())
        for name in sorted(names):
            path = Path(root) / name
            if path.is_symlink() or not path.is_file():
                continue
            relative = path.relative_to(archive).as_posix()
            extension = path.suffix.lower()
            size = mtime = checksum = None
            metadata = {}
            error = None
            try:
                before = path.stat()
                size, mtime = before.st_size, before.st_mtime_ns
                checksum = checksum_file(path)
                try:
                    metadata = inspect_file(path)
                except (OSError, ValueError, SyntaxError, EOFError, UnidentifiedImageError,
                        Image.DecompressionBombError, Image.DecompressionBombWarning, PdfReadError) as exc:
                    error = f"Metadata: {exc}"
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise OSError("File changed during discovery; rescan the archive.")
            except OSError as exc:
                checksum = None
                error = f"Read error: {exc}"
            records.append((relative, name, extension, size, mtime, checksum, json.dumps(metadata), error))

    with connect(database) as db:
        db.execute("UPDATE files SET present=0")
        db.executemany("""
            INSERT INTO files (path, name, extension, size, mtime_ns, checksum, metadata, error, present)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)
            ON CONFLICT(path) DO UPDATE SET
                name=excluded.name, extension=excluded.extension, size=excluded.size,
                mtime_ns=excluded.mtime_ns, checksum=excluded.checksum,
                metadata=excluded.metadata, error=excluded.error, present=1,
                status=CASE WHEN files.checksum IS NOT excluded.checksum THEN 'unreviewed' ELSE files.status END
        """, records)
        assign_editor_slugs(db)
        db.execute("INSERT OR REPLACE INTO settings VALUES ('last_import', datetime('now'))")
    return len(records)


def file_records(db):
    rows = db.execute("""
        SELECT f.*, s.slug AS editor_slug FROM files f
        JOIN editor_slugs s ON s.file_id=f.id
        WHERE f.present=1 ORDER BY f.path COLLATE NOCASE
    """).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["metadata"] = json.loads(item["metadata"])
        result.append(item)
    return result


def relationships(db, files):
    by_checksum = {}
    by_stem = {}
    by_series = {}
    for item in files:
        if item["checksum"]:
            by_checksum.setdefault(item["checksum"], []).append(item)
        path = Path(item["path"])
        if item["extension"] in IMAGE_EXTENSIONS | PDF_EXTENSIONS:
            key = (str(path.parent).casefold(), path.stem.casefold())
            by_stem.setdefault(key, []).append(item)
            match = re.fullmatch(r"(.+?)(?:_list_|_list| list|_|-)(\d+)", path.stem, re.IGNORECASE)
            if match:
                key = (str(path.parent).casefold(), match.group(1).casefold(), item["extension"])
                by_series.setdefault(key, []).append((item, int(match.group(2))))
    pairs = {}
    for groups, reason in ((by_checksum, "Identical SHA-256"), (by_stem, "Same filename stem and folder")):
        for group in groups.values():
            for i, first in enumerate(group):
                for second in group[i + 1:]:
                    if reason.startswith("Same") and first["extension"] == second["extension"]:
                        continue
                    a, b = sorted((first, second), key=lambda x: x["id"])
                    pair = pairs.setdefault((a["id"], b["id"]), {"a": a, "b": b, "reasons": []})
                    pair["reasons"].append(reason)
    for group in by_series.values():
        for i, (first, first_page) in enumerate(group):
            for second, second_page in group[i + 1:]:
                if abs(first_page - second_page) != 1:
                    continue
                a, b = sorted((first, second), key=lambda x: x["id"])
                pair = pairs.setdefault((a["id"], b["id"]), {"a": a, "b": b, "reasons": []})
                pair["reasons"].append("Similar numbered filenames (possible page series)")
    reviews = {(r["file_a"], r["file_b"]): r for r in db.execute("SELECT * FROM reviews")}
    for key, pair in pairs.items():
        review = reviews.get(key)
        pair["decision"] = (
            review["decision"] if review and review["checksum_a"] == pair["a"]["checksum"]
            and review["checksum_b"] == pair["b"]["checksum"] else "pending"
        )
    return list(pairs.values())
