"""The lexical path rules, for both Windows and POSIX syntax, on any platform."""

from __future__ import annotations

import pytest

from syrion_runtime.tools.paths import FileRefused, Flavour, PathPolicy, RootView, components

WIN = Flavour(windows=True)
POSIX = Flavour(windows=False)


def _code(call: object, *args: object) -> str:
    with pytest.raises(FileRefused) as refused:
        call(*args)  # type: ignore[operator]
    return refused.value.code


# -- components --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        r"C:\Vault\..\Windows\win.ini",  # S-01 traversal
        r"C:\Vault\.\note.md",
        "C:\\Vault\\\\note.md",  # empty segment
        r"\\server\share\note.md",  # UNC
        r"\\?\C:\Vault\note.md",  # extended-length prefix
        r"\\.\PhysicalDrive0",  # device namespace
        r"\??\C:\Vault\note.md",  # NT object path
        "//server/share",
        "C:/Vault/note.md",
        r"Vault\note.md",  # relative
        r"C:Vault\note.md",  # drive-relative
        r"\Vault\note.md",  # rooted, no drive
        r"C:\Vault\note.md:secret",  # alternate data stream
        r"C:\Vault\note.md::$DATA",
        r"C:\Vault\note.md.",  # trailing dot
        r"C:\Vault\note.md ",  # trailing space
        r"C:\Vault\CON",
        r"C:\Vault\nul.txt",
        r"C:\Vault\COM1.md",
        "C:\\Vault\\LPT\u00b9",
        r"C:\Vault\CONIN$",
        r"C:\Vault\a*b",
        r"C:\Vault\a?b",
        r"C:\Vault\a|b",
        "C:\\Vault\\a\x00b",
        "C:\\Vault\\a\nb",
        "",
        "C:\\" + "a" * 1100,
    ],
)
def test_windows_paths_refused(path: str) -> None:
    assert _code(components, path, WIN) == "invalid_path"


@pytest.mark.parametrize(
    "path",
    [
        "/vault/../etc/passwd",
        "/vault/./note.md",
        "/vault//note.md",
        "//host/share",
        "vault/note.md",
        "/vault/a\\b",  # a backslash is not a separator, and would mean something else on Windows
        "/vault/a:b",
        "/vault/note.md ",
        "/vault/\x00",
    ],
)
def test_posix_paths_refused(path: str) -> None:
    assert _code(components, path, POSIX) == "invalid_path"


@pytest.mark.parametrize(
    ("path", "says"),
    [
        (r"\\server\share\note.md", "UNC"),
        (r"\\?\C:\Vault\note.md", "UNC"),
        (r"C:\Vault/note.md", "backslashes"),
    ],
)
def test_refusals_say_why(path: str, says: str) -> None:
    with pytest.raises(FileRefused) as refused:
        components(path, WIN)
    assert says in refused.value.detail


def test_components_split() -> None:
    assert components(r"c:\Vault\Notes\a.md", WIN) == ("C:", ("Vault", "Notes", "a.md"))
    assert components("C:\\", WIN) == ("C:", ())
    assert components("/vault/a.md", POSIX) == ("", ("vault", "a.md"))
    assert components("/", POSIX) == ("", ())


def test_ordinary_names_with_device_like_text_are_allowed() -> None:
    components(r"C:\Vault\console.md", WIN)
    components(r"C:\Vault\CON-notes.md", WIN)
    components(r"C:\Vault\.obsidian", WIN)
    components(r"C:\Vault\COM10.md", WIN)


# -- Flavour.inside ----------------------------------------------------------------------------


def test_inside_is_by_whole_names_and_case_insensitive_on_windows() -> None:
    assert WIN.inside(r"C:\Vault", r"C:\Vault")
    assert WIN.inside(r"c:\vault\note.md", r"C:\Vault")
    assert not WIN.inside(r"C:\Vault2\note.md", r"C:\Vault")  # a prefix, not a parent
    assert not WIN.inside(r"C:\Vau", r"C:\Vault")
    assert POSIX.inside("/vault/a", "/vault")
    assert not POSIX.inside("/Vault/a", "/vault")  # case-sensitive
    assert not POSIX.inside("/vault2", "/vault")


# -- PathPolicy --------------------------------------------------------------------------------


def _policy(*roots: RootView, protected: tuple[str, ...] = ()) -> PathPolicy:
    return PathPolicy(lambda: roots, protected=protected, flavour=WIN)


VAULT = RootView(r"C:\Vault", restricted=False)
PRIVATE_DIR = RootView(r"C:\Vault\Private", restricted=True)


def test_inside_a_private_root_is_allowed() -> None:
    assert _policy(VAULT).check(r"C:\Vault\note.md") == VAULT
    assert _policy(VAULT).check(r"C:\Vault") == VAULT


def test_no_roots_means_nothing_is_readable() -> None:  # deny by default
    assert _code(_policy().check, r"C:\Vault\note.md") == "outside_roots"


def test_outside_every_root_is_refused() -> None:  # S-02
    policy = _policy(VAULT)
    assert _code(policy.check, r"C:\Windows\win.ini") == "outside_roots"
    assert _code(policy.check, r"C:\Vault2\note.md") == "outside_roots"
    assert _code(policy.check, "C:\\") == "outside_roots"


def test_restricted_wins_over_private() -> None:  # S-14
    policy = _policy(VAULT, PRIVATE_DIR)
    assert _code(policy.check, r"C:\Vault\Private") == "restricted"
    assert _code(policy.check, r"c:\vault\private\diary.md") == "restricted"
    assert policy.check(r"C:\Vault\Privateer.md") == VAULT


def test_restricted_root_alone_allows_nothing() -> None:
    assert _code(_policy(PRIVATE_DIR).check, r"C:\Vault\Private\a.md") == "restricted"


def test_runtime_data_is_never_readable_even_inside_a_root() -> None:
    policy = _policy(RootView("C:\\", restricted=False), protected=(r"C:\Users\me\.syrion",))
    assert _code(policy.check, r"C:\Users\me\.syrion\syrion.db") == "runtime_data"
    assert _code(policy.check, r"C:\USERS\ME\.SYRION") == "runtime_data"


def test_the_closest_private_root_is_returned() -> None:
    inner = RootView(r"C:\Vault\Projects", restricted=False)
    assert _policy(VAULT, inner).check(r"C:\Vault\Projects\a.md") == inner


def test_roots_are_read_at_every_check() -> None:
    roots: list[RootView] = [VAULT]
    policy = PathPolicy(lambda: roots, flavour=WIN)
    policy.check(r"C:\Vault\note.md")
    roots.clear()
    assert _code(policy.check, r"C:\Vault\note.md") == "outside_roots"


def test_hidden_marks_restricted_roots_and_runtime_data_only() -> None:
    policy = _policy(VAULT, PRIVATE_DIR, protected=(r"C:\Vault\.syrion",))
    assert policy.hidden(r"C:\vault\PRIVATE")
    assert policy.hidden(r"C:\Vault\.syrion")
    assert not policy.hidden(r"C:\Vault\Projects")
    assert not policy.hidden(r"C:\Vault")


def test_lexical_check_runs_before_the_roots() -> None:
    def no_roots() -> list[RootView]:
        raise AssertionError("roots must not be read for a malformed path")

    policy = PathPolicy(no_roots, flavour=WIN)
    assert _code(policy.check, r"C:\Vault\..\x") == "invalid_path"
