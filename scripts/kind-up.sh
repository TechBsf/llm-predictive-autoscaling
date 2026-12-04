#!/usr/bin/env bash
# Crée le cluster kind et un registre Docker local (localhost:5001) accessible par les nœuds.
# Adapté de la procédure officielle kind : https://kind.sigs.k8s.io/docs/user/local-registry/
set -euo pipefail
export MSYS_NO_PATHCONV=1  # Git Bash sous Windows : ne pas réécrire les chemins /etc/...

KIND=${KIND:-kind}
CLUSTER=${CLUSTER:-llmops}
REG_NAME=kind-registry
REG_PORT=5001

# 1. Registre local (idempotent)
if [ "$(docker inspect -f '{{.State.Running}}' "$REG_NAME" 2>/dev/null || true)" != "true" ]; then
  docker rm -f "$REG_NAME" >/dev/null 2>&1 || true
  docker run -d --restart=always -p "127.0.0.1:${REG_PORT}:5000" --network bridge \
    --name "$REG_NAME" registry:2
fi

# 2. Cluster (idempotent)
if ! "$KIND" get clusters | grep -qx "$CLUSTER"; then
  "$KIND" create cluster --name "$CLUSTER" --config cluster/kind-config.yaml --wait 120s
fi

# 3. Chaque nœud résout localhost:5001 vers le conteneur du registre
REGISTRY_DIR="/etc/containerd/certs.d/localhost:${REG_PORT}"
for node in $("$KIND" get nodes --name "$CLUSTER"); do
  docker exec "$node" mkdir -p "$REGISTRY_DIR"
  printf '[host."http://%s:5000"]\n' "$REG_NAME" | docker exec -i "$node" cp /dev/stdin "$REGISTRY_DIR/hosts.toml"
done

# 4. Registre branché sur le réseau "kind"
if [ "$(docker inspect -f '{{json .NetworkSettings.Networks.kind}}' "$REG_NAME")" = "null" ]; then
  docker network connect kind "$REG_NAME"
fi

# 5. Documente le registre pour les outils (KEP-1755)
kubectl apply -f - <<YAML
apiVersion: v1
kind: ConfigMap
metadata:
  name: local-registry-hosting
  namespace: kube-public
data:
  localRegistryHosting.v1: |
    host: "localhost:${REG_PORT}"
    help: "https://kind.sigs.k8s.io/docs/user/local-registry/"
YAML

kubectl get nodes -L workload
