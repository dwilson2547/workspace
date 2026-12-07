---
title: JLCPCB placement preview: KiCad 10 footprints that came out rotated or offset (Dec 2026)
date: 2026-12-06
tags: jlcpcb,pcba,cpl,kicad,gotcha
---

JLCPCB places parts from the CPL using its own part library, whose orientation and origin often differ from KiCad's. A CPL with KiCad's raw rotations and footprint origins needed these fixes in JLC's placement preview, seen on two boards ordered 2026-12-06. The fixes are given as seen in the top view; JLC's numeric rotation sign convention was not checked.

| KiCad footprint | LCSC part | Fix in JLC's preview |
|---|---|---|
| SOT-23 | C8545 2N7002 | 180° |
| SOT-223-3_TabPin2 | C6186 AMS1117-3.3 | 180° |
| SOIC-8_3.9x4.9mm_P1.27mm | C38695 TJA1051T/3 | 90° clockwise |
| SSOP-10-1EP_3.9x4.9mm_P1mm | C42459160 CH224A | 90° clockwise |
| TSOT-23-6 | C2071056 AP63205 | 90° clockwise |
| D_SMA | C7420367 SS36 | 180° (band was on the anode) |
| ESP32-S3-WROOM-1 | C2913202 | no rotation; move about 3.8 mm toward the pin end (antenna overhung the board edge) |
| USB_C_Receptacle_HRO_TYPE-C-31-M-12 | C165948 | no rotation; move about 1.5 mm into the board (leads short of the pads) |
| U.FL_Hirose_U.FL-R-SMT-1_Vertical | C88374 | purple tip (centre contact) toward the signal pad; move about 0.75 mm to centre the post between the ground pads |

Correct with KiCad's rotation: SOD-123 B5819W (C8598), 0603 LED, SOT-23-5, SC-70-5, LGA-14, the ESP32-C6-MINI-1U and ublox_MAX modules, and the XKB TS-1187A switch on either the TS-1187A or the TL3342 footprint.

The offsets are measured off screenshots, so they're approximate. Corrections depend on JLC's model for the specific LCSC part, not only on the footprint: always check the preview. Purple dot = the model's pin 1; a diode's grey band = cathode; KiCad marks the cathode end by closing the silk outline there.
