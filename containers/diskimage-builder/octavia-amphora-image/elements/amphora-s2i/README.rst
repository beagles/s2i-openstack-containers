===========
amphora-s2i
===========

Element for building the ``amphora-x64-haproxy`` qcow2 image inside the
s2i-openstack-containers build appliance.

It provides what the ``repo-setup`` style network access provides for an
upstream Octavia amphora build, without requiring that access:

* the RPM repository collected in the ``os_source`` build stage as the only
  repository visible inside the chroot, restored again in the cleanup phase
  so the image keeps its upstream repository configuration
* no general package updates, so the frozen package set is what the image
  is built from

The root filesystem itself comes from the source qcow2 assembled from the
``os_source`` stage, which DIB's ``centos`` element extracts through
``DIB_LOCAL_IMAGE`` (see the scoped ``centos-minimal`` adapter next to this
element).

The element also disables the standalone ``dhcpcd.service`` to match the
CentOS Stream default, without removing the DHCP client cloud-init needs.
The Octavia agent configures data interfaces in its own network namespace.

Environment Variables
---------------------

``DIB_AMPHORA_REPO_DIR``
    *Optional.* Location of the local RPM repository inside the chroot,
    defaults to ``/var/cache/amphora-repo``.
