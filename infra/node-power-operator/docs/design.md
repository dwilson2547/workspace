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

- **The strip** — mains outlets with one relay per outlet, plus per-node power-sense and
  power-button channels, an ESP32 class MCU on its own always-on supply (never powered from an
  outlet it controls). Deliberately dumb: it executes commands and reports sense lines, it makes
  no decisions.
- **The relay API** — firmware HTTP service on the MCU. Authenticated REST over the LAN:
  `GET /api/outlets` (relay state + node power-sense per channel), `POST /api/outlets/{n}/relay`, and
  `POST /api/outlets/{n}/button` to pulse a node's power button. All safety logic lives in the
  operator, so the strip stays small and auditable.
- **The operator** — in-cluster controller with a `PowerNode` CRD mapping node → outlet + button
  channel. The only writer to the relay API. Runs pinned to the control-plane node (the Epyc box),
  never on a node it has authority over, and its network path to the strip never traverses a
  managed node.

The split mirrors `incident-operator`: hardware = hands, operator = judgment, and the two meet
over a narrow, authenticated interface.

## Buy vs build (2026-12-13)

Three routes for the outlet part were assessed:

| Route | Verdict |
|---|---|
| **Full DIY mains strip** (relays, sensors, enclosure all custom) | Rejected. The only part it owns that a product doesn't is the current sensing, and mains wiring/creepage/enclosure liability is exactly the part worth not owning. |
| **COTS smart strip** (e.g. TP-Link Kasa P300 / HS300 class — per-outlet control, some with per-outlet energy metering, local API via python-kasa ⬜ verify per model) | Rejected as the safety-critical power path. No guarantee outlets come up ON after a strip crash/reboot (restore behavior is firmware's choice), firmware is opaque and updatable by the vendor, and no button/sense channels. Fine for lamps. |
| **Bare IoT relay outlet module** (CZH-Labs D-1585TL class: 8-channel, one 10 A relay per NEMA 5-15R receptacle, opto-isolated control inputs accepting ~3–48 VDC, DIN-rail or screw mount, orderable in Normally-ON / Normally-OFF variants; 8-channel ~$135 on Amazon ✅ listed 2026-12-13, exact control semantics ⬜ datasheet PDF not machine-readable — verify before ordering) | **Chosen.** Mains wiring stays inside a purpose-built product; our MCU drives the control inputs directly, so the fail-safe semantics are ours; DIN-rail mounting makes a clean 1U rack build. |

**Decision: D-1585TL-class bare relay module + a custom interface board.** The interface board is
the genuinely custom part — the part no product sells — and it contains no mains wiring at all.
Order the **Normally-ON** variant so outlets are live when the MCU is off or booting (⬜ verify the
variant's exact behavior against the datasheet; this replaces the earlier "relays default ON at
MCU boot" requirement, which assumed custom relays under our firmware control).

## The strip (hardware)

**Outlets**: CZH-Labs-class relay outlet modules, **modular — start with 12–16 outlets (two 8-channel
modules) and expand by bolting on more** (the modules come in 1/2/4/8-channel DIN-rail units). The
interface board's channel budget comes from **I2C GPIO expanders** (MCP23017-class: 16 lines per
expander, up to 8 per bus = 128 lines on one ESP32), not from the MCU's own pins — each node needs
3 lines (relay, button, sense), so roughly one expander per ~5 nodes, and the channel count is
never GPIO-bound. The board carries an **expansion/daisy-chain connector** (I2C bus + logic power)
so added outlet modules and extra expander boards are discovered at firmware boot. Beyond one
board — different racks, longer runs — the answer is **multiple strips, not one bigger strip**:
each interface board + outlet modules group is one logical strip that self-registers with the
operator, and the operator aggregates as many strips as arrive (the `PowerNode` spec references
`strip + outlet`, not a bare outlet index). No per-outlet current sensing at the outlet — shutdown
verification is node-side (below), which avoids any mains instrumentation. An optional single
whole-strip CT for aggregate sanity/monitoring remains a nice-to-have, not a requirement.

**Interface board** (low-voltage only), per node:

- **Power-button channel**: an optocoupler + N-channel MOSFET that shorts the node's front-panel
  `PWR_BTN`↔`GND` pins for ~200 ms, simulating a button press. Includes a **pass-through 2-pin
  header**: the pigtail plugs onto the motherboard's front-panel pins and exposes a second header
  so the case power button stays wired in parallel — both the case button and the operator can
  press power, neither disables the other. The optocoupler keeps the node's standby rail isolated
  from strip logic ground. The Wyse 3040 has no standard front-panel header ⬜ (verify: the power
  button may be soldered to the PCB — if so, wires go to the button pads directly).
- **Power-sense channel**: an opto-isolated digital input reading the node's power state directly,
  independent of mains draw. Two feed options, per node type:
  - **Power-LED header tap** — a 2-pin header with pass-through, same pattern as the button, for
    nodes with a front-panel LED header.
  - **USB VBUS tap** — for nodes without usable headers (likely the Wyse): take +5 V from a USB-A
    port through the optocoupler input. At ACPI soft-off most boards cut VBUS on standard ports
    (⬜ verify per node: always-on charging ports and wake-on-USB BIOS settings keep VBUS live at
    S5 and would defeat this — the check is "port dead after ACPI shutdown", tested on the actual
    node with its actual BIOS settings).

  Either feed gives a binary node-power answer that cannot be fooled by a low idle draw near a
  current threshold — a 4–5 W idle node is exactly the case where per-outlet current sensing is
  weakest. Sense lines travel in the same loom as that node's mains cord and button pair, so each
  node is one cable bundle to the strip.

⬜ All component values are planned, not verified. Confirm against real hardware before building:
D-1585TL control-input semantics for the Normally-ON variant, button-pulse width (100–300 ms), and
the USB VBUS-at-soft-off behavior of the Wyse 3040 with its BIOS settings.

## Relay API

- `GET /api/outlets` → `[{n, relay: "on"|"off", sense: "on"|"off"|null}]` (sense = the node-side
  power-sense input for the node on that channel, `null` if unconnected)
- `POST /api/outlets/{n}/relay` `{state: "on"|"off"}` — idempotent
- `POST /api/outlets/{n}/button` `{ms: 200}`
- Bearer-token auth, LAN-only listener, no logic beyond input validation. Commands are
  idempotent so a retry after a timeout is always safe.

## The operator

CRD `PowerNode`: `spec` = node name, strip + outlet, button channel, sense channel, UPS circuit,
CPU/RAM class, `minOn`/`minOff` flap guards; `status` = `powered: on|off|pending`, last sense
reading, timestamps. Only nodes
labeled `power.d/managed=true` are ever candidates — control-plane and other critical nodes are
excluded structurally, and the operator refuses to act on nodes without a `PowerNode` mapping.

**Scale-down** (capacity underused for `idle_minutes`, or manual request):

1. Pick victim: managed, powered, oldest joined, no local-path data worth draining cost.
2. Cordon, drain with a grace timeout — **abort** if drain doesn't complete.
3. Pulse the power button → ACPI graceful shutdown (`HandlePowerKey=poweroff`, the systemd
   default; no SSH credentials needed). Nodes whose OS ignores the button are aborted by
   verification, not force-cut.
4. Wait for node `NotReady`, then poll the strip until that channel's **power-sense input reads
   off** (and, if a whole-strip CT is fitted, strip amps dropped accordingly). **This is the only
   authority**: the node's own power state confirms off, NotReady alone does not.
5. Open the relay, mark `powered=off`. On any timeout or verification failure: abort, alert
   (Alertmanager → incident-operator), never hard-cut. A hung node that gets force-killed is how
   eMMC dies; a hung node that stays on is merely an alert.

**Scale-up** (unschedulable pods pending > `pending_minutes` whose unschedulability is node
capacity, not missing taints/GPU):

1. Pick a powered-off node whose CPU/RAM class matches the pending pods.
2. Close the relay → the node boots itself (BIOS "startup when power received" — ✅
   user-verified present in the Dell BIOS 2026-12-13; keep the per-model BIOS check in bring-up
   for any non-Dell node type).
3. Wait for `Ready` (~90 s expected) → mark `powered=on`. Timeout → alert, optionally power back
   off.

**Flap protection**: per-node `minOn`/`minOff` windows, and at most one power operation in flight
cluster-wide. Boot cycles churn eMMC and the join/leave storm costs etcd more than the idle watts
saved, so hysteresis is a safety feature, not a tuning knob.

**RBAC**: nodes get/list/patch, pods/eviction, full PowerNode CRD, one secret (relay token). Not
cluster-admin. **Node identity**: static DHCP reservations so a booting node's identity is
deterministic before it is Ready; the outlet→node mapping is config, not discovery.

## Power-loss response (UPS integration) — added 2026-12-13

The lab rides several UPSes: 1500 VA unit(s) on the core circuits (Epyc box, unraid archive, the
10 TB temp-storage box) and a handful of 600 VA units on everything else (⬜ confirm exact
circuit topology — which nodes share which UPS — at bring-up; the operator needs that mapping).
Today, extended outages rudely power off the cluster when nobody is home. The operator's mandate
extends from "save idle watts" to **"keep the outage boring"**: watch the UPSes via NUT
(Network UPS Tools) and run a tiered graceful-shutdown ladder as batteries drain — the same
drain→button→verify machinery as scale-down, applied under time pressure.

**Target hardware (2026-12-13): a Victron MultiPlus-II 24/3000/70-50 120 V** with an eventual AGM
bank, to run the whole lab. This consolidates the circuits under one authoritative telemetry
source and turns "which 600 VA unit is beeping" into one data feed. Integration paths, both
verified 2026-12-13: a GX device (Cerbo GX class) exposes **Modbus TCP** (port 502) and **MQTT**
locally — VE.Bus state (mains vs inverting), system SOC, and time-to-go — and NUT itself has a
**`ve-direct` driver** (VE.Direct serial at 19200 bps via Victron's USB cable). Preferred: GX
Modbus TCP as the primary feed (richest data, no cloud dependency; note MQTT needs a keepalive
publisher or it goes quiet after ~60 s). The operator therefore needs a **UPS-source
abstraction with two backends**: NUT (`upsd` endpoints) for the interim per-node USB UPSes, and
Victron GX (Modbus) for the MultiPlus circuit. ⬜ Verify exact Modbus registers (AC input state,
system SOC, time-to-go) against the GX register map at build time — not every register exists on
every unit.

**Known gap in the interim topology (2026-12-13):** the networking gear sits on a 600 VA unit
with **no monitoring connection** — the operator is blind to the network circuit, and the design
requires the strip MCU and core switch on a *monitored* circuit. Either move networking to a
monitored UPS (any always-on host near it with the UPS's USB, e.g. a Pi running `usbhid-ups`) or
accept the gap until the MultiPlus consolidation puts networking on its output. The four k8s
nodes are split across two other 600 VA units (⬜ confirm which nodes share which at bring-up).

**UPS registration — per-node agents, not central USB probing.** USB is a physical host bus: a
central service cannot enumerate another machine's USB ports over the network, so a UPS plugged
into a node is only visible from that node. The k8s-idiomatic answer is a **UPS agent**: a
per-node pod (DaemonSet with USB device access via udev-based tagging or a device plugin) or
host service that (1) detects the UPS on the node's USB bus, (2) runs the NUT driver + `upsd`
for it locally, and (3) **self-registers** — writes a `PowerUPS` CRD object (endpoint, driver, hosting node, and an explicit
`members` list of what the circuit powers) and/or labels its node `power.d/ups=<name>`. The
operator watches the CRD instead of holding a static endpoint list. Circuit mapping defaults to
the obvious heuristic — the UPS plugged into node X's USB usually powers X — but **hosting node ≠
circuit membership**: the networking UPS is hosted on another node and marked with the network
gear as its members. The explicit `members` list is authoritative; the heuristic is only the
registration default. A `nut-scanner` LAN sweep for
`upsd` (port 3493) exists as a discovery fallback, but it can't attribute a circuit to a node
without the agent's declaration, so agents are the primary mechanism. Registration doubles as
coverage monitoring: a managed node whose agent reports no UPS is a blind spot and raises an
alert.

**NUT topology.** Each USB UPS gets a NUT driver + `upsd` on the node it powers (see UPS
registration above — agents run this in-process and self-register). `PowerNode.spec.ups` maps
every node to its circuit. NUT exposes `ups.status`
(`OL`/`OB`/`LB`), `battery.charge`, and `battery.runtime` (estimated minutes at present load) —
**the ladder keys on `battery.runtime`, not on charge percentage**, because runtime reflects
actual load. As a backstop, nodes also run local `upsmon` slaves against their circuit's `upsd`:
if the operator itself is dead, low-battery still shuts each host down the traditional way. The
operator is the coordinated response; local upsmon is the safety net underneath it.

**Outage detection.** Utility failure is confirmed when ≥ 2 UPSes report `OB`, or one holds `OB`
> 30 s (⬜ tune) — a single flapping unit is noise, several going on battery together is an
outage. Hysteresis on return too: `OL` held > N min before the ladder stands down.

**The tier ladder** (thresholds tunable per circuit; defaults):

| Trigger (min runtime left) | Action |
|---|---|
| < 30 | Drain + button-off all elastic worker nodes. They're on the 600 VA units, so this immediately stretches everyone else's runtime. |
| < 15 | Tier-2 service nodes (label `power.d/tier=2`). |
| < 8 | Storage is **already self-managing**: the unraid archive and the TrueNAS boxes run their built-in `upsmon`, configured to shut down at 30 min remaining on their own circuits ✅ (user-confirmed 2026-12-13). The operator does not duplicate or override that — its added value is *ordering*: ensure all compute that writes to them (and every workload with a mount into them) is drained and off **before** the storage box's own threshold fires, so the archive never goes down under active writers. |
| LB on any critical circuit | The operator stops issuing commands; the Epyc host's local `upsmon` shuts it down. **The relay is never used on tier-0 / control-plane circuits.** |

**Recovery semantics — the rule that makes restore automatic where it should be.** An emergency
shutdown chooses what happens to the relay per tier: **open the relay** for elastic/low tiers
(the node stays off when mains returns and comes back later via the normal scale-up path), but
**button-shutdown with the relay left closed** for services that should self-recover — with the
relay closed and "startup when power received" enabled, mains returning *is* the wake-up call,
and the node boots unattended. Restore after an outage needs nobody home.

**During an outage the operator must keep its own tools alive**: the strip MCU, the core network
switch, the NUT hosts, and the operator's host must all sit on UPS circuits. The MCU design rule
extends: never powered from an outlet it controls, and always on the core circuit.

## Failure modes

| Failure | Response |
|---|---|
| Node wedged, button press doesn't shut it down | Verification timeout → abort + alert. Never force-cut. |
| Sense channel lies (USB port stays powered at soft-off due to always-on/charge BIOS setting) | Discovered at node bring-up testing, not in production: add to the per-node bring-up checklist; if unfixable, that node type uses the LED-header feed instead. |
| Sense channel disconnected/floating | Operator treats the node as unverifiable and refuses to power it down — no sense line, no relay-off. |
| Strip / relay API unreachable | All power actions halt (fail-closed for off). Cluster keeps running; alert fires. |
| Operator pod dies | Nothing changes — CRD is the source of truth, reconcile is stateless. |
| MCU reboot / firmware flash | Normally-ON relay module keeps outlets live; operator resyncs from sense readings. |
| Node boots but never rejoins | Ready timeout → alert, power back down. |
| UPS flaps OB (utility blip) | Outage confirmation requires ≥2 UPSes or a held OB window; ladder stands down on sustained OL. |
| Managed node's UPS agent reports no UPS (unplugged cable, moved unit) | Coverage alert — blind spot on that node's circuit; ladder refuses to rely on its runtime data. |
| NUT server unreachable during an outage | Operator freezes coordinated actions + alerts; local `upsmon` slaves remain the per-host backstop. |
| UPS lies about runtime (aged batteries) | Runtime estimates are advisory; `LB` from the UPS itself is authoritative for the final step. Periodic self-tests via NUT. |
| Someone plugs a critical node into a managed outlet | Guard is the `managed` label + PowerNode mapping; unlabeled nodes are never touched. |

## Thin-client node profile

Agents only — never the control plane (etcd would murder the eMMC's random IO, and the RAM
ceiling leaves nothing after a control plane). The pool may be heterogeneous; `PowerNode` specs
already carry a CPU/RAM class so scale-up can pick a node that fits the pending pods. Candidate
hardware (verified against Dell spec pages and listings 2026-12-13):

| | Wyse 3040 | Wyse 5010 (Dx0D) | Wyse 5070 |
|---|---|---|---|
| CPU | Atom x5-Z8350, 4C/4T 1.44–1.92 GHz (2016, AES-NI ✅) | AMD G-T48E, 2C/2T 1.4 GHz Bobcat (2012, 18 W TDP, **no AES-NI** ✅) | Celeron J4105 / Pentium J5005, 4C/4T 1.5 GHz base, 2.5–2.8 GHz burst (Gemini Lake, 10 W TDP, AES-NI ✅) |
| RAM | 2 GB soldered, non-upgradeable | 4 GB DDR3 | DDR4 SODIMM, expandable (ships 8 GB 2x4 GB; slot count per chassis ⬜ verify) |
| Storage | 8 GB eMMC | 16 GB flash | M.2 SATA, upgradeable |
| Power | 5 V brick, ~4–5 W idle | 65 W-class brick, idle ⬜ verify | idle ⬜ verify (Gemini Lake idles low) |
| Street price (eBay) | ~$40 | ~$33/unit (lots of 5 at $165) | ~$50–70 ✅ (multiple listings; $70 with 8 GB RAM + 32 GB SSD) |

**RAM is the binding constraint, so the 5010 is the better agent node** despite the older CPU:
≈3 GB usable per node vs ≈1.5 GB doubles what each elastic node can actually run, and 16 GB flash
makes the OS footprint a non-concern. The 3040's Atom is faster, newer, and has AES-NI — it wins
only for CPU-bound workloads, which is not what an elastic overflow pool is for. On 5010s skip
disk encryption (no AES-NI); TLS overhead is tolerable at homelab scale.

The **Wyse 5020** (quad-core G-Series SoC 1.5 GHz, same 4 GB / 16–32 GB class, per Dell's
5000-series page) is the middle option — the 5010's RAM/storage with twice the cores. ⬜ verify
AES-NI and idle draw before preferring it.

**Confirmed choice (2026-12-13): the 5070 at the $50–70 range is the pool node**, the $70 / 8 GB /
32 GB configuration in particular. Fastest of the three, AES-NI, and the only one where RAM and
storage are upgrades rather than ceilings. The 5010 remains the cheapest bulk option; the 3040
is dominated.

**Bring-up strategy (2026-12-13): prove the concept on spare desktops first; no Dell purchases
until it works.** The pool already supports heterogeneous nodes, and desktops are a *better*
proving ground than thin clients: they have real front-panel headers, so the button channels and
LED-header sense feeds — the interface board's primary interfaces — get exercised directly
instead of the USB-tap workaround. Their idle draw (tens of watts vs ~5) makes the savings
immediately visible, and the same verification discipline applies — a desktop with spinning
disks is exactly what "never force-cut" was written for. AC-recovery-on-power (BIOS auto-start)
is standard on Dell desktops too ✅ (user-confirmed for the on-hand machines, 2026-12-13).

BIOS "startup when power received" — ✅ user-verified present in the Dell BIOS (2026-12-13).
Per-model BIOS check stays in the bring-up checklist anyway, since the pool may mix node types.

OS image unchanged: Talos Linux (immutable, logs to RAM, ~1 GB image) or Alpine + k3s. Boot churn
bounded by the flap guards. This hardware is chosen for fun-per-dollar and elasticity, not
capacity — one OptiPlex micro still out-computes five of them.

## Phases

1. **Outlet module + interface board + firmware + relay API** — bench-tested with lamps and one
   sacrificial PC; bring-up checklist per node: BIOS "restore on AC power = on", power button
   response, sense feed verified dead at ACPI soft-off.
2. **Scale-down on manual trigger** — one managed sacrificial node (a spare desktop; no Dell
   purchases yet); drain, button, verify, relay.
3. **Scale-up on trigger** — BIOS auto-boot verified on the desktops, Ready wait, mapping table.
4. **Full capacity-driven autoscaling** — idle/pending signals, flap guards, alerting integration
   with the existing cluster-alerts stack; only then consider Wyse purchases to fill the pool.
5. **UPS integration** — NUT registration, circuit mapping, tier ladder, local-upsmon backstop;
   verified with a controlled pull-the-plug drill while watching the ladder fire in order.
