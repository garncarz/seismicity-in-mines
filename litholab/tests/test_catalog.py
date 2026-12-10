import hashlib
import base64
import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image
from pypdf import PdfWriter

from app import create_app
from app.catalog import connect, discover, file_records, relationships


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.archive = self.root / "archive"
        self.archive.mkdir()
        self.database = self.root / "state" / "catalog.sqlite3"
        self.app = create_app({"TESTING": True, "ARCHIVE": str(self.archive), "DATABASE": str(self.database)})
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def scan(self):
        return discover(self.database, self.archive)

    def records(self):
        with connect(self.database) as db:
            return file_records(db)

    def test_discovery_metadata_errors_and_immutable_archive(self):
        (self.archive / "nested").mkdir()
        image = self.archive / "nested" / "scan.TIF"
        Image.new("L", (23, 41), 128).save(image, dpi=(300, 300))
        (self.archive / "broken.png").write_bytes(b"not an image")
        (self.archive / "notes.txt").write_text("source notes")
        pdf = PdfWriter()
        pdf.add_blank_page(width=100, height=200)
        pdf.add_blank_page(width=100, height=200)
        with (self.archive / "report.pdf").open("wb") as stream:
            pdf.write(stream)
        before = {p.relative_to(self.archive): p.read_bytes() for p in self.archive.rglob("*") if p.is_file()}

        self.assertEqual(self.scan(), 4)
        records = {r["path"]: r for r in self.records()}
        scan = records["nested/scan.TIF"]
        self.assertEqual((scan["metadata"]["width"], scan["metadata"]["height"]), (23, 41))
        self.assertEqual(scan["metadata"]["mode"], "L")
        self.assertEqual(scan["metadata"]["pages"], 1)
        self.assertEqual(scan["checksum"], hashlib.sha256(image.read_bytes()).hexdigest())
        self.assertEqual(records["report.pdf"]["metadata"]["pages"], 2)
        self.assertIn("Metadata:", records["broken.png"]["error"])
        self.assertIsNone(records["notes.txt"]["error"])
        self.assertEqual(before, {p.relative_to(self.archive): p.read_bytes() for p in self.archive.rglob("*") if p.is_file()})
        self.assertEqual(self.client.get(f"/api/files/{scan['id']}/preview").status_code, 200)
        self.assertEqual(self.client.get(f"/api/files/{records['broken.png']['id']}/preview").status_code, 400)
        self.assertEqual(self.client.get(f"/api/files/{records['notes.txt']['id']}/preview").status_code, 400)
        response = self.client.get(f"/api/files/{records['report.pdf']['id']}/preview")
        self.assertEqual(response.mimetype, "application/pdf")
        response.close()

    def test_relationships_are_suggestions_and_reviews_follow_content(self):
        Image.new("RGB", (10, 10), "red").save(self.archive / "scan.tif")
        Image.new("RGB", (10, 10), "blue").save(self.archive / "scan.png")
        (self.archive / "copy.png").write_bytes((self.archive / "scan.png").read_bytes())
        self.scan()
        with connect(self.database) as db:
            pairs = relationships(db, file_records(db))
        self.assertEqual(len(pairs), 2)
        variants = next(p for p in pairs if "Same filename stem and folder" in p["reasons"])
        duplicate = next(p for p in pairs if "Identical SHA-256" in p["reasons"])
        self.assertEqual(variants["decision"], "pending")
        self.assertEqual(duplicate["decision"], "pending")
        a, b = variants["a"]["id"], variants["b"]["id"]
        self.assertEqual(self.client.put(f"/api/relationships/{a}/{b}", json={"decision": "accepted"}).status_code, 200)
        self.scan()
        with connect(self.database) as db:
            self.assertEqual(next(p for p in relationships(db, file_records(db)) if (p["a"]["id"], p["b"]["id"]) == (a, b))["decision"], "accepted")
        Image.new("RGB", (10, 10), "green").save(self.archive / "scan.png")
        self.scan()
        with connect(self.database) as db:
            self.assertEqual(next(p for p in relationships(db, file_records(db)) if (p["a"]["id"], p["b"]["id"]) == (a, b))["decision"], "pending")

    def test_rescan_status_missing_and_stale_preview(self):
        path = self.archive / "scan.png"
        Image.new("RGB", (10, 10), "red").save(path)
        self.scan()
        file_id = self.records()[0]["id"]
        self.assertEqual(self.client.patch(f"/api/files/{file_id}", json={"status": "processed"}).status_code, 200)
        self.scan()
        self.assertEqual(self.records()[0]["status"], "processed")
        Image.new("RGB", (12, 12), "blue").save(path)
        self.assertEqual(self.client.get(f"/api/files/{file_id}/preview").status_code, 400)
        self.scan()
        self.assertEqual(self.records()[0]["status"], "unreviewed")
        path.unlink()
        self.scan()
        self.assertEqual(self.records(), [])
        self.assertEqual(self.client.get(f"/api/files/{file_id}/preview").status_code, 404)

    def test_numbered_files_are_only_suggested_as_page_series(self):
        Image.new("L", (5, 5), 1).save(self.archive / "C102_1.tif")
        Image.new("L", (5, 5), 2).save(self.archive / "C102_2.tif")
        Image.new("L", (5, 5), 3).save(self.archive / "C103_2.tif")
        self.scan()
        with connect(self.database) as db:
            pairs = relationships(db, file_records(db))
        self.assertEqual(len(pairs), 1)
        self.assertEqual(pairs[0]["decision"], "pending")
        self.assertIn("Similar numbered filenames (possible page series)", pairs[0]["reasons"])

    def test_corrupt_pdf_is_reported_without_aborting_discovery(self):
        (self.archive / "broken.pdf").write_bytes(b"not a pdf")
        (self.archive / "notes.txt").write_text("intact")
        self.assertEqual(self.scan(), 2)
        records = {record["name"]: record for record in self.records()}
        self.assertIn("Metadata:", records["broken.pdf"]["error"])
        self.assertIsNone(records["notes.txt"]["error"])

    def test_multipage_tiff_and_skipped_symlinks(self):
        first, second = Image.new("L", (10, 20)), Image.new("L", (15, 25))
        first.save(self.archive / "pages.tif", save_all=True, append_images=[second])
        (self.archive / "outside.png").symlink_to(self.root / "elsewhere.png")
        self.scan()
        record = self.records()[0]
        self.assertEqual(len(self.records()), 1)
        self.assertEqual(record["metadata"]["pages"], 2)
        response = self.client.get(f"/api/files/{record['id']}/preview?page=2")
        self.assertEqual(response.status_code, 200)
        with Image.open(io.BytesIO(response.data)) as preview:
            self.assertEqual(preview.size, (15, 25))
        self.assertEqual(self.client.get(f"/api/files/{record['id']}/preview?page=3").status_code, 400)

    def test_database_must_be_outside_archive_and_bound_to_archive(self):
        with self.assertRaises(ValueError):
            create_app({"ARCHIVE": str(self.archive), "DATABASE": str(self.archive / "catalog.sqlite3")})
        other = self.root / "other"
        other.mkdir()
        with self.assertRaises(ValueError):
            create_app({"ARCHIVE": str(other), "DATABASE": str(self.database)})

    def test_editor_urls_are_stable_and_disambiguate_files(self):
        first = self.archive / "C-128_96.pdf"
        writer = PdfWriter()
        writer.add_blank_page(width=100, height=200)
        writer.add_blank_page(width=100, height=200)
        with first.open("wb") as stream:
            writer.write(stream)
        self.scan()
        original = self.records()[0]
        self.assertEqual(original["editor_slug"], "C-128-96")
        response = self.client.get("/C-128-96/2")
        self.assertEqual(response.status_code, 200)
        self.assertIn(f'data-file-id="{original["id"]}"'.encode(), response.data)
        response = self.client.get(f"/editor/{original['id']}/2")
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/C-128-96/2")

        (self.archive / "other").mkdir()
        second = self.archive / "other" / "C-128_96.pdf"
        second.write_bytes(first.read_bytes())
        self.scan()
        records = {record["path"]: record for record in self.records()}
        duplicate = records["other/C-128_96.pdf"]
        self.assertEqual(records[first.name]["editor_slug"], "C-128-96")
        self.assertEqual(duplicate["editor_slug"], f"C-128-96~{duplicate['id']}")
        response = self.client.get(f"/{duplicate['editor_slug']}/2")
        self.assertIn(f'data-file-id="{duplicate["id"]}"'.encode(), response.data)

        first.unlink()
        self.scan()
        self.assertEqual(self.client.get("/C-128-96/2").status_code, 404)
        self.assertEqual(self.records()[0]["editor_slug"], duplicate["editor_slug"])
        self.assertEqual(self.client.get("/not-a-source/2").status_code, 404)

    def test_prepare_and_save_masks_with_revision_and_provenance(self):
        source = self.archive / "scan.tif"
        Image.new("RGB", (530, 20), (20, 40, 60)).save(source)
        original = source.read_bytes()
        self.scan()
        record = self.records()[0]
        result = self.client.post("/api/annotations/prepare", json={"file_id": record["id"], "page": 1})
        self.assertEqual(result.status_code, 200)
        work = result.get_json()
        self.assertEqual((work["width"], work["height"]), (530, 20))
        self.assertEqual(self.client.post("/api/annotations/prepare", json={"file_id": record["id"], "page": 1}).get_json()["id"], work["id"])
        image = self.client.get(f"/api/annotations/{work['id']}/image/1/0")
        with Image.open(io.BytesIO(image.data)) as tile:
            self.assertEqual(tile.size, (18, 20))
            self.assertEqual(tile.getpixel((0, 0)), (20, 40, 60))
        image.close()
        mask = Image.new("RGBA", (512, 512), (0, 0, 0, 255))
        mask.putpixel((5, 5), (3, 0, 0, 255))
        output = io.BytesIO()
        mask.save(output, format="PNG")
        encoded = "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()
        payload = {"revision": 0, "tiles": [{"x": 1, "y": 0, "png": encoded}]}
        saved = self.client.put(f"/api/annotations/{work['id']}/mask", json=payload)
        self.assertEqual(saved.get_json()["revision"], 1)
        self.assertEqual(self.client.put(f"/api/annotations/{work['id']}/mask", json=payload).status_code, 409)
        info = self.client.get(f"/api/annotations/{work['id']}").get_json()
        self.assertEqual(info["tiles"], [[1, 0]])
        self.assertEqual(info["work"]["revision"], 1)
        self.assertEqual(self.client.get("/api/catalog").get_json()["files"][0]["annotated_pages"], 1)
        response = self.client.get(f"/api/annotations/{work['id']}/mask/1/0")
        with Image.open(io.BytesIO(response.data)) as restored:
            self.assertEqual(restored.getpixel((5, 5)), (3, 0, 0, 255))
        response.close()
        area = {"id": "00000000-0000-4000-8000-000000000001", "class_id": 2,
                "points": [[1, 1], [10, 1], [10, 10], [1, 10]]}
        shape_url = f"/api/annotations/{work['id']}/shapes"
        self.assertEqual(self.client.put(shape_url, json={"revision": 1, "shapes": [area]}).status_code, 200)
        self.assertEqual(self.client.put(shape_url, json={"revision": 2, "shapes": []}).status_code, 200)
        response = self.client.get(f"/api/annotations/{work['id']}/mask/1/0")
        with Image.open(io.BytesIO(response.data)) as restored:
            self.assertEqual(restored.getpixel((5, 5)), (3, 0, 0, 255))
        response.close()
        clear = {"revision": 2, "shapes": [], "clear_masks": True}
        self.assertEqual(self.client.put(shape_url, json=clear).status_code, 409)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").get_json()["tiles"], [[1, 0]])
        clear["revision"] = 3
        self.assertEqual(self.client.put(shape_url, json={**clear, "clear_masks": "yes"}).status_code, 400)
        self.assertEqual(self.client.put(shape_url, json=clear).get_json()["revision"], 4)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").get_json()["tiles"], [])
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}/mask/1/0").status_code, 404)
        self.assertEqual(self.client.get("/api/catalog").get_json()["files"][0]["annotated_pages"], 0)
        self.assertEqual(source.read_bytes(), original)
        Image.new("RGB", (531, 20)).save(source)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").status_code, 400)
        self.scan()
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").status_code, 409)

    def test_mask_validation_and_palette(self):
        Image.new("RGB", (10, 10)).save(self.archive / "scan.png")
        self.scan()
        work = self.client.post("/api/annotations/prepare", json={"file_id": self.records()[0]["id"], "page": 1}).get_json()
        def encoded(pixel, position):
            image = Image.new("RGBA", (512, 512), (0, 0, 0, 255))
            image.putpixel(position, pixel)
            output = io.BytesIO()
            image.save(output, format="PNG")
            return "data:image/png;base64," + base64.b64encode(output.getvalue()).decode()
        for pixel, position in [((6, 0, 0, 255), (1, 1)), ((1, 0, 0, 255), (20, 20))]:
            response = self.client.put(f"/api/annotations/{work['id']}/mask",
                                       json={"revision": 0, "tiles": [{"x": 0, "y": 0, "png": encoded(pixel, position)}]})
            self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").get_json()["work"]["revision"], 0)
        self.assertEqual(self.client.put("/api/annotations/palette", json={"1": "red"}).status_code, 400)
        colors = {str(i): "#123456" for i in range(1, 6)}
        self.assertEqual(self.client.put("/api/annotations/palette", json=colors).status_code, 200)
        self.assertTrue(all(c["color"] == "#123456" for c in self.client.get(f"/api/annotations/{work['id']}").get_json()["palette"]))

    def test_pdf_page_preparation_is_separate_and_full_resolution(self):
        writer = PdfWriter()
        writer.add_blank_page(width=72, height=36)
        writer.add_blank_page(width=144, height=72)
        source = self.archive / "report.pdf"
        with source.open("wb") as stream:
            writer.write(stream)
        original = source.read_bytes()
        self.scan()
        file_id = self.records()[0]["id"]
        response = self.client.post("/api/annotations/prepare", json={"file_id": file_id, "page": 2})
        self.assertEqual(response.status_code, 200)
        work = response.get_json()
        self.assertEqual((work["width"], work["height"], work["dpi"]), (400, 200, 200))
        self.assertEqual(self.client.post("/api/annotations/prepare", json={"file_id": file_id, "page": 3}).status_code, 400)
        self.assertEqual(source.read_bytes(), original)

    def test_quadrilateral_annotations_persist_and_reject_invalid_geometry(self):
        Image.new("RGB", (100, 100), "white").save(self.archive / "scan.png")
        self.scan()
        work = self.client.post("/api/annotations/prepare", json={"file_id": self.records()[0]["id"], "page": 1}).get_json()
        url = f"/api/annotations/{work['id']}/shapes"
        area = {"id": "00000000-0000-4000-8000-000000000001", "class_id": 3,
                "points": [[10, 10], [80, 20], [70, 90], [20, 80]]}
        response = self.client.put(url, json={"revision": 0, "shapes": [area]})
        self.assertEqual(response.get_json()["revision"], 1)
        info = self.client.get(f"/api/annotations/{work['id']}").get_json()
        self.assertEqual(info["shapes"], [area])
        self.assertEqual(self.client.get("/api/catalog").get_json()["files"][0]["annotated_pages"], 1)
        self.assertEqual(self.client.put(url, json={"revision": 0, "shapes": []}).status_code, 409)
        for points in ([[10, 10], [80, 80], [80, 10], [10, 80]],
                       [[10, 10], [1000, 20], [70, 90], [20, 80]],
                       [[10, 10], [10, 10], [10, 10], [10, 10]]):
            bad = {**area, "points": points}
            self.assertEqual(self.client.put(url, json={"revision": 1, "shapes": [bad]}).status_code, 400)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").get_json()["shapes"], [area])
        self.assertEqual(self.client.put(url, json={"revision": 1, "shapes": []}).get_json()["revision"], 2)
        self.assertEqual(self.client.get(f"/api/annotations/{work['id']}").get_json()["shapes"], [])


if __name__ == "__main__":
    unittest.main()
