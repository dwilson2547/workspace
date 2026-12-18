---
title: Dell Wyse 3040: Debian 13 installs cleanly; the BIOS flash and dw_dmac blacklist were not needed
date: 2026-12-17
tags: wyse-3040,thin-client,debian,uefi,bios,hardware
domains: infra,tools
---

Verified 2026-12-17 on one unit (16 GB eMMC, BIOS 1.2.5, Debian 13.8 amd64 netinst, kernel 6.12.122+deb13-amd64). Hardware notes for anyone using these thin clients (point-cloud-visualizer rig, node-power-operator pool).

**The shutdown-hang fix was not needed.** The blacklist that circulates for this model (blacklist dw_dmac_core; install dw_dmac /bin/true; install dw_dmac_core /bin/true; update-initramfs -u; from the Debian wiki and DietPi/AllStarLink forums) was not applied. With both modules loaded, `reboot` came back and `systemctl poweroff` cut power (LED off; the journal ends at 'Reached target poweroff.target ... Journal stopped'). Test both before applying it.

**Don't chase the BIOS update.** This 1.2.5 unit's F12 menu had no 'BIOS Flash Update' entry, and BIOS setup had no update option, although the Parky Towers 3040 firmware page shows the entry on 1.2.1 and 1.2.5 units. Cause unknown. 1.2.5 is the newest version found anywhere (a cached Dell driver page still says 1.2.2 is latest). The only other route is ThinOS's own updater (the .bin renamed A10Q_bios.bin in a WNOS folder on an FTP/HTTP file server, autoload in wnos.ini), which needs ThinOS configured and networked.

**Install path that worked:** F2 for BIOS setup (default password in Dell KB 000128600), Secure Boot off (mokutil: 'SecureBoot disabled'), USB boot on, UEFI only (Parky Towers: the 3040 has no legacy/CSM). F12 then 'UEFI: <stick>'. The installer wrote both the NVRAM 'debian' entry (shimx64.efi) and the removable fallback EFI/BOOT/BOOTX64.EFI; the firmware boots the 'debian' entry (BootCurrent). ⚠ unverified: whether the fallback ('force GRUB to the EFI removable media path', which the Debian wiki calls mandatory) is still needed; not tested without it.

**After a minimal install** (SSH server + standard utilities, root password set): sudo is not installed, and plain `su` keeps the user's PATH (no /usr/sbin, so `reboot` is 'not found'); use `su -`. Seen on this unit: Realtek RTL8111 10ec:8168 rev 15 as enp1s0, working with no extra firmware; eMMC as mmcblk0 (14.7 GiB) plus mmcblk0boot0/1; 1.8 GiB usable RAM; one USB 3.0 port (front, blue).

**The M.2 key E slot is SDIO-only: no PCIe or USB Wi-Fi card works in it** (verified 2026-12-18). An Intel 9260NGW was invisible: the only PCIe root port (00:1c.0) holds the onboard RTL8111, no Intel Bluetooth device appeared on USB, and the slot's SDIO host (00:11.0, mmc1) logs 'Failed to initialize a non-removable card' on every boot, empty slot included. Parky Towers' 3040 page agrees. Use a USB dongle, or an SDIO module: the factory AzureWave AW-CM389MA (Marvell 88W8897, SDIO variant) or FriendlyElec AC200 (reported working, Wi-Fi only; ⚠ unverified here).
