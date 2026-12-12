"""Build an exact, reviewable rollback tree from Git objects, never the working tree."""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import re
import sqlite3
import subprocess
import tomllib
from contextlib import closing
from dataclasses import dataclass
from datetime import date
from pathlib import Path

PKG = "src/hermes_codex_router/"
REGISTRY = PKG + "migrations.py"
COMPAT = PKG + "schema_compatibility.py"
CAPABILITIES = PKG + "artifact_capabilities.py"
INVENTORY = PKG + "artifact_recovery_inventory.py"
# Closed set of local imports used by the inventory, including its helpers' imports.
# No candidate reader edits, including a change to the ledger schema or its predicates.
INVENTORY_DEPS = (
    PKG + "schema_artifact_losses.py",
    PKG + "artifact_loss_state.py",
    PKG + "delivery_receipts.py",
    CAPABILITIES,
)
RECOVERY = "recovery/agents-projects-hub/"
MANIFEST = RECOVERY + "manifest.json"
FLAGS = ("EXPLICIT_ARTIFACT_LOSS_DECLARATION", "RECEIPT_BOUND_ARTIFACT_CLEANUP")
FIXTURES = ("tests/test_execution_journal.py", "tests/test_session_adoption_migrations.py")
INPUTS = (
    REGISTRY,
    COMPAT,
    *INVENTORY_DEPS,
    INVENTORY,
    MANIFEST,
    *FIXTURES,
    "pyproject.toml",
    "README.md",
    "CHANGELOG.md",
    "docs/status/PROJECT_STATUS.md",
    PKG + "_build_info.py",
    "uv.lock",
    RECOVERY + "RUNBOOK.md",
    "tests/test_release_identity.py",
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def git(root, *args, data=None):
    try:
        return subprocess.run(
            ["git", "--no-replace-objects", *args],
            cwd=root,
            input=data,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"Git {args[0]} failed; check pinned inputs") from exc


def tree(root, revision):
    require(
        isinstance(revision, str) and re.fullmatch("[0-9a-f]{40}", revision),
        "expected full commit SHA",
    )
    require(git(root, "cat-file", "-t", revision) == b"commit\n", "not a commit")
    entries = {}
    for item in git(root, "ls-tree", "-rz", revision).split(b"\0")[:-1]:
        identity, name = item.decode().split("\t", 1)
        entries[name] = identity
    return entries


def read(root, revision, name):
    return git(root, "cat-file", "blob", f"{revision}:{name}").decode()


def semver(text):
    require(
        isinstance(text, str)
        and re.fullmatch(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)", text),
        "invalid version",
    )
    return tuple(map(int, text.split(".")))


def version(root, revision):
    return tomllib.loads(read(root, revision, "pyproject.toml"))["project"]["version"]


def check_tag(root, revision, release):
    semver(release)
    tag = "v" + release
    require(
        git(root, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode().strip()
        == revision,
        "release tag mismatch",
    )
    return tag


def schema(root, revision):
    matches = re.findall(
        r"^MAX_SUPPORTED_SCHEMA_VERSION = ([0-9]+)$", read(root, revision, COMPAT), re.M
    )
    require(len(matches) == 1, "invalid schema declaration")
    return int(matches[0])


def once(text, old, new):
    require(text.count(old) == 1, f"missing or duplicate rollback anchor: {old[:60]}")
    return text.replace(old, new)


def classify(module, symbol):
    """Enumerate objects, not semantics. Only literal CREATEs, no Python execution."""
    require(len(module) <= 65536, "migration too large")
    require(module.endswith(b"\n") and b"\r" not in module, "expected LF migration source")
    body = ast.parse(module).body
    if (
        body
        and isinstance(body[0], ast.Expr)
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str)
    ):
        body = body[1:]
    require(
        len(body) == 1
        and isinstance(body[0], ast.Assign)
        and len(body[0].targets) == 1
        and isinstance(body[0].targets[0], ast.Name)
        and body[0].targets[0].id == symbol
        and isinstance(body[0].value, ast.Constant)
        and isinstance(body[0].value.value, str),
        "expected one literal migration",
    )
    tables = set()
    with closing(sqlite3.connect(":memory:")) as db:
        pending = ""
        for line in body[0].value.value.splitlines(keepends=True):
            pending += line
            if not sqlite3.complete_statement(pending):
                continue
            sql = pending.strip()
            pending = ""
            table = re.match(r"CREATE TABLE (?:IF NOT EXISTS )?([a-z][a-z0-9_]*)\s*\(", sql)
            if table:
                name = table[1]
                require(name not in tables, "duplicate table")
                tables.add(name)
            else:
                trigger = re.fullmatch(
                    r"CREATE TRIGGER (?:IF NOT EXISTS )?[a-z][a-z0-9_]*\s+"
                    r"BEFORE (?:UPDATE|DELETE) ON ([a-z][a-z0-9_]*)\s+"
                    r"BEGIN SELECT RAISE\(ABORT, '[^']+'\); END;",
                    sql,
                )
                require(trigger and trigger[1] in tables, "unsupported statement or trigger")
            try:
                db.execute(sql)
            except sqlite3.Error as exc:
                raise ValueError("invalid migration statement") from exc
        actual = {
            row[0]
            for row in db.execute(
                "SELECT name FROM sqlite_schema WHERE type='table' AND name!='sqlite_sequence'"
            )
        }
        require(
            not pending.strip() and actual and tables == actual, "incomplete migration inventory"
        )
    return tables


def inventory_without_bound_note(text, bound):
    # Only full-line review comments immediately above this assignment may differ.
    # No normalization elsewhere: a reader change needs a hand-written rollback.
    require("\r" not in text, "unexpected inventory line ending")
    lines = text.split("\n")
    anchor = f"_MAX_SCHEMA = {bound}"
    require(lines.count(anchor) == 1, "candidate inventory bound")
    end = start = lines.index(anchor)
    while start and lines[start - 1].startswith("#"):
        start -= 1
    return lines[:start], lines[end + 1 :]


def registration(before, after, old):
    new = old + 1
    pattern = rf"^from \.(schema_[a-z0-9_]+) import ([A-Z][A-Z0-9_]*) as MIGRATION_{new}\n"
    matches = list(re.finditer(pattern, after, re.M))
    require(len(matches) == 1, "expected one new migration import")
    match = matches[0]
    previous = f"        MIGRATION_{old},\n"
    expected = once(before, previous, previous + f"        MIGRATION_{new},\n")
    require(
        once(after, match[0], "") == expected
        and any(
            isinstance(node, ast.ImportFrom)
            and node.lineno == after.count("\n", 0, match.start()) + 1
            for node in ast.parse(after).body
        ),
        "unsupported migration registry change",
    )
    return PKG + match[1] + ".py", match[2]


def release_edits(files, old, new, base, release, day):
    def edit(name, left, right):
        files[name] = once(files[name], left, right)

    for name, anchor in [
        ("pyproject.toml", 'version = "{}"'),
        ("uv.lock", 'name = "agents-projects-hub"\nversion = "{}"'),
        (PKG + "_build_info.py", 'PACKAGE_VERSION = "{}"'),
        ("README.md", "> **Status:** v{} alpha."),
        ("docs/status/PROJECT_STATUS.md", "Release: v{}\n"),
        (MANIFEST, '"maintained_release": "{}"'),
    ]:
        edit(name, anchor.format(base), anchor.format(release))
    edit(MANIFEST, f'"state_schema": {old},', f'"state_schema": {new},')
    for anchor in (
        "Maintained for Hub `VERSION`, state schema `{0}`",
        "schema `{0}/{0}`",
        "schema-{0} migration",
        "schema {0} with an older executable",
    ):
        edit(
            RECOVERY + "RUNBOOK.md",
            anchor.format(old).replace("VERSION", base),
            anchor.format(new).replace("VERSION", release),
        )
    header = f"## [{base}] - "
    edit(
        "CHANGELOG.md",
        header,
        f"## [{release}] - {day}\n\n"
        f"- Rollback only: {base} with additive schema {new}. New document-loss declarations\n"
        f"  and receipt-bound spool cleanup are disabled. Not an install target.\n\n" + header,
    )
    for flag in FLAGS:
        edit(CAPABILITIES, f"\n{flag} = True\n", f"\n{flag} = False\n")
        check = f'self.assertIs(rendered["{flag.lower()}"], True)'
        edit("tests/test_release_identity.py", check, check.replace("True", "False"))
    edit(
        INVENTORY,
        f"\n_MAX_SCHEMA = {old}\n",
        f"\n# Schema {new}: see tests/rollback_reviews/schema{new}.json.\n_MAX_SCHEMA = {new}\n",
    )


def migration_test(old, new, tables):
    names = "".join(f'    "{name}",\n' for name in sorted(tables))
    return f'''"""Schema {new} rollback: exact classified tables and prior-schema backup."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from hermes_codex_router import migrations
from hermes_codex_router.state import HubState

TABLES = {{
{names}}}


def _tables(path):
    with closing(sqlite3.connect(path)) as db:
        return {{row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}}


class Schema{new}RollbackTests(unittest.TestCase):
    def test_backup_and_reopen(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "state.db"
            with patch.object(migrations, "LATEST_SCHEMA_VERSION", {old}):
                migrations.migrate_database(path)
            before = _tables(path)
            with patch.object(migrations, "LATEST_SCHEMA_VERSION", {new}):
                result = migrations.migrate_database(path)
            self.assertEqual((result.previous_version, result.current_version), ({old}, {new}))
            self.assertIsNotNone(result.backup_path)
            self.assertEqual(_tables(result.backup_path), before)
            self.assertTrue(before.isdisjoint(TABLES))
            self.assertEqual(_tables(path), before | TABLES)
            for _ in range(2):
                with closing(HubState.open(path, codex_permission_profile=None)) as state:
                    self.assertGreaterEqual(state.schema_version, {new})
                self.assertTrue(TABLES <= _tables(path))
'''


@dataclass
class Plan:
    root: Path
    base: str
    candidate: str
    release: str
    target: int
    module: str
    before: dict[str, str]
    after: dict[str, str]

    def patch(self):
        result = []
        for name, text in sorted(self.after.items()):
            old = self.before.get(name, "")
            result.extend(
                difflib.unified_diff(
                    old.splitlines(True),
                    text.splitlines(True),
                    "a/" + name if name in self.before else "/dev/null",
                    "b/" + name,
                )
            )
        return "".join(result)

    def check(self, revision):
        expected = tree(self.root, self.base)
        for path, text in self.after.items():
            oid = git(self.root, "hash-object", "--stdin", data=text.encode()).decode().strip()
            expected[path] = "100644 blob " + oid
        require(expected == tree(self.root, revision), "rollback tree differs from exact allowlist")


def generate(root, candidate, review):
    require(
        isinstance(review, dict)
        and set(review)
        == {
            "base",
            "rollback_version",
            "date",
            "migration_sha256",
            "no_document_references",
            "capabilities",
        },
        "invalid reviewed input",
    )
    caps = review["capabilities"]
    require(
        isinstance(caps, dict)
        and set(caps) == set(FLAGS)
        and all(v is False for v in caps.values()),
        "rollback must disable both capabilities",
    )
    base = review["base"]
    previous, incoming = tree(root, base), tree(root, candidate)
    prior, release = version(root, base), review["rollback_version"]
    check_tag(root, base, prior)
    require(semver(release) > semver(prior), "rollback needs a new version")
    day = date.fromisoformat(review["date"]).isoformat()
    require(day == review["date"], "expected YYYY-MM-DD")
    old = schema(root, base)
    new = old + 1
    require(old >= 62 and schema(root, candidate) == new, "expected a single schema step")
    require(
        all(previous.get(p, "").startswith("100644 blob ") for p in INPUTS), "unsafe base inputs"
    )
    before = {p: read(root, base, p) for p in INPUTS}
    files = before.copy()
    files[COMPAT] = once(
        files[COMPAT],
        f"MAX_SUPPORTED_SCHEMA_VERSION = {old}\n",
        f"MAX_SUPPORTED_SCHEMA_VERSION = {new}\n",
    )
    require(
        files[COMPAT] == read(root, candidate, COMPAT), "unexpected schema compatibility change"
    )
    require(
        inventory_without_bound_note(read(root, candidate, INVENTORY), new)
        == inventory_without_bound_note(before[INVENTORY], old),
        "candidate inventory changed beyond the schema bound and its note",
    )
    require(
        all(
            incoming.get(p, "").startswith("100644 blob ")
            for p in (REGISTRY, COMPAT, INVENTORY, CAPABILITIES)
        ),
        "unsafe candidate inputs",
    )
    require(
        all(previous[p] == incoming.get(p) for p in INVENTORY_DEPS),
        "candidate inventory dependency changed",
    )
    files[REGISTRY] = read(root, candidate, REGISTRY)
    module, symbol = registration(before[REGISTRY], files[REGISTRY], old)
    test = f"tests/test_schema{new}_rollback_artifact.py"
    record = f"tests/rollback_reviews/schema{new}.json"
    require(
        not {module, test, record}.intersection(previous)
        and incoming.get(module, "").startswith("100644 blob "),
        "expected a new regular migration",
    )
    data = git(root, "cat-file", "blob", f"{candidate}:{module}")
    require(
        hashlib.sha256(data).hexdigest() == review["migration_sha256"],
        "migration review digest mismatch",
    )
    tables = classify(data, symbol)
    reasons = review["no_document_references"]
    require(
        isinstance(reasons, dict)
        and set(reasons) == tables
        and all(isinstance(v, str) and v.strip() for v in reasons.values()),
        "incomplete reviewed inventory",
    )
    files[module] = data.decode()
    files[record] = json.dumps(review, sort_keys=True, indent=2) + "\n"
    files[test] = migration_test(old, new, tables)
    release_edits(files, old, new, prior, release, day)
    for name in FIXTURES:
        anchor = '                        "schema_delivery_holds.py",\n'
        files[name] = once(
            files[name], anchor, f'                        "{module.removeprefix(PKG)}",\n' + anchor
        )
    # The two hand-written predecessor tests pin the latest schema. Generated tests do not.
    if old in (62, 63):
        path = f"tests/test_schema{old}_rollback_artifact.py"
        if path in previous:
            before[path] = read(root, base, path)
            text = once(
                before[path],
                f"assertEqual(TARGET_SCHEMA_VERSION, {old})",
                f"assertGreaterEqual(TARGET_SCHEMA_VERSION, {old})",
            )
            text = once(
                text,
                f"self.assertEqual((result.previous_version, result.current_version), ({old - 1}, {old}))",
                f"self.assertEqual(\n            (result.previous_version, result.current_version), ({old - 1}, TARGET_SCHEMA_VERSION)\n        )",
            )
            files[path] = once(
                text,
                f"state.schema_version, {old})",
                "state.schema_version, TARGET_SCHEMA_VERSION)",
            )
    return Plan(root, base, candidate, release, new, module, before, files)
