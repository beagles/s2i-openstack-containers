# When the pre-built wheels are in the chroot (copied by
# extra-data.d/50-copy-wheels), configure pip to use them exclusively.
# This is sourced by dib-run-parts before install.d scripts run.
if [ -d /tmp/wheels ]; then
    export PIP_FIND_LINKS="/tmp/wheels/pkgs /tmp/wheels/deps"
    export PIP_NO_INDEX=1
fi
