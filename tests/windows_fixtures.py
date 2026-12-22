"""Real Windows directories, junctions and DOS aliases for native consumer tests."""

import ctypes
from pathlib import Path
import tempfile
import unittest


class WindowsTestCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="longtask-native-")))
        self.root = self.base / "workspace"
        self.root.mkdir()

    def junction(self, path: Path, target: Path):
        import _winapi

        _winapi.CreateJunction(str(target), str(path))
        self.addCleanup(lambda: path.rmdir() if path.is_junction() else None)
        self.assertTrue(path.is_junction(), path)

    def short_path(self, directory: Path) -> Path:
        buffer = ctypes.create_unicode_buffer(32768)
        length = ctypes.windll.kernel32.GetShortPathNameW(str(directory), buffer, len(buffer))
        self.assertTrue(0 < length < len(buffer))
        short = Path(buffer.value)
        self.assertNotEqual(short.name.casefold(), directory.name.casefold(),
                            "native alias fixture requires DOS 8.3 creation on TEMP volume")
        return short
