#!/usr/bin/env bash
# Outils absents des features : kind (version et empreinte épinglées) + venv Python.
set -euo pipefail
KIND_VERSION=v0.33.0
KIND_SHA256=aee6151561422756b764a4ae28e7f44cda5af5a9eead3cc9985112b1de8d8e0d

curl -fsSLo /tmp/kind "https://kind.sigs.k8s.io/dl/${KIND_VERSION}/kind-linux-amd64"
echo "${KIND_SHA256}  /tmp/kind" | sha256sum -c -
sudo install -m 0755 /tmp/kind /usr/local/bin/kind
rm -f /tmp/kind

make venv
echo "Prêt : make cluster-up build-llm push-llm build-gateway push-gateway deploy"
