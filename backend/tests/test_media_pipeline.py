"""Runs the media pipeline test (media_pipeline_impl.py) in its OWN Python process.
It needs its own folders and databases (a sandbox) that must be set before the app is first imported, and the other tests import the app earlier."""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


class MediaPipelineInCleanProcess(unittest.TestCase):
    def test_everything_from_upload_to_playing_a_section(self):
        r = subprocess.run([sys.executable, "-X", "utf8", "-W", "ignore", "-m", "unittest", "tests.media_pipeline_impl", "-v"], cwd=os.path.dirname(HERE),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out[-3000:])
        self.assertIn("OK", out)


if __name__ == "__main__":
    unittest.main()
