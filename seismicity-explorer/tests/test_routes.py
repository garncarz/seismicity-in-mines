import unittest
from datetime import datetime
from unittest.mock import Mock, patch

from app import create_app
from app.routes import _filters


PANEL = {
    "description": (
        "Porub 138 708\n"
        "1, -458381, -1103315\n"
        "2, -457807, -1103568\n"
        "3, -457826, -1103726\n"
        "Dobývání porubu od 1. 9. 1989 do 1. 12. 1990"
    )
}


class PanelRouteTests(unittest.TestCase):
    def setUp(self):
        self.client = create_app().test_client()

    def test_preview_returns_transformed_boundary_and_parsed_fields(self):
        response = self.client.post("/api/panels/preview", json=PANEL)
        self.assertEqual(response.status_code, 200)
        preview = response.get_json()
        self.assertEqual(preview["identifier"], "138 708")
        self.assertEqual(preview["mining_start"], "1989-09-01")
        self.assertEqual(preview["monitoring_geojson"]["type"], "Polygon")

    def test_preview_reports_invalid_polygon_input(self):
        response = self.client.post("/api/panels/preview", json={"description": "Porub 42"})
        self.assertEqual(response.status_code, 400)
        self.assertIn("vertices", response.get_json()["error"])

    def test_create_panel_does_not_require_a_preview_request(self):
        with patch("app.routes.connect") as connect:
            connection = connect.return_value.__enter__.return_value
            connection.execute.return_value.fetchone.return_value = (42,)
            response = self.client.post("/api/panels", json={**PANEL, "seam": "Sloj 38"})

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.get_json(), {"id": 42, "identifier": "138 708"})
        self.assertIn("INSERT INTO mining_panels", connection.execute.call_args.args[0])
        self.assertIs(connection.execute.call_args.args[1][7], False)

    def test_panel_exclusion_is_returned_and_persisted(self):
        with patch("app.routes.connect") as connect:
            connection = connect.return_value.__enter__.return_value
            connection.execute.return_value.fetchall.return_value = [
                (42, "138 708", None, None, None, 100, None, None, True)
            ]
            self.assertTrue(self.client.get("/api/panels").get_json()[0]["exclude_from_processing"])
            connection.execute.return_value.fetchone.return_value = (
                42, "138 708", None, None, None, 100, "original", [], True
            )
            self.assertTrue(self.client.get("/api/panels/42").get_json()["exclude_from_processing"])
            connection.execute.return_value.fetchone.return_value = (42,)
            response = self.client.put(
                "/api/panels/42", json={**PANEL, "exclude_from_processing": True}
            )
            self.assertEqual(response.status_code, 200)
            self.assertIs(connection.execute.call_args.args[1][7], True)
            response = self.client.put("/api/panels/42", json=PANEL)
            self.assertEqual(response.status_code, 200)
            self.assertIsNone(connection.execute.call_args.args[1][7])
            self.assertIn("COALESCE(%s, exclude_from_processing)", connection.execute.call_args.args[0])
            response = self.client.post(
                "/api/panels", json={**PANEL, "exclude_from_processing": True}
            )
            self.assertEqual(response.status_code, 201)
            self.assertIs(connection.execute.call_args.args[1][7], True)

    def test_panel_exclusion_rejects_non_boolean(self):
        with patch("app.routes.connect") as connect:
            for method, url in ((self.client.post, "/api/panels"), (self.client.put, "/api/panels/42")):
                for value in ("false", None, 1):
                    response = method(url, json={**PANEL, "exclude_from_processing": value})
                    self.assertEqual(response.status_code, 400)
            connect.assert_not_called()

    def test_event_api_includes_projected_xy_and_geographic_map_coordinates(self):
        with patch("app.routes.connect") as connect:
            connection = connect.return_value.__enter__.return_value
            connection.execute.side_effect = [
                Mock(fetchone=Mock(return_value=("1989-09-01", "1990-12-01"))),
                Mock(fetchall=Mock(return_value=[
                        (9, datetime(1990, 1, 1), 0.5, 1200, -300, -458000, -1103400,
                         {"source": "test"}, 18.45, 49.83)
                    ])),
            ]

            response = self.client.get("/api/events?panel_id=1&period=all")

        self.assertEqual(response.status_code, 200)
        event = response.get_json()["events"][0]
        self.assertEqual((event["x_m"], event["y_m"]), (-458000, -1103400))
        self.assertEqual((event["longitude"], event["latitude"]), (18.45, 49.83))
        self.assertIn("e.x_m, e.y_m", connection.execute.call_args.args[0])

    def test_homepage_serves_the_application_shell(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"Seismicity Explorer", response.data)
        self.assertIn(b'href="/static/favicon-64.png"', response.data)
        self.assertIn(b'<option value="mining" selected>', response.data)
        self.assertIn(b'id="save-panel" class="button primary" type="button">Save panel', response.data)
        self.assertIn(b'id="show-panel-outlines" type="checkbox" checked', response.data)
        self.assertNotIn(b'id="outline-mode"', response.data)
        self.assertIn(b'id="clear-panel-selection"', response.data)
        self.assertIn("🔄".encode(), response.data)
        self.assertIn(b'id="start-date" type="text"', response.data)
        self.assertIn(b'id="end-date" type="text"', response.data)
        self.assertIn(b'placeholder="YYYY-MM-DD"', response.data)
        self.assertNotIn(b'id="show-boreholes"', response.data)
        self.assertNotIn(b'id="show-grid"', response.data)

    def test_favicon_is_served_as_png(self):
        response = self.client.get("/static/favicon-64.png")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "image/png")
        self.assertTrue(response.data.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_api_filter_defaults_to_the_panel_mining_period(self):
        with self.client.application.test_request_context("/api/events?panel_id=1"):
            filters = _filters()
        self.assertEqual(filters[1], "mining")

    def test_coordinate_grid_returns_projected_x_and_y_lines(self):
        response = self.client.get(
            "/api/coordinate-grid"
            "?west=18.45&south=49.82&east=18.47&north=49.84&spacing=500"
        )
        self.assertEqual(response.status_code, 200)
        grid = response.get_json()
        self.assertEqual(grid["type"], "FeatureCollection")
        self.assertEqual(grid["spacing_m"], 500)
        features = grid["features"]
        self.assertTrue(any(feature["properties"]["axis"] == "X" for feature in features))
        self.assertTrue(any(feature["properties"]["axis"] == "Y" for feature in features))
        self.assertTrue(all(
            feature["geometry"]["type"] == "LineString"
            and len(feature["geometry"]["coordinates"]) > 2
            for feature in features
        ))

    def test_coordinate_grid_rejects_unsupported_spacing(self):
        response = self.client.get(
            "/api/coordinate-grid"
            "?west=18.45&south=49.82&east=18.47&north=49.84&spacing=1"
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("spacing", response.get_json()["error"])


if __name__ == "__main__":
    unittest.main()
