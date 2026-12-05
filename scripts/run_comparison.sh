#!/usr/bin/env bash
# Compare les modes d'autoscaling sous EXACTEMENT la même charge (étape f).
#
#   bash scripts/run_comparison.sh [SEED] [DURATION_S] [MODES...]
#   bash scripts/run_comparison.sh 2 1800 reactive predictive hybrid
#
# Pour chaque mode : revient à 1 réplica prêt en réactif (état de départ identique), active
# le mode, lance la charge alignée sur le début d'un cycle (même phase, même
# graine, donc mêmes pics), puis résume le run dans loadtest/results/summary-autoscaling.csv.
# Prérequis : cluster avec démarrage à froid simulé (OVERLAY=k8s/overlays/local-coldstart),
# KEDA, predictor déployé.
set -euo pipefail
SEED=${1:-2}
DURATION=${2:-1800}
if [[ $# -gt 2 ]]; then
  shift 2
  MODES=("$@")
else
  MODES=(reactive predictive hybrid)
fi
STAMP=$(date -u +%Y%m%dT%H%M%SZ)

wait_one_replica() {
  # Retour à l'état de départ : 1 réplica prêt, aucun autre pod (au plus 10 min).
  for _ in $(seq 1 120); do
    local spec ready
    spec=$(kubectl -n llm get deploy llm-server -o jsonpath='{.status.replicas}')
    ready=$(kubectl -n llm get deploy llm-server -o jsonpath='{.status.readyReplicas}')
    if [[ "$spec" == "1" && "$ready" == "1" ]]; then return 0; fi
    sleep 5
  done
  echo "pas revenu à 1 réplica en 10 min" >&2
  return 1
}

for mode in "${MODES[@]}"; do
  run="cmp-${STAMP}-seed${SEED}-${mode}"
  echo "=== $(date -u +%T) mode=${mode} run=${run}"
  # Etat de depart en reactif : le predictif ne redescend pas a 1 si la prevision reste haute.
  make autoscaling MODE=reactive
  wait_one_replica
  make autoscaling MODE="${mode}"
  make load RUN="${run}" \
    LOAD_ARGS="--profile day --period 900 --duration ${DURATION} --seed ${SEED} --align"
  make compare RUN="${run}" MODE="${mode}"
done
make autoscaling MODE=reactive
echo "=== terminé : loadtest/results/summary-autoscaling.csv"
