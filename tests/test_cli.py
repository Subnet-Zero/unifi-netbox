"""Configuration and offline entry points used by ZIP and wheel installations."""

import contextlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from unifi_netbox.__main__ import main
from unifi_netbox.config import load


class Onboarding(unittest.TestCase):
    def run_cli(self, *args):
        buf = io.StringIO()
        with contextlib.redirect_stderr(buf), contextlib.redirect_stdout(buf):
            try:
                code = main(list(args))
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()

    def test_init_creates_private_config_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "inventory.toml"
            status, text = self.run_cli("--config", str(target), "--init")
            self.assertEqual(status, 0, text)
            self.assertEqual(set(load(target)), {"netbox", "unifi"})
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
            self.assertFalse((target.parent / "secrets").exists())

    def test_init_refuses_to_replace_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.toml"
            target.write_text("unchanged")
            code, _ = self.run_cli("--init", "--config", str(target))
            self.assertEqual(code, 1)
            self.assertEqual(target.read_text(), "unchanged")

    def test_demo_requires_no_config_or_connection(self):
        with patch("socket.create_connection", side_effect=AssertionError("network access")):
            code, text = self.run_cli("--demo", "--config", "/does-not-exist/config.toml")
        self.assertEqual(code, 0, text)
        self.assertIn("Dry run", text)
        self.assertIn("dcim/devices", text)
        self.assertIn("192.0.2.", text)

    def test_demo_cannot_write(self):
        code, _ = self.run_cli("--demo", "--apply")
        self.assertEqual(code, 2)

    def test_bad_url_fails_before_password_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.toml"
            self.run_cli("--init", "--config", str(target))
            target.write_text(target.read_text().replace("https://", "http://"))
            with patch("getpass.getpass", side_effect=AssertionError("unexpected password prompt")):
                code, text = self.run_cli("--setup", "--config", str(target))
            self.assertEqual(code, 1)
            self.assertIn("HTTPS", text)

    def test_sample_urls_are_never_contacted(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "config.toml"
            self.run_cli("--init", "--config", str(target))
            with patch("getpass.getpass", side_effect=AssertionError("unexpected password prompt")):
                for mode in ("--setup", "--apply"):
                    status, message = self.run_cli("--config", str(target), mode)
                    self.assertEqual(status, 1)
                    self.assertIn("example URL", message)

    def test_preview_names_pending_references(self):
        code, text = self.run_cli("--demo")
        self.assertEqual(code, 0)
        self.assertNotRegex(text, r"(?:^|[ :\[])-\d+")
        self.assertIn("office-switch", text)

    def test_version_needs_no_config(self):
        self.assertEqual(self.run_cli("--version")[0], 0)
