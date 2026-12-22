"""Shared projects and CLI assertions for knowledge retrieval and diagnostics."""

import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/knowledge_context.py"
SPEC = importlib.util.spec_from_file_location("knowledge_context", SCRIPT)
kc = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(kc)


class KnowledgeTestCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="knowledge-context-")))
        self.write("docs/ARCHITECTURE.md", "# 项目\n\n项目用途。\n\n## 边界\n\n本地工具。\n")
        self.write("docs/modules/支付结算.md", "# 支付结算\n\n处理结算。\n\n## 接口\n\n中文金额。\n\n### 拒绝路径\n\n拒绝空金额。\n\n## 验收\n\n检查回溯。\n")

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def workspace(self):
        workspace = kc.Workspace(str(self.root))
        self.addCleanup(workspace.close)
        return workspace

    def cli(self, *args, okay=True):
        result = subprocess.run([sys.executable, str(SCRIPT), *args, "--root", str(self.root)],
                                text=True, capture_output=True)
        self.assertEqual(result.returncode, 0 if okay else 2, result.stderr + result.stdout)
        return json.loads(result.stdout)

    def assert_error(self, code, action):
        with self.assertRaises(kc.KnowledgeError) as raised:
            action()
        self.assertEqual(raised.exception.code, code)
