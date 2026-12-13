# node-power-operator design

## Problem

Elastic worker nodes (initially Dell Wyse 3040 thin clients) should cost nothing when idle:
each draws ~4–5 W doing nothing, and a pool of eight is ~40 W of pure overhead. Kubernetes can't
solve this — the Cluster Autoscaler assumes nodes exist but are cordoned; nothing in-tree controls
physical power. The gap is a bridge between cluster capacity signals and a wall outlet, with
safety rails: cutting power on a running node corrupts eMMC, which is the one failure the Wyse
hardware cannot survive.

The strip is deliberately general: **mains outlets with relays**, not 5 V DC switching, so it can
manage any future node type (OptiPlex micros, a NAS, anything with a plug). **Decision (2026-12-13):
mains outlet strip over DC-side MOSFET switching** — generality beats the cost and safety
advantages of switching the 5 V rail, because the strip is a long-lived piece of infrastructure
and the nodes it manages are not.

## Shape

Three components, one brain:

- **The strip** — mains outlet strip, one relay + one AC current sensor + one fuse per outlet, one
  power-button channel per node, an ESP32 class MCU on its own always-on supply (never powered
  from an outlet it controls). Deliberately dumb: it executes commands and reports measurements,
  it makes no decisions.
- **The relay API** — firmware HTTP service on the MCU. Authenticated REST over the LAN:
  `GET /api/outlets` (relay state + RMS amps per outlet), `POST /api/outlets/{n}/relay`, and
  `POST /api/outlets/{n}/button` to pulse a node's power button. All safety logic lives in the
  operator, so the strip stays small and auditable.
- **The operator** — in-cluster controller with a `PowerNode` CRD mapping node → outlet + button
  channel. The only writer to the relay API. Runs pinned to the control-plane node (the Epyc box),
  never on a node it has authority over, and its network path to the strip never traverses a
  managed node.

The split mirrors `incident-operator`: hardware = hands, operator = judgment, and the two meet
over a narrow, authenticated interface.

## The strip (hardware)

Per outlet:

- **Relay**, SPST normally-open, mains rated. ⬜ planned: 10 A class (e.g. Omron G2RL / Songle
  SRD-05VDC-SL-C class) — verify contact rating against the actual strip load before ordering.
- **AC current sensing** per outlet — hall-effect (ACS712-20A class) sampled in firmware for RMS.
  This is the shutdown-verification channel; without it, "node is off" is indistinguishable from
  "node is wedged".
- **Fuse per outlet**, plus a main inlet fuse.
- **Fail-safe restore: every outlet defaults ON at MCU boot.** A strip crash or firmware flash
  must not power-cycle the cluster. Relay state is restored to ON, not to last-known state.

Per node, a **power-button channel**: an optocoupler + N-channel MOSFET that shorts the node's
front-panel `PWR_BTN`↔`GND` pins for ~200 ms, simulating a button press. The channel includes a
**pass-through 2-pin header**: the pigtail plugs onto the motherboard's front-panel pins and
exposes a second header so the case power button stays wired in parallel — both the case button
and the operator can press power, neither disables the other. The optocoupler keeps the node's
standby rail isolated from strip logic ground. The per-node button line travels as a pair in the
same loom as that node's mains cord, so each node is one cable bundle to the strip.

⬜ All component values are planned, not verified. Confirm against real hardware before building:
relay contact rating, sensor part and range, button-pulse width (100–300 ms), and the standby
current threshold that distinguishes "off" from "on" per node type.

## Relay API

- `GET /api/outlets` → `[{n, relay: "on"|"off", amps, watts}]`
- `POST /api/outlets/{n}/relay` `{state: "on"|"off"}` — idempotent
- `POST /api/outlets/{n}/button` `{ms: 200}`
- Bearer-token auth, LAN-only listener, no logic beyond input validation. Commands are
  idempotent so a retry after a timeout is always safe.

## The operator

CRD `PowerNode`: `spec` = node name, outlet index, button channel, `minOn`/`minOff` flap guards;
`status` = `powered: on|off|pending`, last measured amps, timestamps. Only nodes labeled
`power.d/managed=true` are ever candidates — control-plane and other critical nodes are excluded
structurally, and the operator refuses to act on nodes without a `PowerNode` mapping.

**Scale-down** (capacity underused for `idle_minutes`, or manual request):

1. Pick victim: managed, powered, oldest joined, no local-path data worth draining cost.
2. Cordon, drain with a grace timeout — **abort** if drain doesn't complete.
3. Pulse the power button → ACPI graceful shutdown (`HandlePowerKey=poweroff`, the systemd
   default; no SSH credentials needed). Nodes whose OS ignores the button are aborted by
   verification, not force-cut.
4. Wait for node `NotReady`, then poll the strip until that outlet reads below the off
   threshold. **This is the only authority**: current drop confirms off, NotReady alone does not.
5. Open the relay, mark `powered=off`. On any timeout or verification failure: abort, alert
   (Alertmanager → incident-operator), never hard-cut. A hung node that gets force-killed is how
   eMMC dies; a hung node that stays on is merely an alert.

**Scale-up** (unschedulable pods pending > `pending_minutes` whose unschedulability is node
capacity, not missing taints/GPU):

1. Pick a powered-off node whose CPU/RAM class matches the pending pods.
2. Close the relay → the node boots itself (BIOS "restore on AC power loss = power on" — present
   on the Wyse 3040 ⬜ verify in BIOS before relying on it, required BIOS config on any future
   node type).
3. Wait for `Ready` (~90 s expected) → mark `powered=on`. Timeout → alert, optionally power back
   off.

**Flap protection**: per-node `minOn`/`minOff` windows, and at most one power operation in flight
cluster-wide. Boot cycles churn eMMC and the join/leave storm costs etcd more than the idle watts
saved, so hysteresis is a safety feature, not a tuning knob.

**RBAC**: nodes get/list/patch, pods/eviction, full PowerNode CRD, one secret (relay token). Not
cluster-admin. **Node identity**: static DHCP reservations so a booting node's identity is
deterministic before it is Ready; the outlet→node mapping is config, not discovery.

## Failure modes

| Failure | Response |
|---|---|
| Node wedged, button press doesn't shut it down | Verification timeout → abort + alert. Never force-cut. |
| Strip / relay API unreachable | All power actions halt (fail-closed for off). Cluster keeps running; alert fires. |
| Operator pod dies | Nothing changes — CRD is the source of truth, reconcile is stateless. |
| MCU reboot / firmware flash | Outlets default ON; operator resyncs state from current readings. |
| Relay state vs current draw disagrees (stuck relay, sensor drift) | Mismatch alert; operator distrusts and stops acting on that outlet. |
| Node boots but never rejoins | Ready timeout → alert, power back down. |
| Someone plugs a critical node into a managed outlet | Guard is the `managed` label + PowerNode mapping; unlabeled nodes are never touched. |

## Wyse 3040 node profile

Agents only — never the control plane (etcd would murder the eMMC's random IO, and 2 GB RAM
leaves nothing after a control plane). Talos Linux (immutable, logs to RAM, ~1 GB image) or
Alpine + k3s. 2 GB RAM is the workload ceiling (~1.5 GB usable per node after kubelet), 8 GB
eMMC is adequate if boot churn is bounded by the flap guards. AES-NI present, so TLS and disk
crypto are not bottlenecks. This hardware is chosen for fun-per-dollar and elasticity, not
capacity — one OptiPlex micro out-computes eight of them.

## Phases

1. **Strip build + firmware + relay API** — bench-tested with lamps, current-sense verified.
2. **Scale-down on manual trigger** — one managed sacrificial node; drain, button, verify, relay.
3. **Scale-up on trigger** — BIOS auto-boot verified, Ready wait, mapping table.
4. **Full capacity-driven autoscaling** — idle/pending signals, flap guards, alerting integration
   with the existing cluster-alerts stack.
