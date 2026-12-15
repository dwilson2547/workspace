#!/usr/bin/env python3
"""Vibe notification hook (turn_completed): conservative triage-doc reminder.

Design contract with the user: NEVER force or nag — only when something was
ACTUALLY FIXED (a committed change whose message reads like fix work) and the
project's knowledge-capture convention was not followed (the commit touched no
docs, and no docs are sitting uncommitted) does this ping a Windows toast
(WSL interop). No output, no blocking; notification hooks are background and
their stdout is ignored.

Detection, per turn end:
  1. Candidate repos = the session cwd repo + its submodules (one level) that
     contain a docs/issues/ directory (the convention gate), where EITHER
       - `git submodule status` shows `+` (commits since the superrepo index), or
       - the superrepo HEAD moved and its ls-tree entry for that path moved too
         (the fix was already bumped this session).
  2. For each candidate, diff baseline..current commit range:
       - a commit "needs triage" if its message matches fix-work markers
         (fix, bug, regression, root cause, crash, corruption, deadlock, race,
         panic, leak, triage, resolve...) AND its diff touched no file under
         docs/ or a CHANGELOG;
       - if any commit needs triage AND `git status --porcelain -- docs` (and
         CHANGELOG) is clean, remind once per session.
  3. First invocation for a session only records the baseline (no reminder).

State: ~/.vibe/hook-state/triage-reminder/<session_id>.json (HEADs + submodule
tree SHAs), pruned after 7 days. Failures are silent (exit 0): a broken
reminder must never disturb a session.
"""

import json
import os
import pathlib
import re
import subprocess
import sys
import time

FIX_MARKERS = re.compile(
    r"(?i)\b(fix(es|ed)?|bug|regress(ion|ed)?|root[ -]?caused?|crash(es|ed|ing)?|"
    r"corrupt(ion|ed|ing)?|broken|breaks|deadlock|race condition|panic|npe|"
    r"leak(ed|ing)?|triage|resolv(e|es|ed)|workaround|incorrect|wrong result)\b"
)

STATE_ROOT = pathlib.Path.home() / ".vibe" / "hook-state" / "triage-reminder"
STATE_TTL_SECONDS = 7 * 24 * 3600
POWERSHELL = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"


def run(repo: str, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    return result.stdout if result.returncode == 0 else ""


def toast(title: str, body: str) -> None:
    """Windows toast via WSL interop; best effort."""
    if not os.path.exists(POWERSHELL):
        return
    ps = (
        "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, "
        "ContentType = WindowsRuntime] | Out-Null;"
        "$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent("
        "[Windows.UI.Notifications.ToastTemplateType]::ToastText02);"
        "$x = $t.GetElementsByTagName('text');"
        "[void]$x.Item(0).AppendChild($t.CreateTextNode('{title}'));"
        "[void]$x.Item(1).AppendChild($t.CreateTextNode('{body}'));"
        "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier("
        "'Windows PowerShell').Show([Windows.UI.Notifications.ToastNotification]::new($t))"
    ).format(title=title.replace("'", ""), body=body.replace("'", ""))
    try:
        subprocess.run(
            [POWERSHELL, "-NoProfile", "-Command", ps],
            capture_output=True,
            timeout=20,
            check=False,
        )
    except Exception:
        pass


def submodule_paths(repo: str) -> dict[str, str]:
    """name -> path from .gitmodules (empty when absent)."""
    out = run(repo, "config", "-f", ".gitmodules", "--get-regexp", r"submodule\..*\.path")
    paths: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split(" ", 1)
        if len(parts) == 2:
            paths[parts[0].rsplit(".", 1)[-1]] = parts[1].strip()
    return paths


def candidate_repos(cwd: str, prev_state: dict) -> dict[str, tuple[str, str]]:
    """Return {repo_path: (baseline_sha, current_sha)} for repos with new
    commits this session that carry the docs/issues convention."""
    candidates: dict[str, tuple[str, str]] = {}

    def qualifies(repo: str) -> bool:
        return os.path.isdir(os.path.join(repo, "docs", "issues"))

    # Worktree-state candidates: `+` in `git submodule status` means the
    # submodule HEAD is ahead of (or off) the SHA the superrepo records.
    status = run(cwd, "submodule", "status")
    for line in status.splitlines():
        if not line.startswith("+"):
            continue
        parts = line[1:].split()
        if len(parts) < 2:
            continue
        current, path = parts[0], parts[1]
        repo = os.path.join(cwd, path)
        if not qualifies(repo):
            continue
        index_sha = run(cwd, "rev-parse", f":{path}")
        candidates[repo] = (index_sha.strip(), current)

    # Already-bumped candidates: the superrepo HEAD moved during the session,
    # so compare its recorded submodule tree SHAs.
    head = run(cwd, "rev-parse", "HEAD").strip()
    if prev_state.get("root_head") and prev_state["root_head"] != head:
        old_tree = prev_state.get("submodule_trees", {})
        new_tree = {}
        ls = run(cwd, "ls-files", "-s")
        for line in ls.splitlines():
            parts = line.split()
            if len(parts) == 4 and parts[0] == "160000":
                new_tree[parts[3]] = parts[1]
        for path, new_sha in new_tree.items():
            old_sha = old_tree.get(path)
            if old_sha and old_sha != new_sha:
                repo = os.path.join(cwd, path)
                if qualifies(repo):
                    candidates[repo] = (old_sha, new_sha)

    return candidates


def needs_triage(repo: str, baseline: str, current: str) -> list[str]:
    """Commit subjects in baseline..current that read like fix work and
    touched no documentation."""
    log = run(repo, "log", "--format=%H%x00%s%x00%b%x01", f"{baseline}..{current}")
    offenders = []
    for record in log.split("\x01"):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split("\x00", 2)
        if len(parts) != 3:
            continue
        sha, subject, body = parts
        message = f"{subject}\n{body}"
        if not FIX_MARKERS.search(message):
            continue
        changed = run(repo, "diff", "--name-only", sha, f"{sha}^")
        if not changed:
            changed = run(repo, "show", "--name-only", "--format=", sha)
        if any(
            p.startswith("docs/") or p.startswith("CHANGELOG") or p.endswith("AGENTS.md") or p.endswith("CLAUDE.md")
            for p in changed.splitlines()
            if p
        ):
            continue  # the commit already carried its knowledge capture
        offenders.append(f"{sha[:8]} {subject}")
    return offenders


def docs_in_working_tree(repo: str) -> bool:
    status = run(repo, "status", "--porcelain", "--", "docs", "CHANGELOG.md")
    return bool(status.strip())


def main() -> None:
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    if payload.get("notification_type") != "turn_completed":
        return
    session = payload.get("session_id") or ""
    cwd = payload.get("cwd") or os.getcwd()
    if not session or not os.path.isdir(os.path.join(cwd, ".git")):
        return

    STATE_ROOT.mkdir(parents=True, exist_ok=True)
    # Prune stale state files.
    now = time.time()
    for f in STATE_ROOT.glob("*.json"):
        try:
            if now - f.stat().st_mtime > STATE_TTL_SECONDS:
                f.unlink()
        except OSError:
            pass

    state_file = STATE_ROOT / f"{session}.json"
    prev_state: dict = {}
    if state_file.exists():
        try:
            prev_state = json.loads(state_file.read_text())
        except Exception:
            prev_state = {}

    head = run(cwd, "rev-parse", "HEAD").strip()
    ls = run(cwd, "ls-files", "-s")
    trees = {}
    for line in ls.splitlines():
        parts = line.split()
        if len(parts) == 4 and parts[0] == "160000":
            trees[parts[3]] = parts[1]
    state_file.write_text(json.dumps({"root_head": head, "submodule_trees": trees}))

    if not prev_state:
        return  # first turn end of the session: baseline only

    flagged: dict[str, list[str]] = {}
    for repo, (baseline, current) in candidate_repos(cwd, prev_state).items():
        if not baseline or baseline == current:
            continue
        if docs_in_working_tree(repo):
            continue  # knowledge capture in progress: do not nag
        offenders = needs_triage(repo, baseline, current)
        if offenders and run(
            repo, "diff", "--name-only", baseline, current, "--", "docs/issues"
        ).strip():
            continue  # a later commit in the same range wrote the issue/triage doc
        if offenders:
            flagged[repo] = offenders

    if not flagged:
        return

    names = ", ".join(
        os.path.relpath(repo, cwd) if repo.startswith(cwd) else repo for repo in flagged
    )
    toast(
        "Vibe: triage doc missing?",
        f"Fix commits without docs in: {names}",
    )
    log = STATE_ROOT / "log"
    try:
        with log.open("a") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} session={session[:8]} flagged={names}\n")
            for repo, offenders in flagged.items():
                for o in offenders:
                    fh.write(f"  {repo}: {o}\n")
    except OSError:
        pass


if __name__ == "__main__":
    main()
    sys.exit(0)
