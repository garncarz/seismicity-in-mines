import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

HAS_ML = all(importlib.util.find_spec(name) for name in ("numpy", "torch"))
if HAS_ML:
    from PIL import Image

    from app.catalog import connect, initialize
    from train import IGNORE, load_sources, read_patch


@unittest.skipUnless(HAS_ML, "Optional training dependencies are not installed")
class TrainingTests(unittest.TestCase):
    def test_patch_ignores_unannotated_pixels_and_respects_overlap_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "work").mkdir()
            Image.new("L", (128, 128), 170).save(root / "work" / "0-0.png")
            source = {"id": "work", "width": 128, "height": 128, "shapes": [
                {"class_id": 1, "points": [[10, 10], [50, 10], [50, 50], [10, 50]]},
                {"class_id": 3, "points": [[30, 30], [70, 30], [70, 70], [30, 70]]},
            ]}
            image, mask = read_patch(source, root, 0, 0)
            self.assertEqual(image[0, 0], 170)
            self.assertEqual(mask[0, 0], IGNORE)
            self.assertEqual(mask[15, 15], 0)
            self.assertEqual(mask[35, 35], 2)
            _, automatic = read_patch(source, root, 0, 0, background=True)
            self.assertEqual(automatic[0, 0], 0)
            self.assertEqual(automatic[15, 15], 1)
            self.assertEqual(automatic[35, 35], 3)
            source["width"], source["height"] = 80, 80
            _, padded = read_patch(source, root, 0, 0, background=True)
            self.assertEqual(padded[79, 79], 0)
            self.assertEqual(padded[80, 79], IGNORE)
            self.assertEqual(padded[79, 80], IGNORE)

    def test_pages_of_same_file_cannot_cross_the_split(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "archive"
            archive.mkdir()
            data = b"source"
            (archive / "scan.pdf").write_bytes(data)
            checksum = hashlib.sha256(data).hexdigest()
            database = root / "catalog.sqlite3"
            initialize(database, archive)
            shapes = json.dumps([{"id": "00000000-0000-4000-8000-000000000001",
                                  "class_id": 1, "points": [[1, 1], [20, 1], [20, 20], [1, 20]]}])
            with connect(database) as db:
                db.execute("INSERT INTO files (id,path,name,extension,checksum) VALUES (1,?,?,?,?)",
                           ("scan.pdf", "scan.pdf", ".pdf", checksum))
                for page in (1, 2):
                    work_id = f"work{page}"
                    db.execute("INSERT INTO working_images (id,file_id,checksum,page,width,height) VALUES (?,?,?,?,?,?)",
                               (work_id, 1, checksum, page, 128, 128))
                    db.execute("INSERT INTO annotation_shapes VALUES (?,?)", (work_id, shapes))
            with self.assertRaisesRegex(ValueError, "same source"):
                load_sources(database, archive, ["work1"], ["work2"])
            with self.assertRaisesRegex(ValueError, "Annotations changed"):
                load_sources(database, archive, ["work1"], ["work2"],
                             {"work1": 999, "work2": 0})


if __name__ == "__main__":
    unittest.main()
