---
title: Debian 13: commenting out swap in fstab is not enough, systemd-gpt-auto-generator turns a swap-typed GPT partition back on
date: 2026-12-18
tags: debian,systemd,swap,gpt,grub,emmc,wyse-3040
domains: infra,tools
source: tools/point-cloud-visualizer/docs/wyse-3040-capture-host.md
---

Verified 2026-12-18 on a Wyse 3040 (Debian 13.8, systemd 257, GRUB on UEFI, GPT eMMC). With the swap line commented out of /etc/fstab and swapoff -a run, the next reboot brought swap back on: the unit was /run/systemd/generator.late/dev-disk-by\x2ddiskseq-1\x2dpart3.swap, written by systemd-gpt-auto-generator. It enables any partition with the Linux swap type GUID on the disk the loader booted from, and it runs because Debian's GRUB sets the EFI variable LoaderDevicePartUUID. Fix used: add systemd.gpt_auto=0 to GRUB_CMDLINE_LINUX_DEFAULT in /etc/default/grub, then update-grub; after a reboot no swap units were active. This also disables auto-mounting of the ESP and root discovery, which is harmless when root= is on the command line and /boot/efi is in fstab (Debian's default). Alternatives not tried: setting the partition's GPT no-auto attribute (bit 63) or changing its type GUID. Check with: systemctl list-units --type swap; ls /sys/firmware/efi/efivars | grep LoaderDevicePartUUID.
