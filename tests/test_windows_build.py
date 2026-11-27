import io
import tempfile
import unittest
import urllib.request
import zipfile
from pathlib import Path

from build_windows_from_linux import SafeRedirectHandler, extract_executable, select_run


class WindowsBuildTests(unittest.TestCase):
    def test_selects_only_own_workflow_run(self):
        runs = [{"display_title": "Windows build unrelated", "id": 1},
                {"display_title": "Windows build requested", "id": 2}]
        self.assertEqual(select_run(runs, "requested")["id"], 2)
        self.assertIsNone(select_run(runs, "missing"))

    def test_extracts_executable_from_artifact(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("kaco-power-analyzer.exe", b"MZtest")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "dist" / "kaco-power-analyzer.exe"
            extract_executable(buffer.getvalue(), output)
            self.assertEqual(output.read_bytes(), b"MZtest")

    def test_rejects_non_executable_artifact(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("kaco-power-analyzer.exe", b"invalid")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "kaco-power-analyzer.exe"
            with self.assertRaises(ValueError):
                extract_executable(buffer.getvalue(), output)
            self.assertFalse(output.exists())

    def test_cross_host_redirect_drops_token(self):
        request = urllib.request.Request("https://api.github.com/artifact", headers={"Authorization": "Bearer secret"})
        redirected = SafeRedirectHandler().redirect_request(
            request, None, 302, "Found", {}, "https://storage.example.com/download")
        self.assertFalse(redirected.has_header("Authorization"))
