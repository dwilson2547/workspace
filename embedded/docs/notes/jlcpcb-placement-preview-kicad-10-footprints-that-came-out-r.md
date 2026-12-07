---
title: JLCPCB placement preview: KiCad 10 footprints that came out rotated or offset (Dec 2026)
date: 2026-12-06
tags: jlcpcb,pcba,cpl,kicad,gotcha
---

JLCPCB places parts from the CPL using its own part library, whose orientation and origin often differ from KiCad's. These are the fixes a CPL with KiCad's raw rotations and footprint origins needed in JLC's placement preview, from two boards ordered 2026-12-06. Corrections are given as seen in the top view; JLC's numeric rotation sign convention was not checked.

**JLC's defaults, from a preview before any hand fixes:**

| KiCad footprint | LCSC part | Fix in JLC's preview |
|---|---|---|
| SOT-23 | C8545 2N7002 | 180° |
| SOT-223-3_TabPin2 | C6186 AMS1117-3.3 | 180° |
| SOIC-8_3.9x4.9mm_P1.27mm | C38695 TJA1051T/3 | 90° clockwise |
| SSOP-10-1EP_3.9x4.9mm_P1mm | C42459160 CH224A | 90° clockwise |
| TSOT-23-6 | C2071056 AP63205 | 90° clockwise |
| ESP32-S3-WROOM-1 | C2913202 | no rotation; move about 3.8 mm toward the pin end (the antenna overhung the board edge) |
| USB_C_Receptacle_HRO_TYPE-C-31-M-12 | C165948 | no rotation; move about 1.5 mm into the board (the leads fell short of the pads) |

Correct as placed: D_SOD-123 B5819W (C8598), SW_SPST_TL3342 footprint carrying an XKB TS-1187A (C318884), L_Sunlord_SWPA4018S (C60117), 0805 passives.

**From a preview that had already been hand-corrected, so JLC's default is unknown:**
- D_SMA SS36 (C7420367): two of them were reversed.
- U.FL_Hirose_U.FL-R-SMT-1_Vertical (C88374): the purple tip (the centre contact) goes toward the signal pad. The model is off-centre on its own origin, about 0.75 mm; move it until the post sits midway between the ground pads.

The offsets are measured off screenshots, so they're approximate. Corrections depend on JLC's model for the specific LCSC part, not only on the footprint, so always check the preview. A purple dot is the model's pin 1; a diode's grey band is its cathode; KiCad marks the cathode end by closing the silk outline there.
