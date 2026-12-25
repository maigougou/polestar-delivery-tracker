"""Check files people download or copy from the public repository."""
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.build_checker import ROOT, standalone


class DistributionTests(unittest.TestCase):
    def test_published_checker_runs_alone(self):
        source = ROOT / "standalone" / "polestar-check.py"
        self.assertEqual(source.read_text(encoding="utf-8"), standalone())
        with tempfile.TemporaryDirectory() as folder:
            script = Path(folder) / source.name
            script.write_bytes(source.read_bytes())
            result = subprocess.run(
                [sys.executable, "-I", "-B", script.name, "--demo", "--json"],
                cwd=folder, check=True, capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.stderr, "")
            self.assertTrue(json.loads(result.stdout)["demo"])
            self.assertEqual(list(script.parent.iterdir()), [script])

    def test_blank_private_settings_and_local_defaults(self):
        def settings(name):
            return dict(line.split("=", 1) for line in (ROOT / name).read_text(encoding="utf-8").splitlines()
                        if line.strip() and not line.startswith("#"))

        self.assertEqual(settings(".env.example"), {"BIND_IP": "127.0.0.1", "HTTPS_PORT": "8789"})
        cfg = settings("config.env.example")
        for name in ("ORDER_ID", "ORDER_NUMBER", "WEB_PASSWORD", "POLESTAR_EMAIL", "POLESTAR_PASSWORD",
                     "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
            self.assertEqual(cfg[name], "", f"Do not ship a value for {name}")

    def test_local_documentation_links(self):
        for doc in [ROOT / "README.md", ROOT / "SECURITY.md", *(ROOT / "docs").glob("*.md")]:
            for target in re.findall(r"\]\(([^)]+)\)", doc.read_text(encoding="utf-8")):
                if target.startswith(("http://", "https://")):
                    continue
                path, _, anchor = target.partition("#")
                link = doc.parent / path if path else doc
                self.assertTrue(link.is_file(), f"Missing link from {doc.name} to {target}")
                if anchor:
                    headings = re.findall(r"^#+ (.+)$", link.read_text(encoding="utf-8"), re.M)
                    self.assertIn(anchor, [name.lower().replace(" ", "-") for name in headings])
