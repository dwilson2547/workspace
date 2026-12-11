---
title: Agent-created files at 0600 break non-root container images
date: 2026-12-11
tags: docker,permissions,file-modes
---

Files created by an agent session can land at mode 0600 while the repo's files are 0644. docker COPY preserves the source mode, so inside an image that ends with USER <non-root> the file is root-owned and unreadable - seen as a pod CrashLoopBackOff with PermissionError on import. Git cannot catch this: it only tracks the executable bit, so the mode change never appears in status or diffs, and local tests plus the docker build both pass (they run as the owner/root). After creating files in a repo that gets docker-built and run as a non-root user, chmod 644 them before building.
