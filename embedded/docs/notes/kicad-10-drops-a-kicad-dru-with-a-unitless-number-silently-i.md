---
title: KiCad 10 drops a .kicad_dru with a unitless number, silently in kicad-cli
date: 2026-12-06
tags: kicad,drc,gotcha
---

KiCad 10 requires units on every value in custom DRC rules. Write `(constraint clearance (min 0.1mm))`, not `(min 0.1)`. One unitless value makes KiCad discard the whole `.kicad_dru`.

`kicad-cli pcb drc` prints no error when this happens: DRC just runs on net-class rules alone. A rule that relaxes a limit then shows up as violations. A rule that tightens one (e.g. holding a pour back from an RF line) is silently not enforced, and DRC passes.

The error is only visible through pcbnew's Python `WriteDRCReport`, which prints `Init DRC engine: err <ERROR: Missing units for '5' (must be mm, in, mil, deg, fs, or ps) ...>`.

Check that the rules load: add a canary rule such as `(rule "canary" (constraint track_width (min 5mm)))`. If DRC doesn't flag every track, the rules file isn't loaded. Found 2026-12-06 on KiCad 10.0.3 (Windows build).
