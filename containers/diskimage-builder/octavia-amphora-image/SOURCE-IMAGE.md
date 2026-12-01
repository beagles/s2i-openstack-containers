# Amphora from a source image

The `Containerfile` uses `openstack-base` as `os_source` and builds the
appliance, the source disk and the final amphora in one build; follow
[README.md](README.md) for that workflow. This file explains the one place
where it departs from the EDPM reference: the OS content reaches DIB as a
partitioned qcow2 rather than as a filesystem tarball.

```text
os_source container + bindeps.txt baseline
    -> sanitized OS filesystem
    -> partitioned centos-source.qcow2 (no mounts)
    -> DIB_LOCAL_IMAGE + Octavia diskimage-create.sh inside the QEMU appliance
    -> amphora-x64-haproxy.qcow2
```

Source image extraction, loop devices, mounts, chroot and bootloader
installation all run **inside the VM**, not on the container host.

## Relationship to EDPM and the RHEL build

The [EDPM support on the `dib` branch][edpm] separates an `os_source` container
from its builder, installs a baseline package inventory, and passes that OS
content to DIB. These builds follow that separation but assemble a qcow2,
rather than passing EDPM's filesystem tarball directly to DIB. They deliberately
do not inherit the full EDPM compute-node package set or hardening/partition
layout.

The Containerfile also follows EDPM's local-RPM-repository approach: it
downloads the whole `bindeps.txt` inventory and its complete dependency
closure, generates metadata, and carries the repository in the source disk
under `/var/cache/amphora-repo`. The `amphora-s2i` element restricts target
DNF operations to that repository and removes it during cleanup after
finalise. See [README.md](README.md#local-rpm-repository).

The source disk is assembled from container OS content using regular-file operations:
`sfdisk`, `mkfs.ext4 -d` with a partition offset, and `qemu-img convert`.
Like the appliance filesystem, it needs no mount or loop device to create.
Unlike the appliance, it has a partition table because DIB's image extraction
expects partitions.

The intermediate has one ext4 root partition, a kernel and a real generic
initramfs. It is an **input filesystem image**, not an independently bootable
cloud image: DIB installs the final image's bootloader and partition layout.
The build tools and pinned Octavia checkout live only in the appliance.
Because a container filesystem has no BLS kernel entries, its GRUB defaults
explicitly disable BLS mode: DIB generates direct kernel/initramfs menu entries
instead of an empty BLS menu. `dracut-config-generic` keeps the regenerated
initramfs independent of the builder VM's hardware.

### Why the small CentOS element override?

[Octavia's script][octavia] rewrites `-i centos` to `centos-minimal`. That
element bootstraps from RPMs and does not honor `DIB_LOCAL_IMAGE`.

`guest/amphora-builder.env` sets `DIB_LOCAL_ELEMENTS_PATH` to the elements
carried on the input disk. The scoped `centos-minimal` adapter depends on the
upstream [`centos` element][centos], which extracts the supplied local qcow2,
plus `dracut-regenerate`. Octavia still chooses the standard amphora elements,
SELinux-permissive behavior, ConfigDrive datasource, networking, nftables
and SSH defaults. Neither Octavia nor DIB is patched for this selection.

This is architectural parity with the RHEL source-image workflow, not an
attempt to reproduce its package inventory: the agent still comes from the
pinned Octavia source, not downstream RPMs (`-p`), and SELinux remains
permissive rather than downstream's `-e` enforcement.

## Why a qcow2 and not a tarball

The downstream [RHEL `amphora.tdl`][rhel] converts the input disk to qcow2,
sets `DIB_LOCAL_IMAGE`, and invokes Octavia with `-i rhel`; Octavia's own
element sequence is written for that shape. EDPM instead hands DIB a
filesystem tarball through the `tarball` element. Both carry the same
content: the container filesystem, without the container.

The source stage applies EDPM's `coreutils-single`/`libcurl-minimal` swaps,
installs the baseline section of `bindeps.txt`, and omits machine identity,
SSH host keys, cloud-init state, container markers, caches, logs and
container-specific mount/network files from the disk. The local RPM
repository is appended back at `/var/cache/amphora-repo`, as it is in EDPM's
tarball.

## Validation

```sh
cd containers/diskimage-builder/octavia-amphora-image
python3 -m unittest discover -s tests -v
```

Tests cover the guest build contract, the shared runner's failure handling,
the offline RPM element, source partition construction and identity cleanup. The regular-file
disk test runs when `qemu-img`, `sfdisk`, `mkfs.ext4` and `debugfs` are available;
it needs no root privileges. The upstream-wrapper dependency-resolution test
also needs the prepared DIB/Octavia tooling. To run all tests in that environment
(from the same directory):

```sh
podman build --target guest -t localhost/openstack/amphora-guest:latest \
  -f containers/diskimage-builder/octavia-amphora-image/Containerfile \
  containers/diskimage-builder
podman run --rm --entrypoint python3 -v "$PWD:/tests:ro,Z" \
  localhost/openstack/amphora-guest:latest \
  -m unittest discover -s /tests/tests -v
```

These tests alone do not prove that the final amphora boots or works with an
Octavia controller.

Earlier validation of an independent CentOS-source variant, since removed,
passed the then-existing tests in the prepared tooling container,
rootless builds of the appliance and `source-image` targets, artifact copy-out,
SHA256 verification and `qemu-img check`. The source artifact was approximately
519 MiB with a 4 GiB virtual disk. The corrected full build produced an
approximately 498 MiB amphora with a 3 GiB virtual disk, passed artifact and
integrity checks, and booted through GRUB and the CentOS kernel to a serial login
prompt under QEMU/TCG with all outer-container capabilities dropped.

An initial boot test caught an empty BLS menu; the direct-entry GRUB setting
above fixes that container-to-VM conversion issue. The successful boot used a
temporary snapshot without an Octavia configuration drive and stopped at login.
It does not validate Octavia controller/agent integration.

[edpm]: https://github.com/steveb/s2i-openstack-containers/tree/dib/containers/diskimage-builder/edpm
[rhel]: https://pkgs.devel.redhat.com/cgit/rpms/rhosp-director-images/tree/amphora.tdl?h=rhos-18.0-rhel-9-trunk
[octavia]: https://opendev.org/openstack/octavia/src/branch/stable/2026.2/diskimage-create/diskimage-create.sh
[centos]: https://opendev.org/openstack/diskimage-builder/src/branch/master/diskimage_builder/elements/centos
