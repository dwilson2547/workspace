---
title: Freerouting 2.6.0 CLI stops with an NPE when its settings file has no profile.id
date: 2026-12-07
tags: freerouting,kicad,pcb,gotcha
---

Freerouting 2.6.0's CLI reads `profile.id` from `<user.home>/.config/freerouting/freerouting.json` with UUID.fromString at start-up (CliRunner.initializeCli). A settings file without one, such as a build script writing analytics-off settings into a fresh `-Duser.home`, makes it stop at once with a NullPointerException, before it reads the DSN. Write a random UUID as `profile.id` along with the other settings: with one there, the run goes ahead. A build that only works because an old `build/` folder holds an id from an earlier run fails on a fresh clone.
