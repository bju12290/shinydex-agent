from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

import httpx

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from shinydex_agent.emulator.errors import EmulatorCommandError
from shinydex_agent.emulator.mgba_http import MgbaHttpAdapter


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []

    def request(self, method: str, path: str, **kwargs):
        self.calls.append((method, path, kwargs))
        request = httpx.Request(method, f"http://127.0.0.1:5000{path}")
        return httpx.Response(200, request=request, text="")


class MgbaHttpAdapterTests(unittest.TestCase):
    def test_capture_screenshot_uses_absolute_path(self) -> None:
        client = _FakeClient()
        adapter = MgbaHttpAdapter(base_url="http://127.0.0.1:5000", client=client)

        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "frames" / "probe.png"

            def fake_exists(self: Path) -> bool:
                return self == target.resolve()

            with patch.object(Path, "exists", fake_exists):
                adapter.capture_screenshot(target)

        self.assertEqual(len(client.calls), 1)
        _, path, kwargs = client.calls[0]
        self.assertEqual(path, "/core/screenshot")
        self.assertEqual(kwargs["params"]["path"], str(target.resolve()))

    def test_capture_screenshot_raises_if_file_missing(self) -> None:
        client = _FakeClient()
        adapter = MgbaHttpAdapter(base_url="http://127.0.0.1:5000", client=client)

        with TemporaryDirectory() as temp_dir:
            target = Path(temp_dir) / "frames" / "probe.png"
            with self.assertRaisesRegex(EmulatorCommandError, "Screenshot was not written"):
                adapter.capture_screenshot(target)


if __name__ == "__main__":
    unittest.main()
