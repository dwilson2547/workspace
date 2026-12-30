# Workspace

Superrepo holding the bulk of my code, grouped by domain. This file is read up the directory tree,
so it applies even when you're working deep inside a submodule.

## Rule 1: scan for secrets, commit, push

The first rule of the workspace (✅ user, restated 2026-12-30). It is worked on from at least five machines and a phone,
with five or six agent sessions at a time in the same checkouts. Work that is not on the remote cannot be reached from
any other machine. Not pushing is the cardinal sin.

- **Every commit is pushed, straight away.** Scan the staged diff for secrets and credentials, commit, push: one step,
  every time. A commit without its push is not finished. "Push at the end" is not this rule.
- **Nothing of yours is left staged, modified or unpushed when a turn ends.** The index and the working tree are shared
  with every other session: what is left staged goes into the next session's commit, under that session's message.
- **Other sessions' work is theirs.** A change you did not make is another agent's work in progress: do not commit, bump
  or tidy it, and keep it out of your report. The report covers what you were asked about (✅ user 2026-12-30).
- **If the branch cannot take the commit, put it on a branch of its own and push that.** A diverged branch, a prod
  branch or someone else's work in the way is a reason for a branch, never for leaving work on one machine.
- **If you cannot commit or push at all, stop and ask the user how to resolve it, then and there.** It is the priority
  task and gets a message of its own, not a line in the report at the end of the work. Do not leave the change staged
  and carry on, and do not park it in a patch file. Known case: under `private/` the git hooks refuse commits and pushes
  from a Claude Code session (`meta/bin/githooks/private-guard`, no override).
- In a submodule the push is followed by the superrepo's pointer bump, pushed as well (Commits, below).

## No claim without evidence, no "done" before it is done

These two come straight after rule 1, in every session, not only `--agent zero-trust`.

**No claim without supporting evidence.** The evidence is a tool call made this session, or the user's word.
- Give it with the claim: what was run, on which data, what came back. "Works", "fixed" and "keeps up" without that are
  not to be written.
- Claim only what was tested. One replay of one recording says nothing about a live run or other recordings.
- Anything else is called a *hypothesis*, with the evidence for it, the evidence against it, and the check that would
  settle it. Run that check yourself whenever you can; never ask the user to run one you are able to run.
- Docs, memory, training and summaries of earlier context are leads, not evidence.
- A claim that turns out to be wrong is corrected in the next message, first thing, along with every doc that repeats it.

**Work is not done until all of what was asked for works.** A proof of concept is not done. Neither is code that is not
wired up, not deployed, or tested only against a stub or a replay when the request was about the real thing.
- Until then the word is "not done", and the report opens with what is missing or differs from the request.
- A stand-in for what was asked (two separate maps instead of one stitched map) is named as one in the first sentence.

The full method for evidence is in `meta/AGENTS/zero-trust.md`.

## The size of a change does not matter

**Pick the best solution, whatever it does to the code.** If it takes rewriting half the project, rewrite half the project.
A small diff has no value here, and neither does keeping code because it exists.
- "Smaller change", "less impact", "reuses what we have" and "minimal" are not reasons for an option, and are not to be
  listed as advantages. Compare options by the result: reliability, correctness, speed, upkeep.
- If the design is wrong, say so and propose the right one. Do not patch around it or add a layer on top.
- What a change replaces is removed in the same piece of work, not left next to it.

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
  something works. Messages record the *why*. Every commit is pushed straight away (rule 1).
  Committing and pushing here needs no per-request approval; history rewriting and branch deletion
  still do. **This is a superrepo:**
  a commit inside a submodule is not finished until the superrepo records it. Straight after
  pushing the submodule, from the workspace root:
  `git add <path> && git commit -m "Submodule bump: <project> <what changed>" && git push`.
  Bump only the submodules you committed in; another session's unbumped pointer is theirs.
  **The only gate is secrets and credentials** — scan the diff, and if something is found, stop and unstage rather than
  planning to fix it in the next commit (§9).
- **Portable, or it does not count** — a rule, process or fix for how work is done here goes into the
  repo (`CLAUDE.md`, `CONVENTIONS.md`, a committed hook or setting). An agent's own memory, `~/` and
  `.git/config` stay on one machine, so nothing may live only there (✅ user 2026-12-30). What cannot
  be committed is listed under "First run on a machine".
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
