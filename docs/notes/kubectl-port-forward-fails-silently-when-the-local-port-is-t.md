---
title: kubectl port-forward fails silently when the local port is taken
date: 2026-12-10
tags: kubectl,port-forward,testing,gotcha
---

kubectl port-forward exits with 'address already in use' if another process holds the local port; with its output sent to /dev/null nothing says so, and a test against 127.0.0.1:<port> then talks to whatever holds it. 2026-12-10: a permit test 'against dev request-auth' reached a leftover local scratch server (built-in 5 s default instead of dev's 1 s), which looked like a regression in the new image. Before a port-forward test: send its output to a file and check for 'Forwarding from', or check 'ss -ltnp | grep :<port>' first; and stop local test servers you started (by pid) when done with them.
