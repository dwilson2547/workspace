---
title: A MapView inside a Compose verticalScroll pans only sideways
date: 2026-12-20
tags: android,compose,maplibre,touch,gotcha
source: embedded/canstream/android_app/app/src/main/java/com/robo/phonegateway/RouteMap.kt
---

In a Compose screen that scrolls (Column + verticalScroll), an AndroidView MapView (MapLibre 11.x, same for any View that pans) gets horizontal drags but loses any drag that moves vertically to the page, and a pinch whose first finger drifts is cancelled. Cause: MapView calls requestDisallowInterceptTouchEvent(true) once, at start-up; Compose's PointerInteropFilter clears that flag at the end of every gesture and otherwise leaves movement unconsumed so an ancestor scroll can take it. Fix (CANStream 0.9.0, RouteMap.kt keepGestures): setOnTouchListener on the MapView that calls v.parent.requestDisallowInterceptTouchEvent(true) on ACTION_DOWN and false on UP/CANCEL, returning false so the map's onTouchEvent still runs (MapLibre sets no touch listener of its own; checked in the AAR). The page still scrolls from outside the map.
