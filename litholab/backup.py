"""Create and verify independent LithoLab state backups."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from app.annotation import TILE_SIZE


def digest(path):
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def copy_checked(source, target):
    if source.is_symlink() or not source.is_file():
        raise ValueError(f"Required regular file is missing or unsafe: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    before = source.stat()
    shutil.copyfile(source, target)
    after = source.stat()
    if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
            after.st_size, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError(f"File changed while being backed up: {source}")
    if digest(source) != digest(target):
        raise ValueError(f"Backup copy differs from source: {source}")


def model_files(root):
    if root.is_symlink() or not root.is_dir():
        raise ValueError(f"Model directory is missing or unsafe: {root}")
    files = {}
    for current, dirs, names in os.walk(root, followlinks=False):
        for name in dirs + names:
            path = Path(current) / name
            if path.is_symlink():
                raise ValueError(f"Symlinks are not supported in model backups: {path}")
        for name in names:
            path = Path(current) / name
            stat = path.stat()
            if not path.is_file():
                raise ValueError(f"Unsupported model artifact: {path}")
            files[path.relative_to(root).as_posix()] = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    return files


def check_database(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        result = db.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise ValueError(f"Catalog integrity check failed: {result}")
        foreign = db.execute("PRAGMA foreign_key_check").fetchall()
        if foreign:
            raise ValueError(f"Catalog foreign key check failed: {foreign}")
        archive = db.execute("SELECT value FROM settings WHERE key='archive'").fetchone()
        if not archive:
            raise ValueError("Catalog is missing its archive identity.")
        works = db.execute("SELECT id, width, height FROM working_images").fetchall()
    return archive[0], works


def required_artifacts(works):
    for work_id, width, height in works:
        if not re.fullmatch(r"[a-f0-9]{32}", work_id) or width <= 0 or height <= 0:
            raise ValueError(f"Invalid working image in catalog: {work_id}")
        yield f"{work_id}/overview.png"
        for y in range((height + TILE_SIZE - 1) // TILE_SIZE):
            for x in range((width + TILE_SIZE - 1) // TILE_SIZE):
                yield f"{work_id}/{x}-{y}.png"


def verify_backup(root):
    root = root.resolve()
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("format") != 1 or not isinstance(manifest.get("files"), dict):
        raise ValueError("Invalid or unsupported backup manifest.")
    files = manifest["files"]
    for name, metadata in files.items():
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or relative.as_posix() != name:
            raise ValueError(f"Unsafe backup path: {name}")
        path = root.joinpath(*relative.parts)
        if any(part.is_symlink() for part in [path, *path.parents] if part != root):
            raise ValueError(f"Symlink in backup: {name}")
        if not path.is_file() or path.stat().st_size != metadata["size"] or digest(path) != metadata["sha256"]:
            raise ValueError(f"Backup file missing or failed checksum: {name}")
    if "catalog.sqlite3" not in files:
        raise ValueError("Catalog is missing from the backup manifest.")
    archive, works = check_database(root / "catalog.sqlite3")
    if archive != manifest["archive"]:
        raise ValueError("Archive identity does not match the catalog.")
    for name in required_artifacts(works):
        if f"catalog.sqlite3.artifacts/{name}" not in files:
            raise ValueError(f"Working image is incomplete: {name}")
    return manifest


def create_backup(database, models, destination):
    database = database.resolve()
    models = models.resolve()
    destination = destination.resolve()
    artifacts = Path(str(database) + ".artifacts")
    if not database.is_file():
        raise ValueError(f"Catalog does not exist: {database}")
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as db:
        row = db.execute("SELECT value FROM settings WHERE key='archive'").fetchone()
    if not row:
        raise ValueError("Catalog is missing its archive identity.")
    archive_path = Path(row[0]).resolve()
    if destination == archive_path or archive_path in destination.parents:
        raise ValueError("Backup destination must be outside the source archive.")
    for source in (database.parent, artifacts, models):
        if destination == source or source in destination.parents:
            raise ValueError("Backup destination must be separate from catalog and model storage.")
    destination.mkdir(parents=True, exist_ok=True)
    model_snapshot = model_files(models)
    name = f"litholab-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:8]}"
    with tempfile.TemporaryDirectory(prefix=".litholab-backup-", dir=destination) as temp:
        root = Path(temp)
        catalog = root / "catalog.sqlite3"
        with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True) as source:
            with sqlite3.connect(catalog) as target:
                source.backup(target)
        archive, works = check_database(catalog)
        if archive != row[0]:
            raise ValueError("The catalog archive identity changed during backup.")
        artifact_root = root / "catalog.sqlite3.artifacts"
        artifact_root.mkdir()
        for name_part in required_artifacts(works):
            source = artifacts / name_part
            if source.parent.is_symlink():
                raise ValueError(f"Unsafe working image directory: {source.parent}")
            copy_checked(source, artifact_root / name_part)
        model_root = root / "training-runs"
        model_root.mkdir()
        for name_part in sorted(model_snapshot):
            copy_checked(models / name_part, model_root / name_part)
        if model_files(models) != model_snapshot:
            raise ValueError("Training artifacts changed during backup; stop training and retry.")
        files = {}
        for path in sorted(root.rglob("*")):
            if path.is_file():
                files[path.relative_to(root).as_posix()] = {"size": path.stat().st_size, "sha256": digest(path)}
        manifest = {"format": 1, "created_utc": datetime.now(timezone.utc).isoformat(),
                    "archive": archive, "working_images": len(works), "files": files}
        (root / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        verify_backup(root)
        final = destination / name
        os.rename(root, final)
    return final


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create")
    create.add_argument("--models", type=Path, default=Path("/models"))
    create.add_argument("--destination", type=Path, default=Path("/backups"))
    verify = commands.add_parser("verify")
    verify.add_argument("path", type=Path)
    args = parser.parse_args()
    if args.command == "create":
        print(create_backup(Path(os.environ["LITHOLAB_DATABASE"]), args.models, args.destination))
    else:
        manifest = verify_backup(args.path)
        print(f"Verified {len(manifest['files'])} files and {manifest['working_images']} working images.")


if __name__ == "__main__":
    main()
