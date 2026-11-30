# Workspace

Superrepo holding the bulk of my code, grouped by domain. This file is read up the directory tree,
so it applies even when you're working deep inside a submodule.

## Wrong-chat check

Before acting on a request that's sharply discontinuous with what this channel has been about — a
different project/domain than the working directory, or one that assumes prior state this session
has no trace of ("the bug we discussed", "continue where we left off") — pause, say
"⚠️ wrong chat? this looks like <X>" in one line, and wait for confirmation before doing anything.
Don't absorb a hard left-field drop and pivot seamlessly; let me redirect it first.

Do NOT flag: meta/workflow requests (commit, status, push), legitimate cross-cutting work, or a new
task I've clearly started on purpose.

## Operating rules

This workspace has a **closed structure and knowledge convention**. Follow the
**`workspace-conventions` skill**, which is the behavioral layer over the full spec in
[`CONVENTIONS.md`](./CONVENTIONS.md). If the skill isn't loaded, read `CONVENTIONS.md` directly.

The essentials (full detail in `CONVENTIONS.md`):

- **Placement** — one domain per project by *purpose* (closed taxonomy, §4); `kebab-case`;
  submodule if it stands up on its own, else a plain folder (§2); domain folders are never
  submodules; nest submodules only for a composite system you run (§1/§1a); no `projects/` folder —
  scale is a `tier:` README marker (§4a); cross-cutting projects get one home + secondary-domain
  tags (§4b).
- **Knowledge** — three scopes, all repo-local markdown: `docs/` for the workspace and the machines
  it runs on, `<domain>/docs/` for cross-project guidance in a domain, `<project>/docs/` for
  project-specific work. **There is no knowledge service** — `ai-notes-server`, `context-store`,
  `tool-docs`, `todo-store` and `workman` were tried and abandoned; do not reintroduce one. Obsidian
  as a knowledge tier is retired. Notes are written for *agents*, not human reading: atomic, and
  carrying `source:` when they distil a longer doc. Write with `meta/bin/wsnote` (enforces scope),
  read with `meta/SKILLS/doc-indexer` (`search` semantic, `find` literal, across every scope). Save at most
  one note per task, gated on "would this change how a future similar task is approached?" (§5).
- **Commits** — commit early, often, and broken; a commit is a checkpoint, not a certificate that
  something works. Messages record the *why*. Push freely. Committing and pushing here needs no
  per-request approval; history rewriting and branch deletion still do. **This is a superrepo:**
  a commit inside a submodule is not finished until the superrepo records it. Straight after
  pushing the submodule, from the workspace root:
  `git add <path> && git commit -m "Submodule bump: <project> <what changed>" && git push`.
  Bump only the submodules you committed in; another session's unbumped pointer is theirs.
  **The only gate is secrets and credentials** — scan the diff, and if something is found, stop and unstage rather than
  planning to fix it in the next commit (§9).
- **Helm/Argo** — self-deploying project → `<project>/helm/<project>/`; shared/cluster-wide →
  `infra/cluster-config/` (§6).
- **Look it up first: `doc-indexer`** — one local index over every markdown file in the workspace,
  submodules included; the single point of access to what has already been decided, solved or
  recorded. Use it before non-trivial work, and **always before deleting, rewriting or
  contradicting something on the strength of a doc**:
  ```bash
  doc-indexer index <workspace root>    # ~1s; nothing else keeps the index current
  doc-indexer search "<the idea>"       # semantic: symptoms, concepts, "how do we…"
  doc-indexer find "<exact name>"       # literal: signal names, error strings, config keys
  ```
  Reach for it instead of crawling folders with `ls`/`find`/`grep` to locate a project, decision or
  gotcha. **After writing, editing or moving any markdown, run `doc-indexer index` before finishing
  the turn**: an un-indexed doc is invisible to the next session, and nothing else re-indexes.
  Every hit shows its last-changed date. When hits disagree, the newer one is usually the
  correction; read it in full. Files are often duplicated across submodules, so before editing one,
  find its other copies and work on the one the running system actually loads. (2026-11-25: an
  agent removed the Impala's working gear signal after auditing a stale fork of its DBC.)
- **Evidence in answers** — a claim about current state is backed by a tool call made this
  session, stated by the user, or labelled. A *hypothesis* is called one and comes with the
  evidence for it, the evidence against it, and the check that would settle it; run that check
  yourself whenever you can. Never ask the user to run a check you are able to run. Docs, memory
  and training are leads, not answers. For questions where a wrong answer is expensive, the
  stricter mode is `claude --agent zero-trust` (`meta/AGENTS/`).
- **Provenance** — every specific claim in a doc is *verified*, *planned*, or marked
  `⚠ unverified` (§10). Never fill an unknown with a plausible value from a "typical" setup, and
  never upgrade a claim's status without a measurement, a config dump, or the user's word. Do not
  configure against planned/⬜ rows without eyes on the hardware.

- **First run on a machine** — three things live in `.git/config` and `~/`, so they cannot be
  committed and may be missing on a fresh clone. Check, and install if absent:
  ```bash
  git config --get core.hooksPath   # expect <workspace>/meta/bin/githooks
  ./meta/bin/install-git-guards.sh          # if it is not that
  ls ~/.claude/skills/doc-indexer           # expect a symlink into meta/SKILLS
  ./meta/SKILLS/install_skill_symlinks.sh   # if missing
  ls ~/.claude/agents/zero-trust.md         # expect a symlink into meta/AGENTS
  ./meta/AGENTS/install_agent_symlinks.sh   # if missing
  ```
  Full detail and the hooksPath interaction: [`SUBMODULES.md`](./SUBMODULES.md). The session-start
  git sync needs no setup — it is committed and path-independent.

Migration is opportunistic, not big-bang — see `CONVENTIONS.md` §8 for deferred debt.
