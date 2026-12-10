import json
import tempfile
import unittest
from pathlib import Path

from app.catalog import connect, initialize
from backup import create_backup, verify_backup


class BackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.state = self.root / "state"
        self.state.mkdir()
        self.database = self.state / "catalog.sqlite3"
        initialize(self.database, self.archive)
        self.work_id = "a" * 32
        with connect(self.database) as db:
            db.execute("INSERT INTO files (id,path,name,extension) VALUES (1,'scan.png','scan.png','.png')")
            db.execute("INSERT INTO working_images (id,file_id,checksum,page,width,height,revision) "
                       "VALUES (?,1,'hash',1,513,10,1)", (self.work_id,))
            db.execute("INSERT INTO annotation_shapes VALUES (?,?)", (self.work_id, json.dumps([{"id": "saved"}])))
        self.artifacts = Path(str(self.database) + ".artifacts") / self.work_id
        self.artifacts.mkdir(parents=True)
        for name in ("overview.png", "0-0.png", "1-0.png"):
            (self.artifacts / name).write_bytes(name.encode())
        self.models = self.root / "models"
        (self.models / "experiment").mkdir(parents=True)
        (self.models / "experiment" / "model.pt").write_bytes(b"model")
        self.destination = self.root / "backups"

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_copies_catalog_tiles_and_models_and_detects_corruption(self):
        backup = create_backup(self.database, self.models, self.destination)
        manifest = verify_backup(backup)
        self.assertEqual(manifest["working_images"], 1)
        with connect(self.database) as db:
            db.execute("UPDATE working_images SET revision=2")
        with connect(backup / "catalog.sqlite3") as db:
            self.assertEqual(db.execute("SELECT revision FROM working_images").fetchone()[0], 1)
            self.assertEqual(json.loads(db.execute("SELECT data FROM annotation_shapes").fetchone()[0])[0]["id"], "saved")
        self.assertEqual((backup / "training-runs/experiment/model.pt").read_bytes(), b"model")
        (backup / "catalog.sqlite3.artifacts" / self.work_id / "0-0.png").write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "checksum"):
            verify_backup(backup)

    def test_missing_working_tile_does_not_publish_partial_backup(self):
        (self.artifacts / "1-0.png").unlink()
        with self.assertRaisesRegex(ValueError, "missing"):
            create_backup(self.database, self.models, self.destination)
        self.assertEqual(list(self.destination.iterdir()), [])

    def test_backup_cannot_write_into_source_archive(self):
        destination = self.archive / "backups"
        with self.assertRaisesRegex(ValueError, "outside the source archive"):
            create_backup(self.database, self.models, destination)
        self.assertFalse(destination.exists())


if __name__ == "__main__":
    unittest.main()
