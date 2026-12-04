"""Fingerprint the checked-in inputs covered by the source review for unattended release."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path

PROFILE = "config/nightly-compatibility.json"


def _normalized(path: str, data: bytes, package: bytes) -> bytes:
    # Ignore only the project's version literal in known release bookkeeping.
    # A change elsewhere on the same path remains a change to the reviewed inputs.
    patterns = {
        "pyproject.toml": rb'(?m)^(version = ")VERSION(")$',
        "uv.lock": rb'(?m)^(name = "agents-projects-hub"\nversion = ")VERSION("\nsource = \{ editable = "\." \})$',
        "src/hermes_codex_router/_build_info.py": rb'(?m)^(PACKAGE_VERSION = ")VERSION(")$',
        "recovery/agents-projects-hub/RUNBOOK.md": rb"(?m)^(Maintained for Hub `)"
        + b"VERSION"
        + rb"(`, state schema )",
    }
    if path == "recovery/agents-projects-hub/manifest.json":
        value = json.loads(data)
        if value.get("maintained_release") == package.decode():
            value["maintained_release"] = "<release>"
        return json.dumps(value, sort_keys=True).encode()
    if path == PROFILE:
        value = json.loads(data)
        value.pop("source_sha256", None)
        return json.dumps(value, sort_keys=True).encode()
    if path in patterns:
        pattern = patterns[path].replace(b"VERSION(", re.escape(package) + b"(")
        if len(re.findall(pattern, data)) == 1:
            return re.sub(pattern, rb"\g<1><release>\g<2>", data)
    return data


def fingerprint(root: Path) -> str:
    package = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"].encode()
    result = hashlib.sha256()
    names = subprocess.check_output(
        ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
    )
    for name in sorted(filter(None, names.split(b"\x00"))):
        path = Path(name.decode())
        if path.parts[0] in {"docs", "tests"} or (len(path.parts) == 1 and path.suffix == ".md"):
            continue
        file = root / path
        if not file.is_file() or file.is_symlink():
            raise ValueError("unsupported release source")
        data = _normalized(path.as_posix(), file.read_bytes(), package)
        mode = b"x" if file.stat().st_mode & 0o111 else b"-"
        result.update(name + b"\x00" + mode + hashlib.sha256(data).digest())
    return result.hexdigest()


if __name__ == "__main__":
    print(fingerprint(Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()))
