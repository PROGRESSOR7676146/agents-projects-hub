#!/bin/bash
# Each scenario gets a disposable filesystem, process tree and loopback network.
set -eu
binary=$(realpath -e -- "${1:?supply the path to the agy executable}")
shift
cd "$(dirname "$0")"
if [ "$#" -eq 0 ]; then
    set -- double edit draft choice free cancel stop disconnect
fi
if [[ "$#" == 1 && "$1" == matrix ]]; then
    set -- worker:gemini-3.8-flash:{low,medium,high} \
        worker:gemini-4-neon:{low,medium,high,xhigh} \
        worker:gemini-4-carbon:{low,medium,high} \
        worker:gemini-4-hydrogen:{low,medium,high,xhigh}
fi
for scenario in "$@"; do
    echo "Running $scenario"
    entry=fixture
    interpreter=/usr/bin/python3
    extra=()
    if [[ "${scenario%%:*}" =~ ^worker(-loss|-tool|-question|-custom)?$ ]]; then
        entry=worker
        prefix=$(python3 -c 'import sys;print(sys.base_prefix)')
        libs=$(python3 -c 'import sysconfig;print(sysconfig.get_path("purelib"))')
        interpreter=/opt/python/bin/python3
        extra=(--ro-bind "$prefix" /opt/python --ro-bind "$PWD/worker.py" /lab/worker.py
               --ro-bind "$PWD/../../src" /lab/src)
        for module in git_fixtures fault_matrix_support; do
            extra+=(--ro-bind "$PWD/../../tests/$module.py" "/lab/tests/$module.py")
        done
        for dep in PIL pillow.libs aiohappyeyeballs aiohttp aiosignal attr attrs frozenlist idna multidict propcache typing_extensions.py yarl; do
            extra+=(--ro-bind "$libs/$dep" "/lab/deps/$dep")
        done
    fi
    timeout -k 3 45 /usr/bin/bwrap --die-with-parent --unshare-all --new-session --clearenv \
        --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 \
        --proc /proc --dev /dev --tmpfs /tmp --dir /etc --ro-bind /etc/ld.so.cache /etc/ld.so.cache \
        --ro-bind "$binary" /opt/agy --ro-bind "$PWD/../../src/hermes_codex_router/acp_dialogue.py" /lab/dialogue.py \
        "${extra[@]}" \
        --ro-bind "$PWD/fixture.py" /lab/fixture.py --dir /tmp/home --dir /tmp/work \
        --setenv PATH /usr/bin:/bin --setenv HOME /tmp/home --setenv USER example \
        --setenv LANG C.UTF-8 --setenv AGY_CLI_DISABLE_AUTO_UPDATE 1 --chdir /tmp/work \
        "$interpreter" -EsB "/lab/$entry.py" "$scenario"
done
