---
title: Intel 9260 Wi-Fi in a Wyse 5070: probe fails with HW_REV=0xFFFFFFFF until pcie_port_pm=off
date: 2026-12-20
tags: wyse-5070,intel-9260,iwlwifi,pcie,runtime-pm,d3cold,wifi,ubuntu
domains: infra,tools
source: tools/point-cloud-visualizer/docs/wyse-5070-server-node.md
---

Verified 2026-12-20 on a Wyse 5070 (J4105, BIOS 1.26.0, Ubuntu 24.04.5, kernel 6.8.0-155) with an Intel 9260NGW in the M.2 key E slot. Bluetooth (USB) worked, but every boot (cold boots with the plug pulled included) logged 'pci 0000:02:00.0: not ready 1023ms after resume; giving up' then 'iwlwifi: HW_REV=0xFFFFFFFF, PCI issues?' and 'probe ... failed with error -5'. The card enumerates at boot, then its root port (00:14.1) runtime-suspends to D3cold before iwlwifi loads, and on wake the link never retrains (port Link Status 0x1812: training, DL inactive). Forcing the port's power/control=on, PCI remove/rescan, a link retrain and a secondary bus reset all failed to recover it without a reboot. Fix: add pcie_port_pm=off to GRUB_CMDLINE_LINUX_DEFAULT, update-grub, reboot; the card then binds to iwlwifi (firmware 46) and scans both bands. ASPM is not the cause: this BIOS declares it unsupported in the FADT. The same card cannot work at all in a Wyse 3040, whose slot is SDIO-only (see the 3040 note). Ubuntu Server ships without iw and wpasupplicant.
