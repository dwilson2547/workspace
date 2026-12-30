---
title: Laptop: Ethernet plugged in beside Wi-Fi on the same network gets no IPv4 routes
date: 2026-12-30
tags: laptop,network,networkmanager,ethernet
---

Verified 2026-12-30 on the laptop (NetworkManager 1.46.0, eno1 and wlo1 both on the same /24): the cable came up with a DHCP address but no IPv4 route, so all traffic stayed on Wi-Fi. NetworkManager's log said 'conflict detected for IP address <the cable's address> with host <a hardware address>', and that hardware address is the laptop's own wlo1: with arp_ignore=0 the Wi-Fi card answers ARP for the cable's address, and the address conflict check takes it for another host. Look for that log line first (journalctl -u NetworkManager | grep conflict) and compare the address with /sys/class/net/wlo1/address. ⚠ unverified fix (needs root, not applied): sysctl net.ipv4.conf.all.arp_ignore=1 and arp_announce=2, then nmcli connection up for the cable's profile; or turn Wi-Fi off while wired. An SMB mount made before the change keeps its Wi-Fi connection until remounted. That night's cable also linked at only 100 Mb/s (a broken pair, per the owner).
