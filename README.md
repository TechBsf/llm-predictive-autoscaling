# LLM Predictive Autoscaling

[![ci](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml/badge.svg)](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml)

Un LLM servi sur Kubernetes, avec son monitoring, et une question : est-ce qu'anticiper la
charge fait mieux que l'autoscaling réactif classique ?

Un pod LLM met du temps à démarrer (télécharger l'image, charger le modèle). Avec un HPA
classique, on ajoute un pod quand le service sature déjà, et les utilisateurs attendent
pendant le démarrage. Ici un petit modèle prévoit la charge 90 s à l'avance et KEDA scale sur
cette prévision. J'ai comparé les deux approches sous exactement la même charge.

C'est mon deuxième projet. Je me suis basé sur la démarche de mon projet MLOps
[cloud-node-saturation-mlops](https://github.com/TechBsf/cloud-node-saturation-mlops)
(baseline, porte de promotion, versionnage), appliquée à un vrai problème de prévision.

## Résultat principal

Même charge pour les trois modes (journée simulée, 30 min), démarrage de pod ralenti à 60 s,
GitHub Codespaces 4 cœurs, 1 à 3 réplicas.

| | Réactif | Prédictif | Hybride |
|---|---|---|---|
| Latence p95 | 21,59 s | 18,27 s | 18,26 s |
| p95 pendant les montées de charge | 23,56 s | 18,46 s | 19,24 s |
| Temps en sous-capacité | 15,8 % | 5,8 % | 6,7 % |
| Coût (réplicas-secondes) | 4455 | 4860 | 4920 |

Le prédictif baisse le p95 de 15 % pour 9 % de coût en plus. Ramené à la requête, le coût est
presque le même, parce que plus de requêtes sont traitées. Mais c'est un seul run par mode,
sur une charge simulée très régulière : je le lis comme une tendance, pas comme une preuve.
J'ai aussi trouvé une vraie limite du modèle : à charge nulle, il prédit encore un pic parce
qu'il suit surtout l'heure du cycle. Détails dans [03-autoscaling](docs/decisions/03-autoscaling.md).

## Comment c'est construit

```mermaid
flowchart LR
    U[Utilisateurs] --> G[gateway<br/>FastAPI]
    G --> L[llm-server<br/>llama.cpp, Qwen 0.5B<br/>1 à 3 pods]
    G -- métriques --> P[Prometheus]
    L -- métriques --> P
    P --> F[predictor<br/>prévision à 90 s]
    F -- prévision --> P
    P --> K[KEDA + HPA]
    K -- nombre de pods --> L
    P -- alertes --> O[make oncall<br/>runbook + LLM]
```

- `serving/` et `models/` : image llama.cpp avec le modèle intégré, vérifié par SHA-256.
- `services/gateway/` : API compatible OpenAI, mesure le TTFT, la latence et les requêtes en
  cours, injecte le prompt versionné (`prompts/`).
- `eval/` : 25 questions avec une porte de qualité par catégorie.
- `k8s/`, `cluster/` : kind et Kustomize.
- `monitoring/` : Prometheus, Grafana, alertes testées avec promtool, et
  [runbooks](docs/runbooks.md).
- `autoscaling/` : les trois modes (KEDA) et le générateur de charge.
- `predictor/` : entraînement et service de prévision (XGBoost).
- `scripts/oncall.py` : assistant d'astreinte.

## Lancer le projet

Prérequis : Docker, Python 3.11+, `make`. Pour le cluster complet, il faut au moins 16 Go de
RAM : j'ai fait les mesures dans GitHub Codespaces (`.devcontainer/` fourni), mon PC de 8 Go
ne tenait pas la charge.

Sans Kubernetes :

```bash
make venv && make test
make build-llm build-gateway
make run-stack PROMPT_VERSION=v1   # LLM + gateway sur http://localhost:8000
make eval                          # évaluation avec la porte de qualité
make stop-stack
```

Cluster local complet :

```bash
make cluster-up push-llm push-gateway
make deploy OVERLAY=k8s/overlays/local-coldstart
make monitoring-up keda-up
make build-predictor push-predictor predictor-deploy
make autoscaling MODE=predictive    # ou reactive, hybrid
make load LOAD_ARGS="--profile day --period 900 --duration 1800 --seed 2"
make grafana                        # dashboard LLM serving
make oncall                         # piste de diagnostic sur les alertes en cours
```

La comparaison complète : `bash scripts/run_comparison.sh 2 1800` (environ 2 h 30).
`make help` liste toutes les commandes.

## Autres mesures

| Mesure | Valeur |
|---|---|
| Démarrage d'un pod, nœud sans l'image (791 Mo) | ~62 s |
| Démarrage d'un pod, image déjà sur le nœud | ~13 s |
| Réactif : pods prêts après le début du pic | 2e à +16 s, 3e à +26 s |
| Réactif : p95 au début du pic / en régime | 23,4 s / 20,2 s |
| Évaluation prompt v1 (score, latence p50) | 17/25, 0,94 s |
| Évaluation prompt v2 (score, latence p50) | 17/25, 0,53 s, bloqué par la porte (calcul 3/5) |
| TTFT p95 / tokens/s p50 (trafic des évaluations) | 0,9 s / ~21 |

## Limites

- Petit modèle (Qwen2.5 0.5B) sur CPU : la qualité des réponses est limitée, et l'assistant
  d'astreinte ne fait que recopier le runbook.
- Charge simulée par mon propre générateur, pas de vrai trafic.
- Un seul run par mode dans la comparaison, et un démarrage à froid simulé (`sleep 60`).
- Les nœuds kind partagent les cœurs de la machine : 3 réplicas donnent environ 2 fois le
  débit d'un seul, pas 3 fois.
- Après un redémarrage du codespace, le réseau entre les nœuds kind ne marchait plus. Le plus
  simple est de recréer le cluster.

## Pistes

- Tester sur GKE avec un GPU et vLLM, où créer un nœud prend vraiment du temps : c'est là que
  le prédictif devrait le plus servir.
- Entraîner avec une perte asymétrique (manquer de capacité coûte plus cher que l'inverse) et
  avec des périodes sans trafic.
- Un modèle plus gros pour l'assistant d'astreinte, ou des règles simples avant le LLM.

## Documentation

- [01 - Servir le LLM](docs/decisions/01-service-llm.md) : serveur, modèle, cluster, pod.
- [02 - Monitoring et évaluation](docs/decisions/02-monitoring-evaluation.md) : alertes,
  gateway, prompts, évaluation, assistant d'astreinte.
- [03 - Autoscaling](docs/decisions/03-autoscaling.md) : réactif, prédictif, comparaison.
- [Runbooks](docs/runbooks.md) des alertes.
