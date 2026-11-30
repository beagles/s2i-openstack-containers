# Octavia amphora image

This Containerfile runs diskimage-builder **during the container build** and
packages `amphora-x64-haproxy.qcow2` and `amphora-x64-haproxy.sha256`. Running
the resulting container copies these artifacts to `/target`, using the same
`copy_out.sh` as the IPA image. The default x86_64 guest inherits its OS content
and repositories from **`openstack-base`**, like EDPM's `os_source` stage.
A local source qcow2 is assembled from that filesystem and passed as
`DIB_LOCAL_IMAGE` to Octavia's `diskimage-create.sh` inside a QEMU appliance.
No GenericCloud qcow2 is downloaded. The appliance is built in the same
Containerfile; a separately published appliance image is not required.

See [SOURCE-IMAGE.md](SOURCE-IMAGE.md) for source-disk details and the older,
two-step [`Containerfile.source-image`](Containerfile.source-image) variant,
which uses an independent CentOS container as its OS source.

For the **native ublk comparison**, use [`Containerfile.ublk`](Containerfile.ublk)
and see [UBLK.md](UBLK.md). That experimental variant has different host/device
requirements; the capability-free validation below applies only to the QEMU path.
Its native smoke build passes. The original full build is blocked at guest
SELinux labeling on this host; the explicit `AMPHORA_SELINUX=disabled` build
argument now disables guest SELinux and skips offline relabeling. Full-image
build/boot validation of that option is pending; no native amphora qcow2 has
been produced.

## Sources and constraints

Use `containers/diskimage-builder` as the build context. The repository's
`build.sh` prepares the project and image-specific `src/` directories using
their respective `sources.txt` files. The project pin includes the container
support patches referenced by commit `cfcf54b554401309a2fe9a94a7b9ce0b19d5316a`;
do not replace it with an unpatched PyPI diskimage-builder package.

Octavia is pinned to the same stable/2026.2 commit as the service containers.
The element list follows Octavia's `diskimage-create.sh`, with a scoped
`centos-minimal` adapter selecting the local source image instead of RPM
bootstrap. The appliance invokes Octavia's wrapper. The amphora agent
comes from the pinned local Octavia checkout; octavia-lib is installed from
PyPI according to the full upstream constraints. `CONSTRAINTS_FILE` controls
the host-side DIB dependencies; `AMPHORA_CONSTRAINTS_FILE` independently selects
the full guest constraints (default `upper-constraints.txt.${SOURCE_VERSION_STREAM}`).
The reduced DIB lockfile is not a complete set of amphora constraints.

As in EDPM, local project wheels and dependency wheels are prepared separately
in `/wheels/pkgs` and `/wheels/deps`. Local project pins are filtered from the
tooling constraints so that a released PyPI DIB cannot replace the patched
checkout. Unlike EDPM's `--no-deps -r` lockfile pass, the dependency-wheel step
resolves the actual source-wheel dependency closure under those constraints.
This also captures requirements absent from the reduced lockfile. Tooling
installation uses `--no-index`, so missing wheels fail rather than silently
fetching packages. These wheels are for DIB itself. The amphora agent's own
dependencies are built separately in the `target_wheels` stage, under the
full guest constraints, and handed to the guest on the input disk; the
`amphora-s2i` element copies them into the chroot and sets `PIP_NO_INDEX`,
exactly as `ipa-s2i` does. The agent itself is installed by DIB from the
pinned Octavia checkout.

Only wheel preparation needs package repository access, and it happens in
the outer container build. The guest is booted with `-nic none`, so neither
RPM nor Python resolution inside it can reach a network.

No stage specifies `USER`: build and runtime users are inherited from the
base or supplied by the container platform. RPM installation still needs the
builder's normal image-build permissions. Root inside the emulated VM is
separate from outer-container privileges.

## Package inventory

As in EDPM, the image's RPMs are declared in `bindeps.txt` and the appliance's
build tooling in `builddeps.txt`. `build.sh` collects exactly those two file
names into `rpms.in.yaml`, so they are the only place a package can be
declared and still be pinned by the downstream RPM lockfile. The compilers
used for the wheels and for `sgdisk` are in the project-level
`containers/diskimage-builder/builddeps.txt` for the same reason.

`bindeps.txt` has two sections. The first is the source filesystem baseline
and is installed by `os_source`. The second, below the
`# === Requested by elements` marker, is what the Octavia and DIB elements
install inside the appliance: it is downloaded into the local repository but
not installed into the source filesystem, so the elements run as they do
upstream. The Containerfile parses that marker, and
`tests/test_rpm_repo.py` checks both the marker and that nothing in either
file is missing from `rpms.in.yaml`.

Legacy package names from the upstream package maps are recorded under their
EL10 equivalents (`python3-devel`, `python3`, `python3-pyyaml`): an
unresolvable name would break lockfile generation as well as the offline
repository.

## Local RPM repository

`os_source` downloads RPM payloads for the whole inventory with
`dnf download --resolve --alldeps`.
`--alldeps` includes dependencies already installed in the container.
Additional `--downloadonly` transactions against the existing source RPM database
and an empty installroot capture two cases that `dnf download` alone misses:
upgrades of inherited exact-version dependencies (such as `glibc-langpack-en`
and `python-unversioned-command`), and rich conditional dependencies (such as
RPM's SELinux plugin and dracut's TPM tools). None of these passes installs the
target packages.
`createrepo_c` generates metadata in `/var/cache/amphora-repo`, the same
place EDPM keeps it. As in EDPM's os_source tarball, source-disk assembly
excludes the rest of `/var/cache` and appends the repository back at its
normal path. `packages.txt` in that directory records the downloaded RPM
versions.
An explicit OS-stage cache token also invalidates source-qcow2 generation when
the mounted OS stage changes; it is excluded from the disk under `/tmp`.

The default build sets `AMPHORA_OFFLINE_RPMS=1`, selecting the `amphora-s2i`
element. Like `edpm-s2i` and `ipa-s2i`, its `extra-data.d/05-local-repo` moves
the distribution repository configuration aside and leaves only the
`file:///var/cache/amphora-repo` repository in `/etc/yum.repos.d`. It
additionally hardens the chroot's `dnf.conf` (`reposdir`,
`skip_if_unavailable`, `strict`), because Octavia's elements also call `dnf`
directly rather than through `install-packages`. Missing metadata or packages must fail the build;
external repositories are not a fallback. General package updates are skipped.
The local repo uses `gpgcheck=0`, matching the upstream base's `rpms.repo`
repositories; this does not add a downstream RPM signing policy.

Cleanup runs after finalise, so GRUB and dracut still have access to the RPMs.
It restores the original DNF configuration and removes the local repository
and its temporary configuration from the final amphora filesystem.

When updating the pinned sources, review `bindeps.txt`. The test
suite checks declarative requests using the prepared DIB/Octavia manifests,
architecture/install-type filters, and both package-mapping layers. Scripted
requests also need review; a missing request must not be hidden by network
fallback. The older independent source-image variant does not enable this
element and retains its online RPM behavior.

## Restricted build environment

The build runs DIB inside a **QEMU software-emulated Linux appliance**, still
during the Containerfile build. It requires no additional container capabilities,
`--privileged`, host device mounts, `/dev/fuse`, `/dev/kvm`, nested virtualization,
or relaxed seccomp/SELinux policy. The normal permissions needed to run your
container builder itself are separate; this does not make an otherwise unusable
Buildah/Podman setup work inside a sandbox.

The outer container needs x86_64 userspace, permission to execute QEMU and create
threads, outbound package/source access, at least 4 GiB **guest** RAM plus QEMU
and builder overhead, and substantial writable disk space. TCG is slower than
KVM; CPU/memory/time quotas can still prevent a build in a restricted CI job.

The stages follow the EDPM and IPA images, which name them `os_source`,
`build`, `guest`, `runner` and a packaging stage:

* `os_source`: extend `openstack-base` with the `bindeps.txt` baseline and a
  local RPM repository covering the whole inventory and its dependency
  closure.
* `build`: install the project build dependencies, compile `sgdisk` (not
  packaged for RHEL 10), build the patched DIB wheels and their constrained
  dependency closure, and assemble the sanitized, partitioned source qcow2
  from `os_source` with regular files only.
* `target_wheels`: build the amphora agent's own Python dependencies under
  the full amphora constraints, for the guest to install offline.
* `guest`: starting again from `os_source`, add the appliance build tools,
  DIB from the wheels, the pinned Octavia checkout, `/init` and its
  environment file, and generate the appliance kernel and initramfs.
* `appliance`: pack that filesystem into an ext4 image with `mkfs.ext4 -d`,
  **without mounting it**, and add `run-vm.sh`.
* `runner`: collect the source qcow2, the elements and the target wheels
  into one input directory and run the shared `run-vm.sh`, which turns it
  into a read-only `dib-data` disk, creates the writable `dib-out` disk,
  boots the appliance through a throwaway overlay with `-nodefaults -nic
  none`, and extracts the artifacts with `debugfs`. All loop, device-mapper,
  chroot and mount operations happen inside the VM.
* Final stage: package only the extracted amphora qcow2 and checksums.

The amphora image uses the shared `containers/diskimage-builder/run-vm.sh`
with one addition: `VM_ROOT_IMG` boots an appliance whose root filesystem is
too large to hold in guest RAM as an initramfs, and `VM_CMDLINE_EXTRA`
selects the smoke build. Both are generic and documented in that script.

No container filesystem is shared writable with the VM. After QEMU stops,
`debugfs` reads a guest-written `/status` and extracts the files named by
`VM_ARTIFACTS` without mounting the output disk. Missing status, guest
errors, QEMU failure, timeout or a missing artifact fail the build, and the
guest serial console is streamed into the build log and kept in
`/build/vm.console.log`.

With sources prepared by `build.sh`, build from the repository root:

```sh
podman build \
  --build-arg BASE_IMAGE=localhost/openstack/openstack-base:master-latest \
  --build-arg CONSTRAINTS_FILE=requirements.lock.master \
  -t localhost/openstack/openstack-octavia-amphora-image:master-latest \
  -f containers/diskimage-builder/octavia-amphora-image/Containerfile \
  containers/diskimage-builder
```

Use `--target guest` to check DIB installation, or `--target smoke` to boot
the appliance and test loop allocation, partitioning, device-mapper, formatting,
mounting, chroot, qcow2 conversion, and extraction without downloading guest
RPMs. **The smoke target is not an amphora image.** Full builds use the same
appliance but execute the Octavia element sequence.
`--target source-image` packages only the reusable input qcow2, not an amphora.

Offline runner/failure-handling tests can be run from this directory with
`python3 -m unittest discover -s tests -v`.

The `os_source`, `appliance`, and `source-image` targets pass rootless Podman
builds. All tests pass with the collected RPM repository mounted into the
prepared appliance, `--network none`, and `--cap-drop=all`. Package resolution
also passes against the actual source RPM database with networking disabled;
the integration tests cover an empty RPM database and missing-package rejection.
The source disk passes checksum/integrity checks and contains the exact collected
RPM manifest; artifact copy-out works with an explicitly selected non-root UID.
Complete amphora qcow2 build and boot validation of the offline-RPM path is pending.

The earlier CentOS-minimal and independent CentOS-source builds supplied the
following validation results; they are not full-build validation of the current
`openstack-base` source or revised wheel stages.

The appliance smoke target has passed under rootless Podman with SELinux and the default seccomp policy enabled,
including a repeat run using `podman run --cap-drop=all` with no device mounts.
A full amphora build has completed under rootless Podman, producing a
roughly 517 MiB qcow2 (about 1.9 GiB virtual disk); extraction, both SHA256 files,
and `qemu-img check` passed. A local TCG build took approximately 26 minutes;
timings and artifact sizes depend on packages and builder resources. These
checks alone do not validate amphora service health against an Octavia controller.

**That build predates the removal of the guest network device.** It ran with
QEMU user networking available as a fallback for the target's Python
installs. A full build of the offline configuration described above has not
completed yet; any asset the elements expect but the input disk does not
carry now fails the build instead of being downloaded.
The resulting disk has also booted through GRUB and the CentOS kernel to a
serial login prompt and completed cloud-init under QEMU/TCG with
all outer-container capabilities dropped. That boot test used a temporary
snapshot and no Octavia configuration drive, then deliberately stopped the VM;
it is not an Octavia controller/agent integration test.

Build arguments for full builds:

| Argument | Default | Meaning |
| --- | --- | --- |
| `VM_MEMORY` | `4096` | Guest memory in MiB, excluding host/QEMU overhead |
| `VM_CPUS` | `2` | Emulated vCPUs |
| `VM_OUT_KB` | `33554432` | Sparse output disk capacity, not amphora disk size |
| `VM_TIMEOUT` | `21600` | QEMU time limit in seconds |
| `IMAGE_NAME` | `amphora-x64-haproxy` | Artifact basename |
| `AMPHORA_SOURCE_SIZE` | `4G` | Input source disk's virtual capacity |

The guest's own settings (the image name and `AMPHORA_IMAGE_SIZE`, the final
amphora disk size in GiB) live in `guest/amphora-builder.env`, as the EDPM
and IPA images keep theirs in `guest/*-builder.env`.

RPMs are collected from the repositories inherited from `openstack-base`
during `os_source`; DIB later resolves them from the frozen local repository.
The wrapper uses DIB's CentOS 10 element family, matching the current base's
EL10 package repositories. OS identity files are inherited, not rewritten:
the UBI-based `openstack-base` reports RHEL, not CentOS.
Use `--no-cache` to rebuild against current repositories. Proxy variables are
not passed into the appliance, and nothing else from the container
environment is inherited either: only the explicitly selected build settings
are written to the configuration disk. The guest has no network device, so a
proxy would have nothing to reach. The source checkouts and constraints are
copied into the appliance; transient builder secret/config mounts are not
forwarded. No SSH server or inbound forwarded port is used.

## Extract

```sh
mkdir -p output
podman run --rm -v "$PWD/output:/target:Z" \
  localhost/openstack/openstack-octavia-amphora-image:master-latest
```

Extraction needs no additional capabilities. The copy-out script also creates
the per-image `amphora-x64-haproxy.qcow2.sha256` checksum.
