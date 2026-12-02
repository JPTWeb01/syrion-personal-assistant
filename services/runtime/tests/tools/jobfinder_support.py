"""A scratch Job Finder: a bare origin and a clone, made with real git in tmp_path."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from syrion_runtime.tools.job_finder import make_git

GIT = ("git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid")
local_git = make_git(("https", "file"))  # the reader, allowed to fetch from a local origin


def git(cwd: Path, *args: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env["GIT_CONFIG_NOSYSTEM"] = "1"
    done = subprocess.run(  # noqa: S603 - the test's own fixed git command
        [*GIT, "-c", "init.defaultBranch=main", "-c", "commit.gpgsign=false", *args],
        cwd=cwd,
        capture_output=True,
        check=True,
        env=env,
    )
    return done.stdout.decode().strip()


def match(match_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "id": match_id,
        "source": "greenhouse",
        "title": f"Developer {match_id}",
        "company": "Acme",
        "location": "Remote, Canada",
        "remote": True,
        "job_type": "full_time",
        "posted": "2026-11-30",
        "url": f"https://jobs.example/{match_id}",
        "salary": "",
        "bucket": "remote_canada",
        "contract": False,
        "score": 50,
        "eligible": True,
        "why": ["Python"],
        "gaps": [],
        "found": "2026-12-01",
        **fields,
    }


class JobFinderRepo:
    def __init__(self, base: Path) -> None:
        self.origin = base / "origin.git"
        self.writer = base / "writer"  # stands in for GitHub Actions pushing each morning
        self.clone = base / "job-finder"
        self.origin.mkdir(parents=True)
        git(self.origin, "init", "--bare", "--quiet")
        git(base, "clone", "--quiet", str(self.origin), str(self.writer))
        (self.writer / "data").mkdir()
        (self.writer / "data" / "profile.json").write_text('{"name": "private"}', "utf-8")

    def push(
        self, matches: Any, message: str = "daily run", files: dict[str, bytes] | None = None
    ) -> str:
        data = matches if isinstance(matches, bytes) else json.dumps(matches).encode()
        (self.writer / "data" / "matches.json").write_bytes(data)
        for name, content in (files or {}).items():  # reports/ and guides/, as Job Finder writes
            path = self.writer / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        git(self.writer, "add", "-A")
        git(self.writer, "commit", "--quiet", "--allow-empty", "-m", message)
        git(self.writer, "push", "--quiet", "origin", "HEAD:main")
        return git(self.writer, "rev-parse", "HEAD")

    def make_clone(self) -> Path:
        git(self.origin.parent, "clone", "--quiet", str(self.origin), str(self.clone))
        return self.clone

    def use_https_origin(self, url: str = "https://127.0.0.1:9/job-finder.git") -> None:
        """An https origin nobody answers on, so a real fetch fails quickly without a prompt."""
        git(self.clone, "remote", "set-url", "origin", url)


@pytest.fixture
def jobrepo(tmp_path: Path) -> JobFinderRepo:
    return JobFinderRepo(Path(os.path.realpath(tmp_path)))
