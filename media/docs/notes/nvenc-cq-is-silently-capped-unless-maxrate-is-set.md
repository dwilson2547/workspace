---
title: NVENC -cq is silently capped unless -maxrate is set
date: 2026-12-29
tags: nvenc,ffmpeg,transcode
domains: ai
source: ai/gpu-scheduler/docs/issues/2026_12_29_quality_setting_capped_by_the_encoder_level.md
---

With -rc vbr -cq N -b:v 0 and no -maxrate, ffmpeg's NVENC picks a level for the picture size and holds the stream to its Main tier (measured on noise: HEVC 24 Mbit/s at 2160p, 11 at 1080p), so low CQ values give near-identical files; -tier high alone changes nothing. Set -maxrate and -bufsize explicitly and compare bit rates across two CQ values.
