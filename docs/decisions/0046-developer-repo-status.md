# ADR-0046: The Developer agent's repo status, a read-only look at the owner's repositories

**Status:** Accepted · **Date:** 2026-12-04 · **Builds on:** ADR-0029, ADR-0036, ADR-0040

## Context
The owner keeps several repositories in one projects folder and works on them from more than one
branch and worktree. Unfinished work is easy to forget: changed files never committed, commits
never pushed, a stash, a worktree left behind, or a branch other than `main` still checked out.
The roadmap's Developer agent should notice these without becoming a way to run git commands, read
code or reach the network. Each project already has one note in `03_Projects` with a `repo:` line
(ADR-0029, ADR-0040), so that list says which repositories are the owner's.

## Decision
1. **A Developer agent with one tool.** `developer.repo_status` is R0, reversible, `local_only` and
   takes no parameters: the page can't name a folder, a repository or a git command. The agent is
   allowed only this tool (S-08). The tool checks at proposal and again at run that a projects
   folder is set, that the Code projects and vault sources are on and that the projects folder is
   the one the card named.
2. **The list comes from the vault.** It reads the title and `repo:` line of up to 20 open notes
   in `03_Projects` (FINISHED notes and RESTRICTED notes are skipped) and counts the notes with no
   `repo:` line. Each `repo:` line is resolved inside the projects folder exactly as the project
   note refresh does (no links or junctions, no folder outside it, the repository's top folder
   only); a refusal is shown on that one repository.
3. **git only reads, offline.** For each repository, through the same safe runner as ADR-0040
   (`GIT_OPTIONAL_LOCKS=0`, no hooks, no fsmonitor, `protocol.allow=never`, no console window, a
   timeout): `status --porcelain=v2 --branch -z --no-renames --ignore-submodules=all`, the last
   commit's day, the stash count and the worktree list. It never fetches, so ahead and behind are
   as of the owner's last fetch, and it never writes the index (tested: the index file's bytes and
   time are unchanged).
4. **Only counts and the branch are kept.** The result is the branch, whether it is detached or
   other than the default branch (`origin/HEAD`, else `main` or `master`), whether it has an
   upstream, commits ahead and behind, and counts of changed, conflicted and untracked files,
   stashes and extra worktrees, with the last commit's day. File names, file contents and stash
   messages are counted by git and never kept. A branch name that looks like a key is shown as
   `(hidden)`. No model reads any of it.
5. **Needs a look** means changed or untracked files, commits ahead, commits never pushed (no
   upstream), another branch, a stash or an extra worktree. Being behind alone does not count: it
   only means a fetch brought new commits.
6. **A Developer page, on the PC only.** It has one Check repositories button that proposes the
   card on a WebSocket (session and Origin checked, frames of at most 256 characters), then lists
   the repositories with the ones not checked and the ones needing a look first. The relay never
   forwards the route; a phone sees only the brief.
7. **Kept for the day, in memory.** The agent keeps the last check until local midnight. The page
   shows it when opened again; nothing is written to disk.
8. **In the brief, under its own switch.** A Repos switch in Settings, Morning brief (passkey, 90
   days, needs the Code projects source) adds "Repos needing attention": the names and counts of up
   to 10 repositories that need a look, never a branch or file name. Like the Websites section it
   is read again on every open, so a check made after the morning shows. Before the day's check it
   says so and links to the Developer page.

## Consequences
- The owner sees unfinished work across every repository in one place, with no command typed and
  nothing changed.
- `git status` may run the clean filters the owner's own git config sets (for example Git LFS) to
  compare files. Those are the owner's programs, run as they would run for any `git status`;
  hooks and fsmonitor are still off.
- A repository not named by a project note is not checked. Pull request and CI state, which need
  GitHub, are left for later.
