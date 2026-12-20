---
title: Basemap tiles for a local HTML map opened as a file
date: 2026-12-20
tags: leaflet,maps,tiles,gotcha
---

A Leaflet page opened from disk (file://, e.g. a one-off check map in the scratchpad) gets no usable basemap from the usual free hosts (checked 2026-12-19 with curl, no Referer): CARTO basemaps (basemaps.cartocdn.com light_all/voyager) return an 'API KEY REQUIRED' image for every tile, and tile.openstreetmap.org returns a 418 'Access blocked' tile without a Referer. Esri's ArcGIS Online tiles load without either: server.arcgisonline.com/ArcGIS/rest/services/Canvas/World_Light_Gray_Base and Canvas/World_Light_Gray_Reference (labels; put them in a pane above the data, pointer-events none) as a quiet base, World_Street_Map for a full street map; URL order is {z}/{y}/{x}, light-gray native zoom 16 (set maxNativeZoom). The user's browser still sends the visible area to the tile host; to check such a page without leaking locations, point the tile URL at a dead local port in a served copy.
