---
title: CJMCU-1051 breakouts marked NXP A51/C nD032 have dead CANH/CANL bus stages (1.0 V bias)
date: 2026-12-04
tags: can,tja1051,hardware,esp32,cjmcu-1051
source: embedded/can-dongle-firmware/docs/issues/2026_12_04_tja1051_s_crx_bridge_and_bad_a51c_transceiver_batch.md
---

Purple CJMCU-1051 breakouts with SOIC-8 top marking 'NXP / A51/C / <lot> / nD032' (yellow 47 10V tantalum cap) are a dead/counterfeit batch affecting both can-dongle-firmware and can-simulator: with VCC = 5 V and S = 0 V, CANH and CANL sit at 1.0 V instead of the 2.5 V recessive common-mode bias, CRX stays stuck at 4.1-4.5 V, CTX-CRX measures ~2.6 MOhm instead of open circuit, and the chip never transmits or echoes dominant bits. Verify a healthy TJA1051 before debugging firmware by checking for ~2.5 V idle bias on CANH/CANL (unplugged from bus, S = 0 V, VCC = 5 V) and using a 1.2 kOhm series / 2.2 kOhm shunt CRX divider (~3.0 V at MCU RX).
