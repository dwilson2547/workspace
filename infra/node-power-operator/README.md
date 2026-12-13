---
tier: project
domains: [embedded]
---

# node-power-operator

Physically powers cluster nodes off when the cluster doesn't need them and boots them back on when
load ramps up. A CZH-Labs D-1585TL-class relay outlet module (DIN-rail, Normally-ON variant) is
driven by a custom low-voltage interface board — per-node power-button channels with pass-through
headers, and per-node power-sense inputs (front-panel LED tap, or a USB VBUS tap for nodes without
headers) — behind a dumb authenticated relay API; an in-cluster operator owns the smarts: it
cordons, drains, ACPI-shuts-down, verifies the node's own power-sense reads off, and only then
opens the relay. The operator also watches the lab's UPSes via NUT and runs a tiered
graceful-shutdown ladder as batteries drain, using relay state to decide which nodes self-recover
when mains returns. Design: [`docs/design.md`](docs/design.md).

Initial motivation: a pool of cheap Dell Wyse thin clients (~$33–40 each on eBay — 5010 with
4 GB/16 GB, or 3040 with 2 GB/8 GB) as elastic agent-only worker nodes in front of the vmk8
control plane. The strip is mains-based rather than 5 V DC so any future node type can be
managed the same way.

**Status: design phase (2026-12-13). No hardware or code yet.**

Plain folder until implementation starts; promote to a submodule with its own remote when the
strip build begins.
