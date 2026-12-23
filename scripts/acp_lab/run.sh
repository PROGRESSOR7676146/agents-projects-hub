#!/bin/bash
# Each scenario gets a disposable filesystem, process tree and loopback network.
set -eu
cd "$(dirname "$0")"
binary=$(realpath -e -- "${1:?supply the path to the agy executable}")
shift
if [ "$#" -eq 0 ]; then
    set -- double edit draft choice free cancel stop disconnect
fi
for scenario in "$@"; do
    timeout -k 3 45 /usr/bin/bwrap --die-with-parent --unshare-all --new-session --clearenv \
        --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --proc /proc --dev /dev --tmpfs /tmp --dir /etc --ro-bind /etc/ld.so.cache /etc/ld.so.cache \
        --ro-bind "$binary" /opt/agy --ro-bind "$PWD/dialogue.py" /lab/dialogue.py \
        --ro-bind "$PWD/fixture.py" /lab/fixture.py --dir /tmp/home --dir /tmp/work \
        --setenv PATH /usr/bin:/bin --setenv HOME /tmp/home --setenv USER example \
        --setenv LANG C.UTF-8 --setenv AGY_CLI_DISABLE_AUTO_UPDATE 1 --chdir /tmp/work \
        /usr/bin/python3 -EsB /lab/fixture.py "$scenario"
done
