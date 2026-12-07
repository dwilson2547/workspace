#!/usr/bin/env python3
"""Keep a KiCad board folder in a repo and its copy in the Windows KiCad projects folder in step.

    kicad_sync.py status <board-dir>...           what would be copied, and any conflicts
    kicad_sync.py sync <board-dir>... [--dry-run] [--force]

A board folder declares two things in the frontmatter of its README.md:

    kicad-windows: <family>/<board>     its folder under the KiCad projects folder
    source: generator | kicad-gui       which copy is edited

generator: the repo builds the board (gen/), so design and fab files go repo -> Windows.
kicad-gui: the board is edited in KiCad on Windows, so they go Windows -> repo.
Markdown (*.md) always goes repo -> Windows: the docs live in the repo.

Nothing is written while KiCad has the project open (its *.lck files). A file is copied only when its destination hasn't changed since the last sync; otherwise it is
a conflict and nothing is written for it (--force overwrites). The first sync of a board has no
history, so every file that differs is a conflict: look, then --force. Nothing is ever deleted;
files that only one side has are listed. History is kept per machine in
~/.local/state/kicad-sync/.

KiCad projects folder: $KICAD_PROJECTS, else the only /mnt/c/Users/*/Documents/KiCad/projects.
Optional README key `sync-ignore: a.txt, test_*` adds file globs to skip.
"""

import fnmatch
import glob
import hashlib
import json
import os
import shutil
import sys

# KiCad's per-user state, locks, backups and scratch; generator sources and build output stay
# repo-only.
SKIP_DIRS = {".history", ".git", "build", "gen", "__pycache__", "gerbers", "gerbers_v1", "gerbers_v2"}
SKIP_DIR_GLOBS = ["*-backups", "gerbers_*"]
SKIP_FILES = ["*.kicad_prl", "*.lck", "~*", "_autosave-*", "#auto_saved_files#", "fp-info-cache",
              ".gitignore", "*.pyc"]
STATE_DIR = os.path.expanduser("~/.local/state/kicad-sync")


def die(msg):
    sys.exit(f"kicad_sync: {msg}")


def projects_root():
    root = os.environ.get("KICAD_PROJECTS")
    if root:
        return root
    found = glob.glob("/mnt/c/Users/*/Documents/KiCad/projects")
    if len(found) != 1:
        die(f"set KICAD_PROJECTS (found {len(found)} candidate KiCad projects folders)")
    return found[0]


class NotABoard(Exception):
    pass


def frontmatter(board):
    path = os.path.join(board, "README.md")
    lines = open(path, encoding="utf-8").read().splitlines() if os.path.exists(path) else []
    if not lines or lines[0].strip() != "---":
        raise NotABoard(board)
    meta = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    if "kicad-windows" not in meta:
        raise NotABoard(board)
    if "source" not in meta:
        die(f"{path}: frontmatter has kicad-windows but no source")
    if meta["source"] not in ("generator", "kicad-gui"):
        die(f"{path}: source must be generator or kicad-gui, not {meta['source']!r}")
    return meta


def skipped(rel, extra):
    parts = rel.split("/")
    for d in parts[:-1]:
        if d in SKIP_DIRS or any(fnmatch.fnmatch(d, g) for g in SKIP_DIR_GLOBS):
            return True
    return any(fnmatch.fnmatch(parts[-1], g) for g in SKIP_FILES + extra)


def files(top, extra):
    out = {}
    if not os.path.isdir(top):
        return out
    for dirpath, dirnames, filenames in os.walk(top):
        for f in filenames:
            rel = os.path.relpath(os.path.join(dirpath, f), top).replace(os.sep, "/")
            if not skipped(rel, extra):
                out[rel] = os.path.join(dirpath, f)
    return out


def md5(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def state_path(board):
    return os.path.join(STATE_DIR, os.path.abspath(board).strip("/").replace("/", "__") + ".json")


def plan(board):
    """Work out every file's action for one board: (meta, win_dir, actions, only_dst)."""
    meta = frontmatter(board)
    win = os.path.join(projects_root(), *meta["kicad-windows"].split("/"))
    extra = [g.strip() for g in meta.get("sync-ignore", "").split(",") if g.strip()]
    repo_files, win_files = files(board, extra), files(win, extra)
    state = json.load(open(state_path(board))) if os.path.exists(state_path(board)) else {}
    actions, only_dst = [], []
    for rel in sorted(set(repo_files) | set(win_files)):
        to_win = rel.endswith(".md") or meta["source"] == "generator"
        src, dst = (repo_files, win_files) if to_win else (win_files, repo_files)
        if rel not in src:
            only_dst.append((rel, "Windows" if to_win else "repo"))
            continue
        s = md5(src[rel])
        if rel not in dst:
            actions.append((rel, "new", to_win, s))
            continue
        d = md5(dst[rel])
        if s == d:
            actions.append((rel, "same", to_win, s))
        elif rel in state and d == state[rel]:
            actions.append((rel, "copy", to_win, s))
        elif rel in state and s == state[rel]:
            actions.append((rel, "conflict: changed only on the destination side", to_win, s))
        elif rel in state:
            actions.append((rel, "conflict: changed on both sides", to_win, s))
        else:
            actions.append((rel, "conflict: differs, and no sync history", to_win, s))
    return meta, win, actions, only_dst


def locks(board, win):
    """KiCad's lock files: the project is open, and may hold unsaved edits."""
    return sorted(glob.glob(os.path.join(win, "*.lck")) + glob.glob(os.path.join(board, "*.lck")))


def report(board, meta, win, actions, only_dst):
    arrow = "repo -> Windows" if meta["source"] == "generator" else "Windows -> repo"
    print(f"{board}  ({meta['source']}: design files {arrow}; .md repo -> Windows)")
    print(f"  Windows copy: {win}{'' if os.path.isdir(win) else '  (missing: sync creates it)'}")
    same = sum(1 for a in actions if a[1] == "same")
    for rel, what, to_win, _ in actions:
        if what != "same":
            print(f"  {what:48s} {'->' if to_win else '<-'} {rel}")
    for rel, side in only_dst:
        print(f"  {'only on the ' + side + ' side (kept)':48s}    {rel}")
    print(f"  {same} files already the same")
    for lock in locks(board, win):
        print(f"  KiCad has the project open: {lock}")


def sync(board, dry, force):
    meta, win, actions, only_dst = plan(board)
    report(board, meta, win, actions, only_dst)
    if locks(board, win) and not dry:
        print("  not synced: close the project in KiCad first (a stale lock file can be deleted)")
        return 1
    state = {}
    blocked = 0
    for rel, what, to_win, s in actions:
        if what == "same":
            state[rel] = s
            continue
        if what.startswith("conflict") and not force:
            blocked += 1
            continue
        src = os.path.join(board if to_win else win, *rel.split("/"))
        dst = os.path.join(win if to_win else board, *rel.split("/"))
        if not dry:
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        state[rel] = s
    if dry:
        print("  dry run: nothing written")
        return blocked
    old = json.load(open(state_path(board))) if os.path.exists(state_path(board)) else {}
    if blocked:   # keep the old history for the files left in conflict
        state = {**{k: v for k, v in old.items() if k not in state}, **state}
    os.makedirs(STATE_DIR, exist_ok=True)
    json.dump(state, open(state_path(board), "w"), indent=1, sort_keys=True)
    print(f"  {'synced' if not blocked else f'synced, except {blocked} conflicts (look, then --force)'}")
    return blocked


def main(argv):
    if len(argv) < 2 or argv[0] not in ("status", "sync"):
        sys.exit(__doc__)
    boards = [a.rstrip("/") for a in argv[1:] if not a.startswith("--")]
    flags = {a for a in argv[1:] if a.startswith("--")}
    if flags - {"--dry-run", "--force"}:
        die(f"unknown option {sorted(flags - {'--dry-run', '--force'})}")
    blocked = 0
    for board in boards:
        try:
            if argv[0] == "status":
                report(board, *plan(board))
            else:
                blocked += sync(board, "--dry-run" in flags, "--force" in flags)
        except NotABoard:
            print(f"{board}  (skipped: its README has no kicad-windows frontmatter)")
    return 1 if blocked else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
