import io
import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app import create_app
from app.catalog import connect, discover


class MLTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.database = self.root / "state" / "catalog.sqlite3"
        self.runs = self.root / "runs"
        self.runs.mkdir()
        self.app = create_app({"TESTING": True, "DATABASE": str(self.database), "ARCHIVE": str(self.archive),
                               "RUNS": str(self.runs)})
        self.client = self.app.test_client()
        for name, color in (("a.png", 50), ("b.png", 100)):
            Image.new("L", (128, 128), color).save(self.archive / name)
        discover(self.database, self.archive)
        with connect(self.database) as db:
            ids = [row["id"] for row in db.execute("SELECT id FROM files ORDER BY path")]
        self.works = []
        for file_id in ids:
            work = self.client.post("/api/annotations/prepare", json={"file_id": file_id, "page": 1}).get_json()
            shape = {"id": "00000000-0000-4000-8000-000000000001", "class_id": 1,
                     "points": [[1, 1], [80, 1], [80, 80], [1, 80]]}
            response = self.client.put(f"/api/annotations/{work['id']}/shapes",
                                       json={"revision": 0, "shapes": [shape]})
            self.assertEqual(response.status_code, 200)
            self.works.append(work["id"])
        (self.runs / ".worker-heartbeat").touch()

    def tearDown(self):
        self.tmp.cleanup()

    def test_training_queue_requires_disjoint_sources_and_snapshots_revisions(self):
        first, second = self.works
        url = "/api/ml/train"
        self.assertEqual(self.client.post(url, json={"train": [first], "validation": [first], "epochs": 1}).status_code, 400)
        result = self.client.post(url, json={"train": [first], "validation": [second], "epochs": 1})
        self.assertEqual(result.status_code, 202)
        status = self.client.get("/api/ml").get_json()
        self.assertEqual(status["jobs"][0]["payload"]["revisions"], {first: 1, second: 1})
        (self.runs / ".worker-heartbeat").unlink()
        self.assertEqual(self.client.post(url, json={"train": [first], "validation": [second], "epochs": 1}).status_code, 409)

    def test_prediction_overlay_is_separate_and_background_transparent(self):
        job = "a" * 32
        directory = self.runs / "predictions" / job
        directory.mkdir(parents=True)
        labels = Image.new("L", (128, 128), 0)
        labels.putpixel((1, 1), 1)
        labels.save(directory / "0-0.png")
        Image.new("L", (128, 128), 128).save(directory / "0-0-confidence.png")
        with connect(self.database) as db:
            db.execute("INSERT INTO ml_jobs (id,kind,status,payload) VALUES (?,?,?,?)",
                       (job, "predict", "succeeded", json.dumps({"work_id": self.works[0]})))
        response = self.client.get(f"/api/ml/predictions/{job}/0/0")
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as image:
            self.assertEqual(image.getpixel((0, 0))[3], 0)
            self.assertEqual(image.getpixel((1, 1))[3], 128)
        self.assertEqual(self.client.get(f"/api/ml/predictions/{job}/1/0").status_code, 404)


if __name__ == "__main__":
    unittest.main()
