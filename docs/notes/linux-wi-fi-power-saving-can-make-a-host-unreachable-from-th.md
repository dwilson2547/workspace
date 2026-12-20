---
title: Linux Wi-Fi power saving can make a host unreachable from the LAN; a udev rule to disable it must sort after 80-net-setup-link
date: 2026-12-20
tags: wifi,power-save,iw,udev,networkd,netplan,arp,ubuntu
domains: infra,tools
source: tools/point-cloud-visualizer/docs/wyse-5070-server-node.md
---

Verified 2026-12-20 on a Wyse 5070 (Ubuntu 24.04.5 Server, netplan + systemd-networkd + wpa_supplicant, Intel 9260 on iwlwifi), Wi-Fi as a backup to a wired link on the same subnet. Power save is on by default ('iw dev wlp2s0 get power_save'). With the cable down, the host's own traffic over Wi-Fi worked (gateway, DNS, HTTPS), but other LAN hosts could not reach it: a Windows box's ARP for the Wi-Fi address went unanswered ('No route to host'), and pings that did get through took 83-556 ms. With power save off, ARP was answered at once and pings took 1.4-4.5 ms. networkd has no power-save option (NetworkManager has wifi.powersave=2), so use a udev rule: ACTION=="add", SUBSYSTEM=="net", KERNEL=="wl*", RUN+="/usr/sbin/iw dev $name set power_save off". Name the file 81-*.rules or later: as 70-*.rules, $name was still wlan0 because 80-net-setup-link.rules does the rename, so iw failed with exit code 237. Check after a reboot with 'iw dev <if> get power_save' and journalctl -b -u systemd-udevd.
