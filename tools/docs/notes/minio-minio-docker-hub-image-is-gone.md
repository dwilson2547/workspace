---
title: minio/minio Docker Hub image is gone
date: 2026-12-15
tags: docker,minio,s3,containers
---

As of Dec 2026, 'minio/minio' returns pull-access-denied on Docker Hub (repo removed by MinIO) and quay.io/minio/minio answers 401 for every tag. Working drop-in: 'cgr.dev/chainguard/minio' (same MINIO_ROOT_USER/MINIO_ROOT_PASSWORD env, 'server /data' command; runs as uid 65532 so bind-mount data dirs need chown). Used by tools/s3-media-proxy e2e tests and dev compose.
