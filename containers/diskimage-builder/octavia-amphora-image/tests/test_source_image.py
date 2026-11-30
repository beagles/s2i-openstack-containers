"""Source disk assembly and Octavia invocation contracts (no mounts required)."""

import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
INIT = (ROOT / "guest/init").read_text()
BUILDER_ENV = {
    line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
    for line in (ROOT / "guest/amphora-builder.env").read_text().splitlines()
    if line.strip() and not line.startswith("#") and "=" in line
}


class GuestBuildTest(unittest.TestCase):
    """The guest is PID 1 in an offline VM, so its contract is declarative."""

    def test_inputs_come_from_the_read_only_input_disk(self):
        self.assertEqual(BUILDER_ENV["DIB_LOCAL_IMAGE"],
                         "/data/centos-source.qcow2")
        self.assertEqual(BUILDER_ENV["DIB_LOCAL_ELEMENTS_PATH"], "/data/elements")
        self.assertEqual(BUILDER_ENV["DIB_LOCAL_ELEMENTS"], "amphora-s2i")
        self.assertEqual(BUILDER_ENV["DIB_AMPHORA_WHEELS_DIR"], "/data/wheels")
        self.assertEqual(BUILDER_ENV["DIB_AMPHORA_CONSTRAINTS_FILE"],
                         "/amphora-upper-constraints.txt")
        self.assertEqual(BUILDER_ENV["DIB_REPOLOCATION_upper_constraints"],
                         "file:///amphora-upper-constraints.txt")
        self.assertEqual(BUILDER_ENV["DIB_INSTALLTYPE_octavia_lib"], "package")

    def test_disks_are_mounted_by_label_as_run_vm_sh_creates_them(self):
        self.assertIn("mount -t ext4 LABEL=dib-out /work", INIT)
        self.assertIn("mount -t ext4 -o ro LABEL=dib-data /data", INIT)
        self.assertIn('echo "${status}" > /work/status', INIT)

    def test_guest_does_not_configure_networking(self):
        for pattern in ("ip addr", "ip route", "resolv.conf", "virtio_net",
                        "proxy"):
            self.assertNotIn(pattern, INIT.replace("haproxy", ""))

    def test_calls_upstream_wrapper_with_local_image(self):
        invocation = INIT[INIT.index("diskimage-create.sh"):]
        invocation = invocation[:invocation.index("status=$?")]
        for flag in ("-a amd64", "-i centos", "-d 10-stream",
                     '-s "${AMPHORA_IMAGE_SIZE}"', "-c /work/dib-cache",
                     "-w /work", '-o "/work/${IMAGE_NAME}.qcow2"', "-t qcow2"):
            self.assertIn(flag, invocation)
        self.assertIn('qemu-img check "/work/${IMAGE_NAME}.qcow2"', INIT)

    def test_agent_commit_comes_from_the_pinned_checkout(self):
        self.assertEqual(BUILDER_ENV["DIB_REPOLOCATION_amphora_agent"],
                         "/src/octavia")
        self.assertIn(
            'DIB_REPOREF_amphora_agent=$(git -C "${DIB_REPOLOCATION_amphora_agent}"'
            " rev-parse HEAD)", INIT)

    def test_missing_source_fails_before_octavia(self):
        self.assertLess(INIT.index('test -s "${DIB_LOCAL_IMAGE}"'),
                        INIT.index("diskimage-create.sh"))

    def test_scoped_element_delegates_to_image_based_centos(self):
        element = ROOT / "elements/centos-minimal"
        self.assertEqual((element / "element-deps").read_text().split(),
                         ["centos", "dracut-regenerate"])
        self.assertFalse((element / "element-provides").exists())


class UpstreamWrapperTest(unittest.TestCase):
    def test_pinned_wrapper_resolves_the_local_centos_root(self):
        if importlib.util.find_spec("diskimage_builder") is None:
            self.skipTest("requires the prepared DIB tooling environment")
        octavia = ROOT / "src/octavia"
        if not octavia.is_dir():
            octavia = Path("/src/octavia")
        wrapper = octavia / "diskimage-create/diskimage-create.sh"
        if not wrapper.is_file():
            self.skipTest("requires the pinned Octavia checkout")
        with tempfile.TemporaryDirectory(prefix="amphora-wrapper-test-") as tmp:
            root = Path(tmp)
            binary = root / "disk-image-create"
            binary.write_text(r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys
import diskimage_builder
from diskimage_builder.element_dependencies import get_elements

args = sys.argv[1:]
# The wrapper probes installed DIB when no source checkout is present.
if args == ["--version"]:
    print("disk-image-create test stub")
    sys.exit(0)
# Match DIB's vm/amd64 default-block-device expansion before resolution.
elements = args[-1].split() + ["block-device-mbr"]
paths = (os.environ["ELEMENTS_PATH"] + ":" +
         str(Path(diskimage_builder.__file__).parent / "elements"))
expanded = dict(get_elements(elements, paths))
Path(os.environ["TEST_RESULT"]).write_text(json.dumps(expanded))
Path(args[args.index("-o") + 1]).touch()
''')
            binary.chmod(0o755)
            result_path = root / "resolved.json"
            env = dict(os.environ, PATH=f"{root}:{os.environ['PATH']}",
                       OCTAVIA_REPO_PATH=str(octavia),
                       DIB_LOCAL_ELEMENTS_PATH=str(ROOT / "elements"),
                       DIB_LOCAL_IMAGE=str(root / "source.qcow2"),
                       DIB_LOCAL_ELEMENTS="amphora-s2i",
                       TEST_RESULT=str(result_path))
            env.pop("DIB_ELEMENTS", None)
            result = subprocess.run(
                ["bash", str(wrapper), "-a", "amd64", "-i", "centos",
                 "-d", "10-stream", "-f", "-s", "3", "-w", str(root),
                 "-c", str(root / "cache"), "-o", str(root / "amphora"),
                 "-t", "qcow2"], env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            expanded = json.loads(result_path.read_text())
            self.assertEqual(expanded["centos-minimal"],
                             str(ROOT / "elements/centos-minimal"))
            for element in ("centos", "dracut-regenerate", "amphora-s2i",
                            "selinux-permissive", "disable-makecache"):
                self.assertIn(element, expanded)
            self.assertNotIn("yum-minimal", expanded)


@unittest.skipUnless(all(shutil.which(tool) for tool in
                         ("qemu-img", "sfdisk", "mkfs.ext4", "debugfs")),
                     "requires qemu-img, util-linux and e2fsprogs")
class SourceDiskTest(unittest.TestCase):
    def test_partitioned_qcow2_and_sanitized_root(self):
        with tempfile.TemporaryDirectory(prefix="amphora-disk-test-") as tmp:
            root = Path(tmp)
            source = root / "os"
            for directory in ("etc/ssh", "etc/default", "var/lib/cloud",
                              "var/cache/amphora-repo/repodata", "var/cache/dnf",
                              "var/log", "usr/bin"):
                (source / directory).mkdir(parents=True)
            for name in (".dockerenv", "etc/machine-id", "etc/fstab",
                         "etc/hosts", "etc/ssh/ssh_host_rsa_key",
                         "var/lib/cloud/instance-id", "var/log/build.log"):
                (source / name).write_text("must not ship")
            (source / "etc/os-release").write_text("ID=centos\nVERSION_ID=10\n")
            (source / "etc/default/grub").write_text(
                "GRUB_ENABLE_BLSCFG=true\nGRUB_TIMEOUT=5\n")
            (source / "var/cache/amphora-repo/repodata/repomd.xml").write_text("local repo")
            (source / "var/cache/amphora-repo/package.rpm").write_text("RPM payload")
            (source / "var/cache/dnf/transient").write_text("must not ship")
            output = root / "source.qcow2"
            result = subprocess.run(
                ["bash", str(ROOT / "scripts/make-source-image"), str(source),
                 str(output)], capture_output=True, text=True,
                env=dict(os.environ, AMPHORA_SOURCE_SIZE="64M"))
            self.assertEqual(result.returncode, 0, result.stderr)
            info = json.loads(subprocess.check_output(
                ["qemu-img", "info", "--output=json", str(output)], text=True))
            self.assertEqual(info["format"], "qcow2")
            self.assertEqual(info["virtual-size"], 64 * 1024 * 1024)
            raw = root / "source.raw"
            subprocess.run(["qemu-img", "convert", "-f", "qcow2", "-O", "raw",
                            str(output), str(raw)], check=True)
            table = json.loads(subprocess.check_output(
                ["sfdisk", "--json", str(raw)], text=True))["partitiontable"]
            self.assertEqual(table["label"], "dos")
            self.assertEqual(len(table["partitions"]), 1)
            self.assertEqual(table["partitions"][0]["start"], 2048)
            filesystem = root / "root.ext4"
            with raw.open("rb") as stream, filesystem.open("wb") as target:
                stream.seek(1048576)
                shutil.copyfileobj(stream, target)

            def cat(path):
                return subprocess.run(["debugfs", "-R", f"cat {path}",
                                       str(filesystem)], capture_output=True,
                                      text=True)

            self.assertIn("ID=centos", cat("/etc/os-release").stdout)
            self.assertEqual(cat("/etc/machine-id").stdout, "")
            self.assertEqual(cat("/etc/default/grub").stdout,
                             "GRUB_TIMEOUT=5\nGRUB_ENABLE_BLSCFG=false\n")
            self.assertEqual(cat("/var/cache/amphora-repo/repodata/repomd.xml").stdout,
                             "local repo")
            self.assertEqual(cat("/var/cache/amphora-repo/package.rpm").stdout,
                             "RPM payload")
            for name in ("/.dockerenv", "/etc/fstab", "/etc/hosts",
                         "/etc/ssh/ssh_host_rsa_key", "/var/log/build.log",
                         "/var/lib/cloud/instance-id", "/var/cache/dnf/transient"):
                self.assertIn("File not found", cat(name).stderr, name)
            self.assertFalse(list(root.glob("source-image.*")))


if __name__ == "__main__":
    unittest.main()
