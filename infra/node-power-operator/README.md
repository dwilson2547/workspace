---
tier: project
domains: [embedded]
---

# node-power-operator

Physically powers cluster nodes off when the cluster doesn't need them and boots them back on when
load ramps up. A mains outlet strip with per-outlet relays and current sensing (plus per-node
power-button channels) is driven by a dumb authenticated relay API; an in-cluster operator owns the
smarts — it cordons, drains, ACPI-shuts-down, verifies the outlet's current has actually dropped,
and only then opens the relay. Design: [`docs/design.md`](docs/design.md).

Initial motivation: a pool of Dell Wyse 3040 thin clients (~$40 each, 2 GB RAM, 8 GB eMMC) as
elastic agent-only worker nodes in front of the vmk8 control plane. The strip is mains-based
rather than 5 V DC so any future node type can be managed the same way.

**Status: design phase (2026-12-13). No hardware or code yet.**

Plain folder until implementation starts; promote to a submodule with its own remote when the
strip build begins.
