import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from policy import private_directory, verification_url


class ConnectionPolicyTest(unittest.TestCase):
    def test_official_verification_link(self):
        for host in ("auth.kimi.com", "www.kimi.com", "kimi.com"):
            address = f"https://{host}/device?code=DEMO"
            self.assertEqual(verification_url(address), address)

    def test_reject_confusing_or_sensitive_entry(self):
        for address in (
            "http://www.kimi.com/device",
            "https://www.kimi.com.evil.invalid/device",
            "https://www.kimi.com@evil.invalid/device",
            "https://user@www.kimi.com/device",
            "https://www.kimi.com:8443/device",
            "https://code-rc.kimi.ai/device",
            "file:///tmp/index.html",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                verification_url(address)

    def test_private_paths_and_no_missing_home_fallback(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {}, clear=True):
            os.environ["HOME"] = str(Path(temp).resolve())
            directory = private_directory("data")
            self.assertEqual(directory, Path(temp).resolve() / ".local/share/kimi-remote")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
            os.environ["XDG_DATA_HOME"] = "relative-path"
            self.assertEqual(private_directory("data"), directory)
            del os.environ["HOME"]
            with self.assertRaises(RuntimeError):
                private_directory("data")


if __name__ == "__main__":
    unittest.main()
