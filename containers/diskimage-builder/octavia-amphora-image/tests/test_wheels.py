"""Offline wheel handover and DIB hook execution contracts."""

import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
ELEMENT = ROOT / "elements/amphora-s2i"
COPY_HOOK = ELEMENT / "extra-data.d/50-copy-wheels"
CLEANUP_HOOK = ELEMENT / "cleanup.d/50-remove-wheels"


class WheelHookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="amphora-wheel-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.chroot = self.root / "chroot"
        self.chroot.mkdir()
        self.wheels = self.root / "wheels"
        for directory in ("pkgs", "deps"):
            (self.wheels / directory).mkdir(parents=True)
        (self.wheels / "deps/pbr.whl").write_text("test wheel")
        self.constraints = self.root / "upper-constraints.txt"
        self.constraints.write_text("pbr===7.1.3\n")
        binary = self.root / "bin"
        binary.mkdir()
        sudo = binary / "sudo"
        sudo.write_text('#!/bin/sh\nexec "$@"\n')
        sudo.chmod(0o755)
        self.env = dict(
            os.environ, PATH=f"{binary}:{os.environ['PATH']}",
            TMP_MOUNT_PATH=str(self.chroot),
            DIB_AMPHORA_WHEELS_DIR=str(self.wheels),
            DIB_AMPHORA_CONSTRAINTS_FILE=str(self.constraints))

    def run_hook(self, hook):
        # Execute as DIB does, not through bash, so missing execute permission
        # cannot be hidden by tests that still exercise the script's contents.
        return subprocess.run([str(hook)], env=self.env,
                              capture_output=True, text=True)

    def test_phase_hooks_are_executable(self):
        for phase in ("extra-data.d", "cleanup.d"):
            for hook in (ELEMENT / phase).iterdir():
                with self.subTest(hook=str(hook.relative_to(ROOT))):
                    self.assertTrue(os.access(hook, os.X_OK))

    def test_copies_wheels_and_constraints_then_removes_build_inputs(self):
        result = self.run_hook(COPY_HOOK)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            (self.chroot / "tmp/wheels/deps/pbr.whl").read_text(), "test wheel")
        self.assertTrue((self.chroot / "tmp/wheels/pkgs").is_dir())
        self.assertEqual(
            (self.chroot / "tmp/requirements/upper-constraints.txt").read_text(),
            self.constraints.read_text())
        (self.chroot / "tmp/unrelated").write_text("keep")
        result = self.run_hook(CLEANUP_HOOK)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((self.chroot / "tmp/wheels").exists())
        self.assertFalse((self.chroot / "tmp/requirements").exists())
        self.assertEqual((self.chroot / "tmp/unrelated").read_text(), "keep")

    def test_missing_wheels_fails_before_copying(self):
        (self.wheels / "deps/pbr.whl").unlink()
        (self.wheels / "deps").rmdir()
        result = self.run_hook(COPY_HOOK)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("no wheels found", result.stderr)
        self.assertFalse((self.chroot / "tmp").exists())

    def test_dib_selects_both_wheel_hooks(self):
        if importlib.util.find_spec("diskimage_builder") is None:
            self.skipTest("requires the prepared DIB tooling environment")
        import diskimage_builder

        runner = Path(diskimage_builder.__file__).parent / "lib/dib-run-parts"
        for hook in (COPY_HOOK, CLEANUP_HOOK):
            with self.subTest(hook=hook.name):
                result = subprocess.run(
                    ["bash", str(runner), "--list", str(hook.parent)],
                    capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(str(hook), result.stdout.splitlines())


if __name__ == "__main__":
    unittest.main()
