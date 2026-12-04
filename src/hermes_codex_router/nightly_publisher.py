"""Read GitHub's tag ancestry and exact Actions run evidence before staging code."""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path

from .nightly_selection import TAG

SHA = re.compile(r"[0-9a-f]{40}")
CHECKS = {
    "validation / validate (3.11)",
    "validation / validate (3.12)",
    "validation / validate (3.13)",
    "validation / namespace",
    "validation / tlive",
    "release",
}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def version(tag):
    require(isinstance(tag, str) and TAG.fullmatch(tag), "invalid stable tag")
    return tuple(map(int, tag[1:].split(".")))


class Publisher:
    def __init__(self, repo, run):
        self.repo, self.run = repo, run

    def api(self, path):
        argv = ["gh", "api", "--hostname", "github.com", "repos/" + self.repo + "/" + path]
        return json.loads(self.run(argv, timeout=30).stdout)

    def on_branch(self, revision, head):
        require(SHA.fullmatch(revision) and SHA.fullmatch(head), "invalid commit")
        result = self.api(f"compare/{revision}...{head}?per_page=1")
        require(result["base_commit"]["sha"] == revision, "unbound comparison")
        return result["merge_base_commit"]["sha"] == revision

    def latest(self):
        head = self.api("commits/main")["sha"]
        tags = {}
        for page in range(1, 21):
            rows = self.api(f"tags?per_page=100&page={page}")
            require(isinstance(rows, list) and len(rows) <= 100, "invalid tag response")
            for row in rows:
                tag = row["name"]
                if TAG.fullmatch(tag):
                    require(
                        tag not in tags and SHA.fullmatch(row["commit"]["sha"]),
                        "ambiguous tag list",
                    )
                    tags[tag] = row["commit"]["sha"]
            if len(rows) < 100:
                break
        else:
            raise ValueError("tag list incomplete")
        for tag in sorted(tags, key=version, reverse=True):
            revision = tags[tag]
            if self.on_branch(revision, head):
                return tag, revision
        raise ValueError("no stable tag on main")

    def catalog(self, tag, revision, scratch):
        version(tag)
        require(SHA.fullmatch(revision), "invalid release commit")
        release = self.api("releases/tags/" + tag)
        require(
            release["tag_name"] == tag
            and release["draft"] is False
            and release["prerelease"] is False
            and self.api("commits/" + tag)["sha"] == revision,
            "release tag or publication changed",
        )
        query = f"actions/workflows/release.yml/runs?event=push&head_sha={revision}&per_page=100"
        result = self.api(query)
        require(
            result["total_count"] == len(result["workflow_runs"]), "incomplete publishing run list"
        )
        runs = [
            r
            for r in result["workflow_runs"]
            if r["head_branch"] == tag
            and r["head_sha"] == revision
            and r["path"] == ".github/workflows/release.yml"
            and r["event"] == "push"
            and r["repository"]["full_name"].casefold() == self.repo.casefold()
            and r["head_repository"]["full_name"].casefold() == self.repo.casefold()
        ]
        require(
            len(runs) == 1
            and runs[0]["status"] == "completed"
            and runs[0]["conclusion"] == "success",
            "publishing workflow unverified",
        )
        run = runs[0]
        run_id, attempt = run["id"], run["run_attempt"]
        require(
            all(type(n) is int and n > 0 for n in (run_id, attempt)), "invalid workflow identity"
        )
        jobs = self.api(f"actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100")
        require(
            jobs["total_count"] == len(jobs["jobs"])
            and CHECKS <= {j["name"] for j in jobs["jobs"]}
            and all(
                j["head_sha"] == revision
                and j["status"] == "completed"
                and j["conclusion"] == "success"
                for j in jobs["jobs"]
            ),
            "exact commit checks incomplete",
        )
        with tempfile.TemporaryDirectory(dir=scratch) as tmp:
            self.run(
                [
                    "gh",
                    "run",
                    "download",
                    str(run_id),
                    "--repo",
                    "github.com/" + self.repo,
                    "--name",
                    f"nightly-catalog-{attempt}",
                    "--dir",
                    tmp,
                ],
                timeout=60,
            )
            path = Path(tmp) / "SHA256SUMS"
            require(
                list(Path(tmp).iterdir()) == [path]
                and not path.is_symlink()
                and path.is_file()
                and 0 < path.stat().st_size < 8192,
                "publishing artifact incomplete",
            )
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
        return {
            "repository": self.repo,
            "tag": tag,
            "git_sha": revision,
            "workflow": ".github/workflows/release.yml",
            "run_id": run_id,
            "attempt": attempt,
            "catalog_sha256": digest,
        }
