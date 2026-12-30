# TODO

Workspace superrepo backlog (cross-cutting / repo-management items; project-specific work goes in
each project's own TODO.md).

## Unprioritized

- [ ] **Straighten out what is per machine and what travels with the repo** (✅ user 2026-12-30: work
  away from the main desktop means fixing things first; agent memory and per-machine hooks are close
  to worthless across five machines). Inventory taken on the laptop that day; no other machine checked.
  - *Travels (committed):* `CLAUDE.md`, `CONVENTIONS.md`, `AGENTS.md`, `.claude/settings.json`
    (SessionStart runs `meta/bin/wsgit-status`), `meta/bin/githooks/` (`pre-commit`, `commit-msg`,
    `prepare-commit-msg`, `pre-push`, `private-guard`), `.vibe/hooks.toml`, the skills in `meta/SKILLS`.
  - *Per machine:* `core.hooksPath` in each repo's `.git/config`; the skill and agent symlinks under
    `~/.claude`; `~/.claude/settings.json` (laptop: one PreToolUse hook, the rtk rewrite);
    `~/.claude/CLAUDE.md` (laptop: only the RTK include); `~/.gitconfig` (laptop: a global
    `core.hooksPath` holding one `prepare-commit-msg`); each agent's memory under
    `~/.claude/projects/` (laptop: 25 notes, not compared with the repo's docs or other machines).
  - *No hook pushes after a commit, and nothing checks at the end of a turn.* None in the repo or its
    history (`git log --all -S post-commit` is empty). The Stop hook that checked for unpushed work
    (`meta/bin/wsgit-stop-check`) was added 2026-09-06 and removed 2026-10-13 in `421dfc8`, a commit
    made on the desktop, because it listed other sessions' work after every turn. ⚠ unverified: the
    user recalls fixing it on the desktop rather than removing it. If a working one runs there, it
    is outside the repo (the desktop's own Claude settings) and has to be committed to travel.
  - *Open:* move workspace rules out of agent memories into the repo; whether session start should
    install the git guards on a fresh clone (today it only keeps them current where they are already
    installed); whether `wsgit-status` should also sync nested submodules (it handles the 105
    top-level ones); a Stop hook that checks only the session's own work (commit the desktop's if it
    exists, otherwise build one), or a post-commit push hook.
- [x] **Branch-tracking submodule sync** (done 2026-11-25) — `branch =` set for all 101 top-level
  submodules in `.gitmodules`; `meta/bin/wsgit-status` now attaches detached submodules to that
  branch and clones uninitialised ones at session start. Tested: `update = merge` and a
  `foreach` alias were not enough on git 2.43 — a fresh `update --init` still detaches, and
  `foreach` skips uninitialised submodules — so neither was added. Original plan: Configure every submodule with its tracking branch in
  `.gitmodules` (`branch = main` for most; a few use `dev`/`develop` — audit each) plus
  `update = merge`, so `git submodule update --remote` pulls latest into the local branch instead
  of detaching HEAD. Add a `git sync-subs` alias (`git submodule foreach 'git checkout <branch> &&
  git pull --ff-only'`) as the everyday sync path. Goal: submodules always sit on their branch at
  latest; superrepo gitlink drift stays ignorable background noise.
