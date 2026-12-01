# -*- coding: utf-8 -*-
"""模型头像存储的单元测试。"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import models  # noqa: E402

PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
       "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class AvatarStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-avatar-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self.old_file = models.AVATARS_FILE
        self.old_parse = models.parse_conf
        models.AVATARS_FILE = self.dir / "model-avatars.json"
        models.parse_conf = lambda: {"model": {"model": "base.gguf"}}

    def tearDown(self):
        models.AVATARS_FILE = self.old_file
        models.parse_conf = self.old_parse

    def test_save_and_clear(self):
        data = models.save_avatar("base", PNG)
        self.assertEqual(data["base"], PNG)
        self.assertEqual(models.load_avatars()["base"], PNG)
        data = models.save_avatar("base", "")
        self.assertNotIn("base", data)

    def test_reject_bad_mime(self):
        with self.assertRaises(ValueError):
            models.save_avatar("base", "data:text/plain;base64,aaaa")

    def test_reject_too_large(self):
        big = "data:image/png;base64," + "A" * 600_001
        with self.assertRaises(ValueError):
            models.save_avatar("base", big)

    def test_unknown_role(self):
        with self.assertRaises(ValueError):
            models.save_avatar("nope", PNG)


if __name__ == "__main__":
    unittest.main()
