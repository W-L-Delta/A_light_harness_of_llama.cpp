# -*- coding: utf-8 -*-
"""模型头像/名字/提示词/视觉 sidecar 存储的单元测试（含并发行）。"""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "panel"))
import models  # noqa: E402
import modelsidecar  # noqa: E402

PNG = ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
       "AAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


class AvatarStoreTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-avatar-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        # 拆分后 sidecar 状态住在 modelsidecar，patch 目标要指过去
        self.old_file = modelsidecar.AVATARS_FILE
        self.old_parse = modelsidecar.parse_conf
        modelsidecar.AVATARS_FILE = self.dir / "model-avatars.json"
        modelsidecar.parse_conf = lambda: {"model": {"model": "base.gguf"}}

    def tearDown(self):
        modelsidecar.AVATARS_FILE = self.old_file
        modelsidecar.parse_conf = self.old_parse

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

    def test_concurrent_avatars_keep_all_roles(self):
        """8 并发写头像：固定 .tmp 文件名会互相覆盖/写坏 JSON，这里要求全保留。"""
        roles = [f"c{i}" for i in range(8)]
        modelsidecar.parse_conf = lambda: {"model": {"model": "base.gguf",
                                                    **{role: "m.gguf" for role in roles}}}
        errors = []

        def worker(role):
            try:
                models.save_avatar(role, PNG)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(role,)) for role in roles]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        data = models.load_avatars()
        for role in roles:
            self.assertEqual(data.get(role), PNG, role)
        # 不能留下任何 *.tmp（唯一临时名 + finally 清理）
        leftovers = [p.name for p in self.dir.iterdir() if "tmp" in p.name]
        self.assertEqual(leftovers, [])


class SidecarConcurrencyTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="panel-sidecar-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        self._saved = {name: getattr(modelsidecar, name) for name in
                       ("PROMPTS_FILE", "NAMES_FILE", "VISION_FILE", "AVATARS_FILE")}
        self._saved_parse = modelsidecar.parse_conf
        for name in self._saved:
            setattr(modelsidecar, name, self.dir / f"{name.lower()}.json")
        self.roles = [f"c{i}" for i in range(8)]
        modelsidecar.parse_conf = lambda: {"model": {"model": "base.gguf",
                                                    **{role: "m.gguf" for role in self.roles}}}
        self.addCleanup(self._restore)

    def _restore(self):
        for name, value in self._saved.items():
            setattr(modelsidecar, name, value)
        modelsidecar.parse_conf = self._saved_parse

    def test_mixed_sidecar_writes_are_atomic(self):
        models.save_avatar(self.roles[0], PNG)   # 先建出目录
        errors = []

        def worker(index):
            role = self.roles[index]
            try:
                if index % 4 == 0:
                    models.save_name(role, "N" + role)
                elif index % 4 == 1:
                    models.save_prompt(role, "P" + role)
                elif index % 4 == 2:
                    models.save_vision(role, True)
                else:
                    models.save_avatar(role, PNG)
            except Exception as exc:  # noqa: BLE001
                errors.append(repr(exc))

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(len(self.roles))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(errors, [])
        # 每个文件都必须是合法 JSON（并发写坏时这里会 ValueError）
        for name in self._saved:
            path = getattr(modelsidecar, name)
            data = json.loads(path.read_text(encoding="utf-8"))
            self.assertIsInstance(data, dict, name)
        self.assertTrue(models.load_prompts())
        self.assertTrue(models.load_names())
        self.assertTrue(models.load_vision())
        self.assertTrue(models.load_avatars())


if __name__ == "__main__":
    unittest.main()
