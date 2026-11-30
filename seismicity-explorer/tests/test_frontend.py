import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend behavior tests")
class FrontendBehaviorTests(unittest.TestCase):
    def test_dashboard_selection(self):
        self.run_frontend_test("test_dashboard.js")

    def test_event_filters_and_csv(self):
        self.run_frontend_test("test_event_filters.js")

    def run_frontend_test(self, filename):
        subprocess.run(["node", str(Path(__file__).with_name(filename))], check=True)
