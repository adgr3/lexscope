import importlib.util
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools import qwen


@unittest.skipUnless(importlib.util.find_spec("numpy"), "semantic extra")
class QwenTest(unittest.TestCase):
    def test_resume_and_model_binding(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            out = root / "index.sqlite"
            db = sqlite3.connect(root / "units.sqlite")
            db.execute("CREATE TABLE units(eli,label,body,flags)")
            db.execute("INSERT INTO units VALUES ('a','b',?,'[]')", ("x" * 1300,))
            db.commit()
            db.close()
            for model in qwen.MODELS:
                out = root / (model.split(":")[1] + ".sqlite")

                def fake(endpoint, payload=None, model=model):
                    if endpoint == "tags":
                        return {"models": [{"name": model, "digest": "test"}]}
                    self.assertEqual(payload["model"], model)
                    return {
                        "embeddings": [
                            [0, 1] if len(t) > 1000 else [1, 0]
                            for t in payload["input"]
                        ]
                    }

                with patch.object(qwen, "request", side_effect=fake):
                    real = qwen.embed
                    with (
                        patch.object(
                            qwen,
                            "embed",
                            side_effect=[real(model, ["x" * 1200]), OSError()],
                        ),
                        self.assertRaises(OSError),
                    ):
                        qwen.build(root, out, model, "a", 1)
                    with self.assertRaises(ValueError):
                        qwen.QwenIndex(root, out)
                    qwen.build(root, out, model, "a", 1)
                    index = qwen.QwenIndex(root, out)
                    self.assertEqual(index.search("test", 1), {1: (1.0, 1050)})
                    with self.assertRaises(ValueError):
                        qwen.build(root, out, model)
                    with (
                        patch.object(qwen, "digest", return_value="new"),
                        self.assertRaises(ValueError),
                    ):
                        index.search("test", 1)
