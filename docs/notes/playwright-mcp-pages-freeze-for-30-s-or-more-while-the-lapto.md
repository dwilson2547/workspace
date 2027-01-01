---
title: Playwright MCP pages freeze for 30 s or more while the laptop's screen is off
date: 2027-01-01
tags: playwright,laptop,webgl
---

On the laptop the Playwright MCP browser is a real window. Once the screen has locked and gone off, WebGL pages freeze: getContext took 6 s and the page blocked for 30 s, while every file had arrived within 2 s and the GPU process sat idle. The first visit in a fresh browser is still fast, so it looks like a regression in whatever was deployed last.

Check: `xset q | grep Monitor` says 'Monitor is Off'. Do not blame the page. Run the same steps headless instead: node with the playwright package from ~/.npm/_npx/*/node_modules/playwright and chromium.launch({ channel: 'chrome', headless: true }). 18 of 18 visits were fast that way with the screen still off (2027-01-01, point-cloud-visualizer viewer, old and new version alike).
