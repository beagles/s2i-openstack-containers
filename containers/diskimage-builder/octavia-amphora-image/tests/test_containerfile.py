"""Build graph and wheel-installation contracts for the default Containerfile."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
CONTAINERFILE = (ROOT / "Containerfile").read_text()
INSTRUCTIONS = [
    line.strip() for line in CONTAINERFILE.replace("\\\n", "").splitlines()
    if line.strip() and not line.lstrip().startswith("#")
]


class ContainerfileTest(unittest.TestCase):
    def test_os_content_uses_openstack_base(self):
        self.assertIn("FROM ${BASE_IMAGE} AS os_source", INSTRUCTIONS)
        self.assertFalse(any("CENTOS_SOURCE_IMAGE" in line for line in INSTRUCTIONS))
        self.assertIn("RUN microdnf -y install dnf && microdnf clean all", INSTRUCTIONS)
        self.assertIn("RUN date +%s%N > /tmp/os-source-id", INSTRUCTIONS)
        self.assertIn("COPY --from=os_source /tmp/os-source-id /tmp/os-source-id",
                      INSTRUCTIONS)

    def test_user_is_inherited(self):
        self.assertFalse(any(line.startswith("USER ") for line in INSTRUCTIONS))

    def test_collects_full_rpm_closure_and_requires_it_for_the_build(self):
        command = next(line for line in INSTRUCTIONS
                       if "--destdir=/var/cache/amphora-repo" in line)
        self.assertIn("--resolve --alldeps", command)
        self.assertIn("--installroot=/tmp/amphora-rpm-root", command)
        self.assertIn("--downloadonly --downloaddir=/var/cache/amphora-repo", command)
        self.assertIn("dnf -y --setopt=install_weak_deps=False --downloadonly", command)
        self.assertIn("/tmp/bindeps.txt", command)
        self.assertIn("createrepo_c --quiet /var/cache/amphora-repo", command)

    def test_build_runs_through_the_shared_runner(self):
        self.assertIn("COPY run-vm.sh /usr/local/bin/run-vm.sh", INSTRUCTIONS)
        self.assertIn("RUN /usr/local/bin/run-vm.sh", INSTRUCTIONS)
        # The appliance root is a disk, not an initramfs, and everything the
        # guest may consume is on the one input directory run-vm.sh turns
        # into the read-only data disk.
        settings = next(line for line in INSTRUCTIONS
                        if line.startswith("ENV VM_KERNEL="))
        self.assertIn("VM_ROOT_IMG=/appliance/root.ext4", settings)
        for line in INSTRUCTIONS:
            if line.startswith("COPY") or line.startswith("RUN mkdir -p /vmdata"):
                continue
        self.assertIn("COPY octavia-amphora-image/elements/ /vmdata/elements/",
                      INSTRUCTIONS)
        self.assertIn("COPY --from=target_wheels /target-wheels/ /vmdata/wheels/",
                      INSTRUCTIONS)

    def test_appliance_is_built_in_the_same_file(self):
        stages = {"BASE_IMAGE"}
        for line in INSTRUCTIONS:
            if not line.startswith("FROM "):
                continue
            parts = line.split()
            self.assertIn(parts[1].strip("${}"), stages)
            if len(parts) == 4:
                stages.add(parts[3])
        # The reference images name their stages os_source, build, guest,
        # runner and packaging; the extra stages are amphora-specific.
        for name in ("os_source", "build", "guest", "runner", "appliance",
                     "target_wheels", "smoke", "source-image"):
            self.assertIn(name, stages)

    def test_dependency_wheels_resolve_the_source_wheel_closure(self):
        command = next(line for line in INSTRUCTIONS
                       if line.startswith("RUN pip3 wheel "))
        self.assertIn("-c /tmp/build-constraints.txt", command)
        self.assertIn("--wheel-dir=/wheels/deps", command)
        self.assertIn("/wheels/pkgs/*.whl", command)
        self.assertNotIn("--no-deps", command)
        self.assertNotIn("-r /deps-upper-constraints.txt", command)

    def test_tooling_install_is_offline_and_separate_from_guest_constraints(self):
        command = next(line for line in INSTRUCTIONS
                       if line.startswith("RUN pip3 install "))
        self.assertIn("--no-index", command)
        self.assertIn("-c /tmp/build-constraints.txt", command)
        for directory in ("pkgs", "deps"):
            self.assertIn(f"--find-links=/wheels/{directory}", command)
        self.assertIn("COPY ${AMPHORA_CONSTRAINTS_FILE} /amphora-upper-constraints.txt",
                      INSTRUCTIONS)
        build_stage = re.search(r"FROM [^\n]+ AS build\n(.*?)\nFROM [^\n]+ AS ",
                                CONTAINERFILE, re.DOTALL).group(1)
        self.assertIn("COPY src/ /src/", build_stage)
        self.assertNotIn("COPY octavia-amphora-image/src/octavia/", build_stage)


class SourceWheelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="amphora-wheels-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in ("diskimage-builder", "zzz-helper"):
            source = self.root / "src" / name
            source.mkdir(parents=True)
            (source / "setup.cfg").write_text(f"[metadata]\nname = {name}\n")
        versions = self.root / "source-versions"
        versions.mkdir()
        (versions / "project.txt").write_text(
            "master diskimage-builder https://example.invalid/dib master commit 3.43.1.dev12\n")
        self.calls = self.root / "calls.jsonl"
        binary = self.root / "pip3"
        binary.write_text(r'''#!/usr/bin/env python3
import json
import os
from pathlib import Path
import sys

with open(os.environ["MOCK_CALLS"], "a") as stream:
    stream.write(json.dumps({
        "args": sys.argv[1:], "version": os.environ.get("PBR_VERSION"),
    }) + "\n")
if Path(sys.argv[-1]).name == os.environ.get("MOCK_FAIL_PACKAGE"):
    sys.exit(7)
''')
        binary.chmod(0o755)

    def build_wheels(self, **settings):
        command = next(line[4:] for line in INSTRUCTIONS
                       if line.startswith("RUN for pkg "))
        for directory in ("src", "source-versions"):
            command = command.replace(f"/{directory}/", f"{self.root}/{directory}/")
        env = dict(os.environ, PATH=f"{self.root}:{os.environ['PATH']}",
                   SOURCE_VERSION_STREAM="master", MOCK_CALLS=str(self.calls))
        env.update(settings)
        return subprocess.run(["bash", "-o", "pipefail", "-c", command],
                              env=env, capture_output=True, text=True)

    def test_uses_recorded_source_version_without_resolving_dependencies(self):
        result = self.build_wheels()
        self.assertEqual(result.returncode, 0, result.stderr)
        call = json.loads(self.calls.read_text().splitlines()[0])
        self.assertEqual(call["version"], "3.43.1.dev12")
        self.assertIn("--no-deps", call["args"])
        self.assertIn("--no-build-isolation", call["args"])
        self.assertIn("--wheel-dir=/wheels/pkgs", call["args"])

    def test_source_build_failure_cannot_be_hidden_by_a_later_package(self):
        result = self.build_wheels(MOCK_FAIL_PACKAGE="diskimage-builder")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.calls.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
