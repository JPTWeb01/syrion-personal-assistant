"""CI skips the pytest steps only when a pull request touches nothing they read (CONTRIBUTING.md).

The rule is scripts/ci/needs-python-tests.sh. These cases pin it: it says "false" only for the
dashboard, docs/ and top-level Markdown, and "true" for anything else or anything in doubt.
"""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "ci" / "needs-python-tests.sh"
BASH = shutil.which("bash")

pytestmark = pytest.mark.skipif(
    sys.platform == "win32" or BASH is None,
    reason="the rule runs in CI's Linux job; Windows may resolve bash to WSL",
)


def decide(*paths: str) -> str:
    stdin = "".join(f"{path}\n" for path in paths).encode()  # bytes, so no OS adds a \r
    assert BASH is not None
    done = subprocess.run(  # noqa: S603 - fixed script, test-controlled input
        [BASH, str(SCRIPT)], input=stdin, capture_output=True, check=True
    )
    return done.stdout.decode().strip()


@pytest.mark.parametrize(
    "paths",
    [
        ("apps/dashboard/src/components/agents.tsx",),
        ("apps/dashboard/e2e/brief.spec.ts", "docs/ROADMAP.md", "README.md"),
        ("docs/decisions/0001-repository-and-workflow.md",),
    ],
)
def test_only_files_the_tests_never_read_skip_them(paths: tuple[str, ...]) -> None:
    assert decide(*paths) == "false"


@pytest.mark.parametrize(
    "paths",
    [
        ("services/runtime/src/syrion_runtime/app.py",),
        ("apps/dashboard/src/a.tsx", "packages/contracts/relay/crypto.vectors.json"),
        ("apps/dashboard/src/a.tsx", "scripts/windows/Set-SyrionAccess.ps1"),
        (".github/workflows/ci.yml",),
        ("package-lock.json",),
        ("scripts/ci/needs-python-tests.sh",),
        ("apps/dashboard.md",),
        ("apps/dashboard/../../services/runtime/x.py",),
        ('"apps/dashboard/\303\251.md"',),
        (),
    ],
)
def test_anything_else_or_in_doubt_runs_them(paths: tuple[str, ...]) -> None:
    assert decide(*paths) == "true"
