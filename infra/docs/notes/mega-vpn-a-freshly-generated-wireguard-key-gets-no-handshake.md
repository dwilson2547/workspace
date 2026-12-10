---
title: MEGA VPN: a freshly generated WireGuard key gets no handshake reply for 10-30 min
date: 2026-12-10
tags: vpn,mega,wireguard,gotcha
---

Observed 2026-12-10 with two keys from the MEGA web app (Settings > VPN > Generate VPN credentials). Each is a standard wg-quick file: Endpoint vpnusNNNNN.vpn.mega.nz:51820, in-tunnel DNS 10.0.0.1, and the exit IP is the endpoint's own IPv4, so one config = one fixed exit IP. For the first 1-11 min after generation, every handshake from the LAN went unanswered (wg show: N B sent, 0 B received), which looks exactly like a network block. The MEGA phone app on home Wi-Fi failed the same way, and its diagnostic flagged IPv6, which is a red herring: the home WAN simply has no IPv6. With nothing changed on the network, both keys handshaked from the same LAN by 24-27 min. No test ran between 11 and 27 min, so activation delay is the likely cause, not a proven one. Before debugging the network path for a new MEGA key, wait 30 min and retest; to rule MEGA in or out, try the same key from a non-home exit (e.g. a pod sharing a netns with the NordVPN proxy image).
