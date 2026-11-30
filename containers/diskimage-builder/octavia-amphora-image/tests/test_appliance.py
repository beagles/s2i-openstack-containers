"""Offline runner contract tests: python3 -m unittest discover -s tests -v.

These exercise the shared containers/diskimage-builder/run-vm.sh as the
amphora appliance uses it: a persistent appliance root disk booted through
a throwaway overlay, a read-only input disk and a writable output disk.
"""

import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


RUNNER = Path(__file__).resolve().parents[2] / "run-vm.sh"
MOCK = r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

tool = Path(sys.argv[0]).name
args = sys.argv[1:]
with open(os.environ["MOCK_CALLS"], "a") as stream:
    stream.write(json.dumps([tool, args]) + "\n")
if tool in ("qemu-system-x86_64", "qemu-kvm"):
    sys.exit(int(os.environ.get("MOCK_QEMU_STATUS", "0")))
if tool == "debugfs":
    command = args[1].split()
    if command[0] == "cat" and command[1] == "/status":
        status = os.environ.get("MOCK_GUEST_STATUS", "0")
        if status != "missing":
            print(status)
    elif command[0] == "dump":
        if command[1] == "/status":
            status = os.environ.get("MOCK_GUEST_STATUS", "0")
            if status != "missing":
                Path(command[2]).write_text(status + "\n")
        elif not (command[1].endswith(".qcow2")
                  and os.environ.get("MOCK_MISSING_ARTIFACT")):
            Path(command[2]).write_text("mock data")
if tool == "qemu-img" and args[0] == "create":
    Path(args[-1]).write_text("mock overlay")
'''


class RunVmTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="amphora-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        mock = self.bin / "mock"
        mock.write_text(MOCK)
        mock.chmod(0o755)
        for name in ("qemu-system-x86_64", "qemu-img", "debugfs", "mke2fs",
                     "e2fsck"):
            (self.bin / name).symlink_to(mock)
        self.calls = self.root / "calls.jsonl"
        self.build = self.root / "build"
        self.build.mkdir()
        self.data = self.root / "vmdata"
        self.data.mkdir()
        (self.data / "centos-source.qcow2").write_text("mock source image")
        self.appliance = self.root / "root.ext4"
        self.appliance.write_text("mock appliance root")
        (self.root / "vmlinuz").write_text("mock kernel")
        (self.root / "initramfs.img").write_text("mock initramfs")

    def run_vm(self, **settings):
        env = dict(os.environ, PATH=f"{self.bin}:{os.environ['PATH']}",
                   MOCK_CALLS=str(self.calls),
                   BUILD_DIR=str(self.build), DATA_DIR=str(self.data),
                   VM_KERNEL=str(self.root / "vmlinuz"),
                   VM_INITRAMFS=str(self.root / "initramfs.img"),
                   VM_ROOT_IMG=str(self.appliance),
                   VM_ARTIFACTS="amphora-x64-haproxy.qcow2")
        env.update(settings)
        return subprocess.run(["bash", str(RUNNER)], env=env,
                              capture_output=True, text=True)

    def qemu_args(self):
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        return next(args for tool, args in calls if tool == "qemu-system-x86_64")

    def test_success_uses_tcg_and_no_host_devices(self):
        result = self.run_vm()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        args = self.qemu_args()
        # TCG unless the builder exposes /dev/kvm; neither needs privileges
        # beyond what an ordinary container build already has.
        self.assertIn(args[args.index("-accel") + 1], ("tcg,thread=multi", "kvm"))
        self.assertNotIn("-enable-kvm", args)
        self.assertNotIn("-fsdev", args)
        for arg in args:
            self.assertNotIn("file=/dev/", arg)
        self.assertTrue((self.build / "amphora-x64-haproxy.qcow2").is_file())
        # The disks are large and only needed while the build runs.
        self.assertFalse(list(self.build.glob("vm-*.img")))
        self.assertFalse(list(self.build.glob("vm-root-overlay.qcow2")))

    def test_guest_has_no_network_device(self):
        self.assertEqual(self.run_vm().returncode, 0)
        args = self.qemu_args()
        self.assertEqual(args[args.index("-nic") + 1], "none")
        self.assertIn("-nodefaults", args)
        self.assertFalse([arg for arg in args if "netdev" in arg])

    def test_appliance_root_is_booted_through_a_throwaway_overlay(self):
        self.assertEqual(self.run_vm().returncode, 0)
        args = self.qemu_args()
        drives = [args[i + 1] for i, arg in enumerate(args) if arg == "-drive"]
        self.assertEqual(len(drives), 3)
        self.assertIn("vm-root-overlay.qcow2", drives[0])
        self.assertIn("readonly=on", drives[1])
        self.assertNotIn("readonly=on", drives[2])
        append = args[args.index("-append") + 1]
        self.assertIn("root=LABEL=dib-root", append)
        self.assertIn("init=/init", append)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        create = next(a for tool, a in calls
                      if tool == "qemu-img" and a[0] == "create")
        self.assertIn(str(self.appliance), create)
        # The prepared appliance filesystem itself is never written to.
        self.assertEqual(self.appliance.read_text(), "mock appliance root")

    def test_input_disk_is_built_from_the_input_directory(self):
        self.assertEqual(self.run_vm().returncode, 0)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        mkfs = [args for tool, args in calls if tool == "mke2fs"]
        self.assertEqual(mkfs[0][mkfs[0].index("-d") + 1], str(self.data))
        self.assertEqual(mkfs[0][mkfs[0].index("-L") + 1], "dib-data")
        self.assertEqual(mkfs[1][mkfs[1].index("-L") + 1], "dib-out")

    def test_extra_kernel_arguments_select_the_smoke_build(self):
        self.assertEqual(self.run_vm(VM_CMDLINE_EXTRA="amphora.smoke").returncode, 0)
        self.assertIn("amphora.smoke", self.qemu_args()[
            self.qemu_args().index("-append") + 1])

    def test_qemu_failure_overrides_guest_success(self):
        self.assertNotEqual(self.run_vm(MOCK_QEMU_STATUS="1").returncode, 0)

    def test_guest_failure(self):
        self.assertNotEqual(self.run_vm(MOCK_GUEST_STATUS="7").returncode, 0)

    def test_missing_guest_status(self):
        self.assertNotEqual(self.run_vm(MOCK_GUEST_STATUS="missing").returncode, 0)

    def test_missing_artifact(self):
        self.assertNotEqual(self.run_vm(MOCK_MISSING_ARTIFACT="1").returncode, 0)

    def test_artifacts_must_be_declared(self):
        self.assertNotEqual(self.run_vm(VM_ARTIFACTS="").returncode, 0)

    def test_stale_artifact_cannot_mask_missing_output(self):
        (self.build / "amphora-x64-haproxy.qcow2").write_text("stale")
        self.assertNotEqual(self.run_vm(MOCK_MISSING_ARTIFACT="1").returncode, 0)


if __name__ == "__main__":
    unittest.main()
