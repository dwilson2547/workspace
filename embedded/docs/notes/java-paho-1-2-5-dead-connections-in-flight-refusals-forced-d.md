---
title: Java Paho 1.2.5: dead connections, in-flight refusals, forced disconnects
date: 2026-12-11
tags: mqtt,paho,android,gotcha
source: robotics/robo-services/docs/issues/2026_12_11_canstream_upload_paused_phone_modem_stuck_searching.md
---

Three Paho (org.eclipse.paho.client.mqttv3 1.2.5) behaviours that matter for a client on a weak link, read from its source 2026-12-11 and tested in canstream's PublisherStallTest:
- Keepalive is slow to notice a dead link: it pings after keepAlive with no inbound traffic and gives up (CLIENT_TIMEOUT) after another keepAlive. With 60 s that is 60-180 s; 92 s was measured on a phone.
- While it still thinks it is connected, publish() throws MAX_INFLIGHT once maxInflight QoS 1 messages await PUBACK (default 10). Those messages are refused, not buffered; only a disconnected client uses the disconnected buffer.
- disconnectForcibly() never reaches MqttCallback.connectionLost (CommsCallback only calls it when cause != null). Code that waits on connectionLost must complete that wait itself. Paho's own connectionLost fires after it marks itself DISCONNECTED, so it can land after the next connect.
With clean session off, unacked QoS 1 messages survive any disconnect and are resent after the next CONNACK. canstream 0.6.2 drops a connection after 15 s with no ack while messages wait (AckStall), sets maxInflight 60, and closes dropped connections in its own loop (Publisher.kt).
