---
title: namespace move of a stateful workload: pin volumeName, clear claimRef, Retain first
date: 2026-12-14
tags: kubernetes,pvc,storage,argo,namespaces
---

Moving a stateful workload between namespaces: the binder only considers Available PVs, so retargeting a Released PV's claimRef does nothing and a dynamic storageclass will hand the new PVC a fresh EMPTY volume (hit 2026-12-14: web-workflows-db bound to a new PV while the api ran healthy against empty data). Recipe: patch reclaimPolicy Retain before deleting the PVC; delete PVC; REMOVE the PV claimRef (phase -> Available); recreate the PVC with volumeName pinned to the data PV. Also: PV spec.csi incl. nodeStageSecretRef.namespace is immutable - the PV object must be deleted+recreated to follow a namespaced Secret; and an Argo app-of-apps with prune:false re-creates a kubectl-deleted Application from git - push the manifest deletion FIRST, then delete live. Full write-up: private/private/web-workflows/docs/issues/2026_12_14_migration_to_private_namespace.md
