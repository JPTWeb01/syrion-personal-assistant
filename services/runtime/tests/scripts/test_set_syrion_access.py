"""scripts/windows/Set-SyrionAccess.ps1: plan, apply, verify and remove (ADR-0017).

Planning and checking run on any Windows machine. The full cycle creates a real local account and
changes ACLs, so it runs only elevated with SYRION_ACL_TESTS=1 (the Windows CI job sets it).
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows script")

SCRIPT = Path(__file__).resolve().parents[4] / "scripts" / "windows" / "Set-SyrionAccess.ps1"
SYRION = Path(sys.executable).with_name("syrion.exe")
HIDDEN_KEY = (
    "HKLM:\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion\\Winlogon\\SpecialAccounts\\UserList"
)


def _powershell(command: list[str]) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "SYRION_DATA_DIR"}
    return subprocess.run(  # noqa: S603 - fixed executable, test-controlled arguments
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", *command],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        timeout=180,
        check=False,
    )


def _script(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return _powershell(["-File", str(SCRIPT), *(str(a) for a in args)])


def _syrion(data_dir: Path, *args: str) -> str:
    env = {**os.environ, "SYRION_DATA_DIR": str(data_dir)}
    return subprocess.run(  # noqa: S603
        [str(SYRION), *args], env=env, check=True, capture_output=True, text=True
    ).stdout


class Layout:
    def __init__(self, base: Path, account: str, state_key: str) -> None:
        self.account = account
        self.state_key = state_key
        self.data = base / "data"
        self.old = base / "old"
        self.vault = base / "vault"
        self.private = self.vault / "private"
        self.private.mkdir(parents=True)
        self.old.mkdir()

    def common(self, *, default_syrion: bool = False) -> list[str | Path]:
        args: list[str | Path] = [
            "-AccountName", self.account,
            "-DataDir", self.data,
            "-MoveFrom", self.old,
            "-StateKey", self.state_key,
            "-SkipEnvironment",
        ]  # fmt: skip
        return args if default_syrion else [*args, "-SyrionExe", SYRION]


@pytest.fixture
def layout(tmp_path: Path) -> Layout:
    suffix = uuid.uuid4().hex[:8]
    return Layout(tmp_path, f"syrion-t{suffix}", f"HKCU:\\Software\\SyrionTest\\{suffix}")


def test_the_plan_changes_nothing(layout: Layout) -> None:
    _syrion(layout.old, "roots", "add", str(layout.vault))
    _syrion(layout.old, "roots", "add", str(layout.private), "--restricted")

    result = _script(*layout.common())
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "Nothing changes in this run" in out
    assert f"would   create the standard account {layout.account}" in out
    assert f"would   create {layout.data}" in out
    assert f"would   move the database from {layout.old}" in out
    # the roots came from `syrion roots list --json` in the old database
    assert f"would   let {layout.account} read {layout.vault.resolve()}" in out
    assert f"would   deny {layout.account} any read of {layout.private.resolve()}" in out
    assert not layout.data.exists()
    assert (layout.old / "syrion.db").is_file()


def test_a_single_root_from_the_database(layout: Layout) -> None:
    # PowerShell 5.1 does not unroll a one-element JSON array by itself. This run also finds the
    # repository's syrion.exe by default, as the owner's run does.
    _syrion(layout.old, "roots", "add", str(layout.vault))
    result = _script(*layout.common(default_syrion=True))
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert f"read {layout.vault.resolve()}" in out
    assert "deny" not in out


def test_no_database_and_no_roots(layout: Layout) -> None:
    out = _script(*layout.common()).stdout
    assert "no database yet" in out
    assert "no roots to grant" in out


def test_verify_reports_what_is_missing(layout: Layout) -> None:
    result = _script("-Verify", *layout.common(), "-Root", layout.vault)
    assert result.returncode == 1
    assert f"DRIFT   not yet: account {layout.account} exists" in result.stdout
    assert "difference(s)" in result.stdout


def test_changes_need_an_elevated_shell(layout: Layout) -> None:
    if ctypes.windll.shell32.IsUserAnAdmin():
        pytest.skip("this shell is elevated")
    result = _script("-Apply", *layout.common())
    assert result.returncode != 0
    assert "Run as administrator" in result.stderr + result.stdout


# --- the full cycle, elevated only -----------------------------------------------------------


def _elevated() -> bool:
    return sys.platform == "win32" and bool(ctypes.windll.shell32.IsUserAnAdmin())


def _acl(path: Path) -> dict[str, object]:
    command = (
        f"$a = (Get-Item -LiteralPath '{path}' -Force).GetAccessControl('Access'); "
        "@{ protected = $a.AreAccessRulesProtected; rules = @($a.GetAccessRules($true, $false, "
        "[Security.Principal.NTAccount]) | ForEach-Object { @{ who = $_.IdentityReference.Value; "
        "type = [string]$_.AccessControlType } }) } | ConvertTo-Json -Depth 4"
    )
    result = _powershell(["-Command", command])
    assert result.returncode == 0, result.stderr
    loaded: dict[str, object] = json.loads(result.stdout)
    return loaded


def _rules(path: Path) -> list[dict[str, str]]:
    rules = _acl(path)["rules"]
    if rules is None:
        return []
    assert isinstance(rules, list)
    return rules


def _types_for(path: Path, account: str) -> list[str]:
    suffix = "\\" + account.lower()
    return [r["type"] for r in _rules(path) if r["who"].lower().endswith(suffix)]


@pytest.fixture
def elevated(layout: Layout) -> Iterator[Layout]:
    if not (_elevated() and os.environ.get("SYRION_ACL_TESTS") == "1"):
        pytest.skip("creates a local account: set SYRION_ACL_TESTS=1 in an elevated shell")
    layout.state_key = layout.state_key.replace("HKCU:\\Software", "HKLM:\\SOFTWARE")
    try:
        yield layout
    finally:
        _powershell([
            "-Command",
            f"Remove-LocalUser -Name '{layout.account}' -ErrorAction SilentlyContinue; "
            "Remove-Item -LiteralPath 'HKLM:\\SOFTWARE\\SyrionTest' -Recurse -Force "
            "-ErrorAction SilentlyContinue; "
            f"Remove-ItemProperty -LiteralPath '{HIDDEN_KEY}' -Name '{layout.account}' "
            "-ErrorAction SilentlyContinue",
        ])  # fmt: skip


def test_apply_verify_drift_revoke_and_remove(elevated: Layout) -> None:
    layout = elevated
    _syrion(layout.old, "roots", "add", str(layout.vault))
    _syrion(layout.old, "roots", "add", str(layout.private), "--restricted")

    applied = _script("-Apply", *layout.common())
    assert applied.returncode == 0, applied.stdout + applied.stderr
    assert "OK: " in applied.stdout  # audit verify of the copied database
    assert (layout.data / "syrion.db").is_file()
    assert (layout.old / "syrion.db.moved").is_file()
    assert not (layout.old / "syrion.db").exists()

    assert _acl(layout.data)["protected"] is True
    assert len(_rules(layout.data)) == 4
    assert _types_for(layout.data, layout.account) == ["Allow"]
    assert _types_for(layout.vault, layout.account) == ["Allow"]
    assert _types_for(layout.private, layout.account) == ["Deny"]
    assert _acl(layout.data / "syrion.db")["protected"] is False
    assert _rules(layout.data / "syrion.db") == []

    verified = _script("-Verify", *layout.common())
    assert verified.returncode == 0, verified.stdout
    assert "Everything matches." in verified.stdout
    again = _script("-Apply", *layout.common())
    assert "  change  " not in again.stdout  # nothing left to do

    # someone opens the data folder to everyone
    subprocess.run(  # noqa: S603
        ["icacls", str(layout.data), "/grant", "*S-1-1-0:(OI)(CI)R"],  # noqa: S607
        check=True,
        capture_output=True,
    )
    drifted = _script("-Verify", *layout.common())
    assert drifted.returncode == 1
    assert "is open only to" in drifted.stdout
    assert _script("-Apply", *layout.common()).returncode == 0
    assert _script("-Verify", *layout.common()).returncode == 0

    # the restricted root is removed from Syrion: its deny goes too
    listed = json.loads(_syrion(layout.data, "roots", "list", "--json"))
    restricted = next(r for r in listed if r["classification"] == "restricted")
    _syrion(layout.data, "roots", "remove", restricted["id"])
    stale = _script("-Verify", *layout.common())
    assert stale.returncode == 1
    assert "is no longer a root" in stale.stdout
    assert _script("-Apply", *layout.common()).returncode == 0
    assert _types_for(layout.private, layout.account) == []
    assert _script("-Verify", *layout.common()).returncode == 0

    removed = _script("-Remove", "-DeleteAccount", *layout.common())
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert f"delete the account {layout.account}" in removed.stdout
    assert _types_for(layout.vault, layout.account) == []
    assert (layout.data / "syrion.db").is_file()  # the data stays
