#!/usr/bin/env bash
# Supprime le cluster kind et le registre local.
set -euo pipefail
KIND=${KIND:-kind}
CLUSTER=${CLUSTER:-llmops}
"$KIND" delete cluster --name "$CLUSTER" || true
docker rm -f kind-registry >/dev/null 2>&1 || true
echo "Cluster $CLUSTER et registre local supprimés."
