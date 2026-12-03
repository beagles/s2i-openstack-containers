"""Check networking service presets against an offline amphora root."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
HOOK = (ROOT / "elements/amphora-s2i/pre-finalise.d"
        / "50-disable-standalone-dhcpcd")


@unittest.skipUnless(shutil.which("systemctl"), "requires systemctl")
class NetworkingPresetTest(unittest.TestCase):
    def test_only_disables_standalone_dhcpcd_and_survives_presets(self):
        with tempfile.TemporaryDirectory(prefix="amphora-network-test-") as path:
            root = Path(path) / "root"
            bindir = Path(path) / "bin"
            bindir.mkdir()
            sudo = bindir / "sudo"
            sudo.write_text('#!/bin/sh\nexec "$@"\n')
            sudo.chmod(0o755)

            units = root / "usr/lib/systemd/system"
            units.mkdir(parents=True)
            services = ("dhcpcd.service", "NetworkManager.service",
                        "cloud-init-local.service")
            for service in services:
                (units / service).write_text("[Install]\nWantedBy=multi-user.target\n")

            def systemctl(*args, **kwargs):
                return subprocess.run(["systemctl", f"--root={root}", *args],
                                      capture_output=True, text=True, **kwargs)

            systemctl("enable", *services, check=True)
            result = subprocess.run(
                [str(HOOK)], capture_output=True, text=True,
                env=dict(os.environ, PATH=f"{bindir}:{os.environ['PATH']}",
                         TMP_MOUNT_PATH=str(root)))
            self.assertEqual(result.returncode, 0, result.stderr)

            def check_services():
                for service in services:
                    expected = "disabled" if service == "dhcpcd.service" else "enabled"
                    self.assertEqual(systemctl("is-enabled", service).stdout.strip(),
                                     expected, service)

            check_services()
            systemctl("preset", *services, check=True)
            check_services()
