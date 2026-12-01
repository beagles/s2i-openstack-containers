"""Offline RPM repository inventory, isolation, and cleanup contracts."""

from collections import defaultdict
import configparser
import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
ELEMENT = ROOT / "elements/amphora-s2i"
# The Containerfile installs only the section above this marker and collects
# the whole inventory into the offline repository.
ELEMENT_MARKER = "# === Requested by elements"


def read_inventory(baseline_only=False):
    packages = set()
    for line in (ROOT / "bindeps.txt").read_text().splitlines():
        if baseline_only and line.startswith(ELEMENT_MARKER):
            break
        entry = line.split("#", 1)[0].strip()
        if entry:
            packages.add(entry)
    return packages


PACKAGES = read_inventory()
BASELINE = read_inventory(baseline_only=True)
# The upstream maps use legacy names provided by the EL10 packages declared
# in bindeps.txt. Keep the declarative comparison in terms of package names;
# OfflineRpmResolutionTest also verifies these aliases with the actual RPMs.
RPM_ALIASES = {
    "platform-python-devel": "python3-devel",
    "python312": "python3",
    "python3-PyYAML": "python3-pyyaml",
}


class RpmRepoTest(unittest.TestCase):
    """The element runs outside the chroot, with $TMP_MOUNT_PATH and sudo."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="amphora-rpm-test-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "chroot"
        self.repo = self.root / "var/cache/amphora-repo"
        (self.repo / "repodata").mkdir(parents=True)
        (self.repo / "repodata/repomd.xml").write_text("test metadata")
        self.repos_dir = self.root / "etc/yum.repos.d"
        self.repos_dir.mkdir(parents=True)
        self.remote = self.repos_dir / "remote.repo"
        self.remote.write_text("[remote]\nbaseurl=https://example.invalid\n")
        self.dnf = self.root / "etc/dnf/dnf.conf"
        self.dnf.parent.mkdir(parents=True)
        self.original = "[main]\ngpgcheck=1\nreposdir=/etc/yum.repos.d\n"
        self.dnf.write_text(self.original)
        # DIB provides sudo; the tests only need the command to run.
        binary = Path(self.tmp.name) / "bin"
        binary.mkdir()
        sudo = binary / "sudo"
        sudo.write_text('#!/bin/sh\nexec "$@"\n')
        sudo.chmod(0o755)
        self.env = dict(os.environ, PATH=f"{binary}:{os.environ['PATH']}",
                        TMP_MOUNT_PATH=str(self.root))

    def run_script(self, name):
        return subprocess.run(["bash", str(ELEMENT / name)], env=self.env,
                              capture_output=True, text=True)

    def configure(self):
        return self.run_script("extra-data.d/05-local-repo")

    def test_isolates_direct_dnf_calls_without_touching_original_repos(self):
        result = self.configure()
        self.assertEqual(result.returncode, 0, result.stderr)
        config = configparser.ConfigParser()
        config.read(self.dnf)
        self.assertEqual(config["main"]["reposdir"], "/etc/yum.repos.d")
        self.assertFalse(config["main"].getboolean("skip_if_unavailable"))
        self.assertTrue(config["main"].getboolean("strict"))
        self.assertEqual([path.name for path in self.repos_dir.iterdir()],
                         ["amphora-local.repo"])
        repo_config = configparser.ConfigParser()
        repo_config.read(self.repos_dir / "amphora-local.repo")
        self.assertEqual(repo_config.sections(), ["amphora-local"])
        self.assertEqual(repo_config["amphora-local"]["baseurl"],
                         "file:///var/cache/amphora-repo")
        self.assertFalse(repo_config["amphora-local"].getboolean("skip_if_unavailable"))
        # The distribution configuration is kept aside, not edited or lost.
        saved = self.root / "etc/yum.repos.d.amphora-s2i-orig/remote.repo"
        self.assertIn("https://example.invalid", saved.read_text())
        self.assertEqual((self.repo / "dnf.conf.original").read_text(), self.original)

    def test_missing_repository_fails_before_changing_configuration(self):
        (self.repo / "repodata/repomd.xml").unlink()
        self.assertNotEqual(self.configure().returncode, 0)
        self.assertEqual(self.dnf.read_text(), self.original)
        self.assertTrue(self.remote.is_file())
        self.assertFalse((self.repo / "dnf.conf.original").exists())

    def test_repeated_configuration_does_not_overwrite_backup(self):
        self.assertEqual(self.configure().returncode, 0)
        self.assertNotEqual(self.configure().returncode, 0)
        self.assertEqual((self.repo / "dnf.conf.original").read_text(), self.original)

    def test_cleanup_restores_configuration_and_removes_rpm_payloads(self):
        self.assertEqual(self.configure().returncode, 0)
        result = self.run_script("cleanup.d/05-restore-yum-repos")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.dnf.read_text(), self.original)
        self.assertFalse(self.repo.exists())
        self.assertFalse((self.root / "etc/yum.repos.d.amphora-s2i-orig").exists())
        self.assertIn("https://example.invalid", self.remote.read_text())
        self.assertFalse((self.repos_dir / "amphora-local.repo").exists())


class RpmInventoryTest(unittest.TestCase):
    def test_baseline_is_a_marked_section_of_the_single_inventory(self):
        # build.sh only feeds bindeps.txt and builddeps.txt into rpms.in.yaml,
        # so the element requests have to live in bindeps.txt to be pinned by
        # the RPM lockfile, and the marker is what keeps them uninstalled in
        # the source filesystem.
        self.assertIn(ELEMENT_MARKER, (ROOT / "bindeps.txt").read_text())
        self.assertTrue(BASELINE < PACKAGES)
        self.assertIn("haproxy", PACKAGES - BASELINE)
        self.assertIn("systemd", BASELINE)

    def test_inventory_is_covered_by_the_generated_rpm_lockfile_input(self):
        rpms_in = (ROOT.parent / "rpms.in.yaml").read_text().splitlines()
        declared = {line.split("- ", 1)[1].strip()
                    for line in rpms_in if line.strip().startswith("- ")}
        builddeps = {
            line.split("#", 1)[0].strip()
            for line in (ROOT / "builddeps.txt").read_text().splitlines()
            if line.split("#", 1)[0].strip()
        }
        missing = (PACKAGES | builddeps) - declared
        self.assertFalse(missing, f"Run build.sh update-lockfiles: {sorted(missing)}")

    def test_covers_scripted_requests(self):
        self.assertTrue({
            "dnf", "python3", "python3-pyyaml", "iscsi-initiator-utils",
            "grub2", "grub2-tools", "cryptsetup", "lvm2",
        } <= PACKAGES)

    def test_covers_prepared_upstream_declarative_requests(self):
        if importlib.util.find_spec("diskimage_builder") is None:
            self.skipTest("requires the prepared DIB tooling environment")
        import diskimage_builder
        from diskimage_builder.element_dependencies import get_elements
        import yaml

        octavia = ROOT / "src/octavia"
        if not octavia.is_dir():
            octavia = Path("/src/octavia")
        if not (octavia / "elements").is_dir():
            self.skipTest("requires the pinned Octavia checkout")
        dib = Path(diskimage_builder.__file__).parent / "elements"
        # Matches the wrapper selection checked by UpstreamWrapperTest,
        # including DIB's default x86_64 block-device expansion.
        elements = (
            "base vm centos-minimal haproxy-octavia rebind-sshd no-resolvconf "
            "amphora-agent octavia-lib sos cloud-init-datasources remove-default-ints "
            "selinux-permissive disable-makecache keepalived-octavia ipvsadmin "
            "pip-cache certs-ramfs block-device-mbr"
        ).split()
        paths = f"{octavia}/elements:{ROOT}/elements:{dib}"
        expanded = dict(get_elements(elements, paths))
        collect = runpy.run_path(
            str(dib / "package-installs/bin/package-installs-squash"))["collect_data"]
        settings = dict(
            ARCH="amd64", DISTRO_NAME="centos", DIB_RELEASE="10-stream",
            DIB_PYTHON_VERSION="3", DIB_DEFAULT_INSTALLTYPE="source",
            DIB_INSTALLTYPE_amphora_agent="source", DIB_INSTALLTYPE_octavia_lib="package",
            DIB_OCTAVIA_AMP_USE_NFTABLES="True", DIB_OCTAVIA_AMP_USE_SSH="True")
        with patch.dict(os.environ, settings):
            data = defaultdict(lambda: defaultdict(list))
            for element, directory in expanded.items():
                for extension in ("yaml", "json"):
                    manifest = Path(directory) / f"package-installs.{extension}"
                    if manifest.exists():
                        collect(data, yaml.safe_load(manifest.read_text()), element)
            requested = set()
            for phase in data.values():
                for package, element in phase["install"]:
                    mapping = Path(expanded[element]) / "pkg-map"
                    names = package
                    if mapping.exists():
                        names = subprocess.check_output([
                            "python3", str(dib / "pkg-map/bin/pkg-map"),
                            "--pkg-map", str(mapping), "--missing-ok", package,
                        ], text=True, stderr=subprocess.DEVNULL)
                    if names.split():
                        names = subprocess.check_output([
                            "python3", str(dib / "redhat-common/bin/map-packages"),
                            *names.split(),
                        ], text=True, stderr=subprocess.DEVNULL)
                        requested.update(RPM_ALIASES.get(name, name)
                                         for name in names.split())
            self.assertFalse(requested - PACKAGES,
                             f"Missing RPM requests: {sorted(requested - PACKAGES)}")


@unittest.skipUnless(Path("/var/cache/amphora-repo/repodata/repomd.xml").is_file()
                     and shutil.which("dnf") and os.geteuid() == 0,
                     "requires the collected RPM repository and container DNF")
class OfflineRpmResolutionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="amphora-rpm-resolve-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        repos = self.root / "repos"
        repos.mkdir()
        (repos / "local.repo").write_text(
            "[amphora-local]\nbaseurl=file:///var/cache/amphora-repo\n"
            "enabled=1\ngpgcheck=0\nskip_if_unavailable=0\n")
        config = self.root / "dnf.conf"
        config.write_text(
            f"[main]\nreposdir={repos}\ngpgcheck=0\nplugins=0\n"
            f"logdir={self.root}\ninstall_weak_deps=False\nstrict=True\n")
        self.command = [
            "dnf", f"--config={config}", "--releasever=10",
            f"--installroot={self.root}/installroot", "--downloadonly",
            f"--downloaddir={self.root}/downloads", "-y", "install",
        ]

    def test_full_request_set_resolves_without_an_installed_package_database(self):
        result = subprocess.run(self.command + sorted(PACKAGES),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(list((self.root / "downloads").glob("*.rpm")))

    def test_legacy_element_names_resolve_from_the_collected_rpms(self):
        self.assertTrue(set(RPM_ALIASES.values()) <= PACKAGES)
        result = subprocess.run(self.command + sorted(RPM_ALIASES),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(list((self.root / "downloads").glob("*.rpm")))

    def test_missing_request_fails_instead_of_being_skipped(self):
        missing = "amphora-intentionally-missing-package"
        result = subprocess.run(self.command + ["bash", missing],
                                capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn(missing, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
