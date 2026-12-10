import shutil
import subprocess
import unittest
from pathlib import Path


@unittest.skipUnless(shutil.which("node"), "Node.js is required for frontend behavior tests")
class FrontendTests(unittest.TestCase):
    def test_area_editing(self):
        subprocess.run(["node", str(Path(__file__).with_name("test_editor_areas.js"))], check=True)

    def test_reset_page(self):
        subprocess.run(["node", str(Path(__file__).with_name("test_editor_reset.js"))], check=True)

    def test_prediction_images(self):
        subprocess.run(["node", str(Path(__file__).with_name("test_editor_prediction.js"))], check=True)
