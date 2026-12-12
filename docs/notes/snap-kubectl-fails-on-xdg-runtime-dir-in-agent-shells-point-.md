---
title: Snap kubectl fails on XDG_RUNTIME_DIR in agent shells: point it at a scratch dir
date: 2026-12-12
tags: kubectl,wsl,snap,argocd
---

On the WSL desktop, kubectl is the snap (/snap/bin/kubectl). From an agent's Bash tool on 2026-12-12 every call failed with: internal error, please report: running "kubectl" failed: cannot create XDG_RUNTIME_DIR folder "/run/user/1000": mkdir /run/user/1000: permission denied. Not a cluster or RBAC problem. Fix per command: export XDG_RUNTIME_DIR=<session scratch dir>/xdg; mkdir -p it; chmod 700 it; then kubectl works normally (used for an Argo hard refresh and rollout status). Don't hand the command to the user or conclude kubectl is unavailable.
