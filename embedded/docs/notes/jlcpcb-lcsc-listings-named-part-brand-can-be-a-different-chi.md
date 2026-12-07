---
title: JLCPCB/LCSC listings named PART(BRAND) can be a different chip under the same part number
date: 2026-12-06
tags: jlcpcb,sourcing,pcba
---

On JLCPCB/LCSC, a listing named `<MPN>(<BRAND>)` (e.g. `ICM-42688-P(TOKMAS)`) is made by that second brand, not the original maker, and can be a different chip entirely. Checked 2026-12-06: the TOKMAS "ICM-42688-P" has TDK's part number and package, but its own datasheet shows 3x the gyro noise, an unrelated register map (TDK drivers would not work) and different pin requirements. It cost about 1/7 of the genuine TDK part. TOKMAS lists about 97 such parts under other makers' part numbers (TI, ADI, Broadcom, Infineon, onsemi). Before choosing a cheap suffixed listing, read its own datasheet (LCSC product page, datasheet link) and compare registers, pinout and key specs with the original. Put the exact JLCPCB C-number in the BOM, never just the part number.
