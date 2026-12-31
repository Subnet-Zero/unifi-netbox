"""Exercise the actual distribution, including resources inside a zipapp."""

import io
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from tools import package


class Distribution(unittest.TestCase):
    def test_artifacts_exclude_user_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tree = Path(tmp).resolve()
            for name in package.FILES:
                target = tree / name
                target.parent.mkdir(exist_ok=True, parents=True)
                target.write_bytes((package.ROOT / name).read_bytes())
            for name in ("config.toml", "secrets/unifi", "unifi_netbox/extra.py", "tests/config.toml.bak"):
                file = tree / name
                file.parent.mkdir(exist_ok=True)
                file.write_bytes(b"synthetic-" + b"marker")
            with patch.object(package, "ROOT", tree):
                for app in (True, False):
                    with ZipFile(io.BytesIO(package.archive(app))) as bundle:
                        self.assertTrue(any(name.endswith("LICENSE") for name in bundle.namelist()))
                        for name in bundle.namelist():
                            self.assertNotIn(b"synthetic-" + b"marker", bundle.read(name))
                source = tree / "README.md"
                source.rename(tree / "original.md")
                source.symlink_to(tree / "config.toml")
                with self.assertRaises(ValueError):
                    package.archive()

    def test_portable_app_runs_outside_checkout(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "inventory.pyz"
            app.write_bytes(package.archive(app=True))
            for option in ("--demo", "--init"):
                result = subprocess.run(
                    [sys.executable, "-I", str(app), option],
                    check=False,
                    cwd=tmp,
                    capture_output=True,
                    text=True,
                    timeout=20,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                (Path(tmp) / "config.toml").read_bytes(),
                (package.ROOT / "unifi_netbox/config.example.toml").read_bytes(),
            )
