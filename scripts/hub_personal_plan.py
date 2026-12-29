"""Pin the two sides of a same-release personal chat transition.

The sealed supervisor retains the exact pair. No service or live config effects.
"""

from __future__ import annotations

import copy
import os
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from scripts import hub_archive_gate as gate
from scripts import hub_deploy as d
from scripts import hub_worker_window as workers
from scripts.hub_deploy import need
from scripts.hub_worker_window import digest, encode

AGENTS = frozenset(("codex", "claude", "antigravity", "opencode"))
GATEWAY = "hermes-gateway.service"
PREFIX = "agents-projects-hub@"


def poller(agent):
    return PREFIX + agent + ".service"


def listener_path(inst, agent):
    return Path(inst["units_dir"]) / (poller(agent) + ".d") / inst["managed_dropin_name"]


def _roots(chats):
    need(
        len(chats) == 4
        and {r["agent_id"] for r in chats} == AGENTS
        and len({r["owner_user_id"] for r in chats}) == 1
        and len({r["bot_user_id"] for r in chats}) == 4,
        "expected four distinct registrations for one owner",
    )
    seen = set()
    for row in chats:
        root = Path(row["root"])
        info = root.lstat()
        need(
            root.resolve() == root
            and stat.S_ISDIR(info.st_mode)
            and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700
            and (root / ".git").is_dir()
            and not (root / ".git").is_symlink()
            and (info.st_dev, info.st_ino) == (row["device"], row["inode"])
            and all(not (a == root or a in root.parents or root in a.parents) for a in seen),
            "private workspace changed",
        )
        seen.add(root)


@dataclass(frozen=True)
class Side(workers.Side):
    commands: bytes
    enabled: bool

    def files(self, path):
        # The rescue release may have a second claude_config row, with no
        # active snapshot. Never select a config by kind alone.
        plan = self.read()
        files = {path: self.descriptor}
        for kind, filename in (
            ("hub_config", plan["installation"]["hub_config"]),
            ("claude_config", plan["candidate_config"]),
        ):
            matches = [r for r in plan["files"] if r["kind"] == kind and r["path"] == filename]
            need(
                len(matches) == 1
                and Path(filename) not in files
                and matches[0]["after_mode"] == 0o600,
                "missing or overlapping personal config",
            )
            snap = matches[0]["after"]
            raw = d._private_bytes(self.directory / snap["copy"])
            need(digest(raw) == snap["sha256"], "personal config snapshot changed")
            files[Path(filename)] = raw
        return files

    def inputs(self, path):
        plan = self.read()
        files = self.files(path)
        inst = plan["installation"]
        listener = listener_path(inst, "claude")
        need(len(files) == 3 and listener not in files, "overlapping personal inputs")
        files[listener] = None
        if self.enabled:
            (row,) = [r for r in plan["files"] if r["path"] == str(listener)]
            files[listener] = d._private_bytes(self.directory / row["after"]["copy"])
        return files

    def check(self, path):
        plan = super().check(path)
        inst = plan["installation"]
        listener = listener_path(inst, "claude")
        if not self.enabled:
            need(not os.path.lexists(listener), "unexpected Claude listener")
        expected = {listener} if self.enabled else set()
        if os.path.lexists(listener.parent):
            need(
                listener.parent.resolve() == listener.parent
                and set(listener.parent.iterdir()) == expected,
                "foreign Claude overrides",
            )
        return plan

    def binding(self, path):
        plan = self.read()
        files = self.inputs(path)
        # Reader ownership changes across the switch. A nightly release's
        # unchanged-config projection cannot describe these two maps.
        readers = {plan["installation"]["controller_unit"]: "shared"}
        for agent in AGENTS:
            if self.enabled or agent != "claude":
                readers[poller(agent)] = (
                    "shared" if self.enabled or agent == "codex" else agent + "-dm"
                )
        return dict(
            readers=readers,
            plan=self.sha256,
            enabled=self.enabled,
            descriptor=digest(self.descriptor),
            primary=digest(files[Path(plan["installation"]["hub_config"])]),
            worker=digest(files[Path(plan["candidate_config"])]),
            commands=digest(self.commands),
        )


def _commands(plan, commands):
    inst = plan["installation"]
    order = inst["restart_order"]
    need(
        order == plan["restart_order"]
        and len(order) == len(set(order))
        and GATEWAY in order
        and set(commands) == set(order) - {GATEWAY},
        "service inventory differs",
    )
    cli = d._runtime_cli(plan["new_runtime"])
    direct = {poller(a): [cli, "serve", inst["hub_config"], "--agent", a] for a in AGENTS}
    need(
        {u for u in commands if u.startswith(PREFIX)} == set(direct) - {poller("claude")},
        "unexpected personal pollers",
    )
    direct[inst["controller_unit"]] = [cli, "controller", inst["hub_config"]]
    for unit, argv in commands.items():
        need(
            plan["unit_runtime_modes"][unit] == "process"
            and len(argv) > 1
            and argv[0] == cli
            and (
                argv == direct[unit] if unit in direct else argv[1] not in ("controller", "serve")
            ),
            "wrong service command",
        )
    return {**commands, poller("claude"): direct[poller("claude")]}


def _copy_target(base, target, chats, out, commands):
    inst = target["installation"]
    listener = poller("claude")
    order = target["restart_order"]
    order.insert(order.index(poller("codex")), listener)
    inst["restart_order"] = order
    target["unit_runtime_modes"][listener] = "process"
    target["personal_window"] = base.sha256
    template = None
    for row in target["files"]:
        for label in ("before", "after", "rollback"):
            snap = row.get(label)
            if snap is None:
                continue
            raw = d._private_bytes(base.directory / snap["copy"])
            need(digest(raw) == snap["sha256"], "source snapshot changed")
            if (
                label == "after"
                and row["kind"] in workers.CONFIGS
                and row["path"] in (inst["hub_config"], target["candidate_config"])
            ):
                config = gate.strict_object(raw)
                need(
                    "personal_chats" not in config
                    and all(
                        type(config.get(k)) is int and config[k] == base.size
                        for k in workers.COUNTS
                    ),
                    "unexpected personal baseline",
                )
                raw = encode(dict(config, personal_chats=chats))
                need(
                    d._same(
                        d._config_object(d._private_bytes(base.directory / snap["copy"])),
                        {k: v for k, v in d._config_object(raw).items() if k != "personal_chats"},
                    ),
                    "config precision changed",
                )
                snap["sha256"] = digest(raw)
                row["changed"] = True
            if label == "after" and row["path"] == str(listener_path(inst, "codex")):
                template = raw
            d._write_private(out / snap["copy"], raw)
    codex = ("ExecStart=" + " ".join(commands[poller("codex")]) + "\n").encode()
    need(
        template is not None
        and template.endswith(codex)
        and template.count(b"ExecStart=") == 2
        and b"\nExecStart=\n" + codex in template,
        "unqualified poller template",
    )
    raw = template[: -len(codex)] + ("ExecStart=" + " ".join(commands[listener]) + "\n").encode()
    name = f"{len(target['files']):03d}-after"
    d._write_private(out / name, raw)
    target["files"].append(
        dict(
            path=str(listener_path(inst, "claude")),
            kind="dropin",
            before=None,
            after=dict(copy=name, sha256=digest(raw)),
            mode=0o644,
            after_mode=0o644,
            rollback=None,
            rollback_mode=0o644,
            changed=True,
        )
    )
    bound = d.bind_plan(target)
    d._write_private(out / "plan.json", d.canonical_document(bound))
    descriptor = encode(inst)
    d._write_private(out / "installation.json", descriptor)
    need(d.load_installation(out / "installation.json") == inst, "invalid target installation")
    d._sync_dir(out)
    d._sync_dir(out.parent)
    return Side(base.size, out, bound["sha256"], descriptor, d.canonical_document(commands), True)


def prepare(path, chats, commands, qualified):
    """Keep migration history, including the separate rescue config and its exact bytes."""
    inst = d.load_installation(path)
    with d._lock(inst):
        d._unfinished(inst)
        window, directory, plan = d._accepted_window(inst)
        before, current = plan.get("state_schema_before"), plan["state_schema"]
        need(
            not d._amendments(window)
            and not {"personal_window", "worker_window"} & plan.keys()
            and type(before) is int
            and type(current) is int
            and (before, current) in ((65, 66), (66, 66), (66, 69), (69, 69))
            and current == d._live_schema(inst),
            "need an unamended qualified personal baseline",
        )
        if before == current:
            need(not any(k.startswith("rollback_") for k in plan), d.SAME_SCHEMA_ROLLBACK)
        # Reuse release recovery's choice. After migration the old runtime
        # cannot read the live databases, even if it is still on disk.
        rescue, _, _ = d._rollback_target(plan, current)
        need(
            (plan["new_runtime"]["git_sha"], plan[rescue]["git_sha"]) == qualified
            and qualified[0] != qualified[1],
            "wrong qualified release pair",
        )
        _roots(chats)
        target_commands = _commands(plan, commands)
        base = Side(
            8,
            directory,
            d.bind_plan(plan)["sha256"],
            d._private_bytes(path),
            d.canonical_document(commands),
            False,
        )
        base.check(path)
        out = Path(tempfile.mkdtemp(prefix="plan-personal-", dir=inst["ops_dir"]))
        active = _copy_target(base, copy.deepcopy(plan), chats, out, target_commands)
        verify_pair(path, (base, active))
        return base, active


def verify_pair(path, pair):
    base, active = pair
    old, new = base.read(), active.read()
    need(
        not base.enabled
        and active.enabled
        and new["personal_window"] == base.sha256
        and active.commands
        == d.canonical_document(_commands(old, gate.strict_object(base.commands))),
        "unrelated personal plans",
    )
    rows = []
    for file, raw in active.files(path).items():
        if file != path:
            rows.append(gate.strict_object(raw)["personal_chats"])
    need(len(rows) == 2 and d._same(*rows), "personal registrations differ")
    _roots(rows[0])
