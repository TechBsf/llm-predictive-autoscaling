# LLM Predictive Autoscaling

[![ci](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml/badge.svg)](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml)

Plateforme de serving LLM sur Kubernetes dont l'autoscaling est piloté par un modèle de
prédiction de saturation (XGBoost, [cloud-node-saturation-mlops](https://github.com/TechBsf/cloud-node-saturation-mlops)), comparé à l'autoscaling
réactif classique (HPA), avec un assistant d'astreinte qui explique chaque alerte.

## Avancement

| Étape | Contenu | Statut |
|---|---|---|
| a | Service LLM en conteneur | fait |
| b | Cluster local kind + manifestes | fait |
| c | Monitoring (Prometheus, Grafana, alertes) | fait |
| d | Métriques LLM + jeu d'évaluation | fait |
| e | Autoscaling réactif (KEDA, HPA) | fait |
| f | Autoscaling prédictif et comparaison | fait |
| g | Assistant d'astreinte | fait |
| i | CI | fait |
| l | README final | fait |

J'ai retiré du périmètre Locust (le générateur de charge du projet fait déjà ce travail) et le
passage sur GKE avec GPU (voir Pistes).

## Prérequis (local)

- Docker Desktop (backend WSL2) et une distribution **Ubuntu sous WSL2** pour `make` et bash.
- Python 3.11+, `make`, `curl`.
- Mémoire allouée à WSL2 : **au moins 5 Go** à partir de l'étape c, via
  `%UserProfile%\.wslconfig`. Avec les 4 Go par défaut (machine de 8 Go), kind, le LLM et la
  stack de monitoring ne tiennent pas : l'OOM killer tue kube-apiserver sous charge
  (voir [02-monitoring-evaluation](docs/decisions/02-monitoring-evaluation.md)).
- **Mesures de charge et d'autoscaling : GitHub Codespaces** (4 cœurs, 16 Go, `.devcontainer/`).
  Sur la machine de 8 Go, kind + monitoring + KEDA + une charge ne tiennent pas : Windows
  pagine la VM WSL et l'API Kubernetes ne répond plus (voir
  [03-autoscaling](docs/decisions/03-autoscaling.md)). Arrêter le codespace après chaque
  session : `gh codespace stop`.
- Sur une machine de 8 Go, **fermer les applications lourdes (IDE, etc.) pendant les tests
  de charge** : si Windows manque de RAM, il pagine la VM WSL sur disque et les latences
  mesurées deviennent fausses (voir [01-service-llm](docs/decisions/01-service-llm.md)).

## Démarrage rapide (étape a)

```bash
make venv          # environnement Python de dev
make test          # tests unitaires (registre des modèles)
make build-llm     # image llm-server:<modèle> (télécharge et vérifie le GGUF)
make run-llm       # démarre le conteneur et attend /health
make smoke         # vérifie santé, API OpenAI, streaming, /metrics
make stop-llm
```

Changer de modèle : `make build-llm run-llm smoke MODEL=qwen2.5-1.5b-q4km-v1`.

## Kubernetes local (étape b)

```bash
make cluster-up       # kind (1 control-plane + 1 worker "workload=llm") + registre localhost:5001
make push-llm         # pousse llm-server:<modèle> dans le registre local
make push-gateway     # pousse gateway:<version> (étape d)
make deploy           # kubectl apply -k k8s/overlays/local + attente du rollout
make k8s-status
make k8s-smoke        # mêmes smoke tests, à travers le Service
make rollout-history
make rollback         # geste d'urgence ; ensuite git revert + make deploy
make cluster-down
```

Changer de modèle en cluster : `make build-llm push-llm MODEL=<id>`, puis modifier `newTag`
dans [`k8s/overlays/local/kustomization.yaml`](k8s/overlays/local/kustomization.yaml),
commiter et `make deploy`.

## Monitoring (étape c)

```bash
make monitoring-up      # kube-prometheus-stack (chart 94.5.0) + ServiceMonitor, règles, dashboard
make test-alerts        # tests unitaires des alertes avec promtool
make grafana-password   # mot de passe admin généré par le chart
make grafana            # http://localhost:3000 -> dashboard « LLM serving »
make alerts             # alertes LLM en cours (pending / firing)
```

| Alerte | Condition | Gravité |
|---|---|---|
| `LLMLatencyP95High` | latence p95 > 20 s pendant 2 min (histogramme de la gateway, étape d) | warning |
| `LLMQueueBacklog` | requêtes en file d'attente pendant 1 min | warning |
| `LLMServerUnavailable` | aucun réplica prêt pendant 1 min | critical |

Seuils = objectifs choisis, à recalibrer après les tests de charge.
Procédures : [`docs/runbooks.md`](docs/runbooks.md).

## Gateway, métriques LLM et évaluation (étape d)

La gateway (FastAPI, compatible OpenAI) injecte le prompt versionné et mesure ce que
l'utilisateur vit : temps avant le premier token, durée, tokens/s, longueur des réponses,
requêtes en cours ([02-monitoring-evaluation](docs/decisions/02-monitoring-evaluation.md)).

```bash
make build-gateway
make run-stack PROMPT_VERSION=v1   # LLM + gateway en Docker (http://localhost:8000)
make eval                          # 25 questions, porte de qualité eval/thresholds.yaml
make stop-stack
make push-gateway && make deploy && make k8s-eval   # même chose dans le cluster
```

Changer de prompt : créer `prompts/vN/system.yaml`, modifier `PROMPT_VERSION` dans
[`k8s/base/gateway-deployment.yaml`](k8s/base/gateway-deployment.yaml), puis `make deploy`.
La porte de qualité vérifie le total **et chaque catégorie** : un total identique peut cacher
une régression (constaté entre les prompts v1 et v2, voir [02-monitoring-evaluation](docs/decisions/02-monitoring-evaluation.md)).

Historique des évaluations : [`eval/results/history.csv`](eval/results/) (rempli par `make eval`).

## Autoscaling réactif (étape e)

KEDA crée un HPA standard et l'alimente avec une requête Prometheus : les requêtes en cours à
la gateway, cible 2 par réplica (= slots de llama.cpp). Montée immédiate, descente après 3 min.
Le mode prédictif (étape f) utilisera le même mécanisme avec un autre signal
([03-autoscaling](docs/decisions/03-autoscaling.md)).

```bash
make keda-up                    # KEDA (chart 2.21.1)
make autoscaling MODE=reactive  # ScaledObject -> HPA keda-hpa-llm-server (1 à 3 réplicas)
make load                       # Job de charge dans le cluster : 1, puis 6, puis 0 utilisateur
make hpa-status                 # dans un autre terminal : signal, réplicas désirés, pods
make autoscaling-off
```

Attendu : sous 6 utilisateurs, `hpa-status` passe à `desired=2` puis `3` en moins d'une
minute ; après la charge, retour à 1 réplica en ~4 min (stabilisation de 180 s puis −1 pod/min).
Dashboard « LLM serving » : panneau Autoscaling (réplicas nécessaires, désirés, prêts).

## Autoscaling prédictif (étape f)

Un petit service (`predictor/`) prévoit la charge dans 90 s à partir de Prometheus et publie
`llm_predicted_inflight`. Le ScaledObject prédictif scale sur cette prévision au lieu de la
charge actuelle, l'hybride prend le maximum des deux. Détails et résultats dans
[03-autoscaling](docs/decisions/03-autoscaling.md).

```bash
make deploy OVERLAY=k8s/overlays/local-coldstart   # démarrage de pod ralenti de 60 s
make load RUN=train-1 LOAD_ARGS="--profile day --period 900 --duration 3600 --seed 1"
make collect START=<début ISO> END=<fin ISO> OUT=predictor/data/train-1.csv
make train DATA=predictor/data/train-1.csv VERSION=load-h90-v1  # refusé s'il ne bat pas la persistance
make build-predictor push-predictor predictor-deploy
bash scripts/run_comparison.sh 2 1800               # réactif, prédictif, hybride (~2 h 30)
```

## Assistant d'astreinte (étape g)

`scripts/oncall.py` prend les alertes LLM en cours dans Prometheus, la section du runbook
correspondante (`docs/runbooks.md`) et quelques métriques clés, puis demande une piste de
diagnostic au LLM du projet, via la gateway. Si le LLM ne répond pas, le contexte s'affiche
quand même. `--llm` accepte n'importe quelle API compatible OpenAI, la clé éventuelle passe
par la variable `LLM_API_KEY` (jamais dans le dépôt).

```bash
make oncall                          # alertes en cours
make oncall ALERT=LLMQueueBacklog    # pour tester sans alerte réelle
```

Testé sur une vraie alerte (8 utilisateurs pour 6 slots au maximum). Le contexte rassemblé est
utile, mais le Qwen 0.5B ne fait que recopier le runbook et n'exploite pas les métriques (voir
[02-monitoring-evaluation](docs/decisions/02-monitoring-evaluation.md)).

## Versionnage des modèles

Voir [`models/registry.yaml`](models/registry.yaml) : chaque version pointe vers un commit
Hugging Face épinglé et une empreinte SHA-256 vérifiée au build. Le tag de l'image est
l'identifiant de version (voir [01-service-llm](docs/decisions/01-service-llm.md)).

## Résultats

Aucun chiffre n'est estimé : chaque valeur vient d'une mesure décrite dans [`docs/decisions/`](docs/decisions/), un seul run.

| Mesure | Valeur |
|---|---|
| Démarrage d'un pod, nœud sans l'image (791 Mo à tirer) | ~62 s |
| Démarrage d'un pod, image en cache sur le nœud | ~13 s |
| TTFT p95 (trafic d'évaluation, ordre de grandeur) | 0,9 s |
| Tokens/s par réplica (p50) | ~21 |
| Évaluation prompt v1 (réussite / latence p50) | 17/25, porte OK / 0,94 s |
| Évaluation prompt v2 (réussite / latence p50) | 17/25, bloqué par la porte (calcul 3/5) / 0,53 s |
| Réactif : décision puis pods prêts (image en cache) | 2e réplica prêt à +16 s, 3e à +26 s |
| Réactif : latence p95 au début du pic / en régime | 23,4 s / 20,2 s |

Comparaison sous la même charge (profil journée, 30 min, démarrage à froid simulé de 60 s) :

| | Réactif | Prédictif | Hybride |
|---|---|---|---|
| Latence p95 | 21,59 s | 18,27 s | 18,26 s |
| p95 pendant les montées | 23,56 s | 18,46 s | 19,24 s |
| Temps en sous-capacité | 15,8 % | 5,8 % | 6,7 % |
| Réplicas-secondes | 4455 | 4860 | 4920 |

Le prédictif baisse le p95 de 15 % pour 9 % de réplicas-secondes en plus. Avec un seul run par
mode et une charge simulée très régulière, je le lis comme une tendance, pas comme une preuve.

## Limites

- Modèles locaux de petite taille (0.5B à 1.5B) : qualité limitée.
- Charge simulée (générateur maison dans le cluster), aucun trafic réel.
- Le modèle de prévision suit surtout l'heure du cycle : à charge nulle il prédit encore un
  pic et garde 3 réplicas (voir docs/decisions/03-autoscaling.md).
- En local, les nœuds kind partagent les mêmes cœurs physiques : ajouter des réplicas
  n'ajoute de la capacité que jusqu'à saturation du CPU de la machine (mesuré : 3 réplicas
  donnent ~2 fois le débit d'un seul, pas 3 fois).
- En local, réplicas de 1 CPU et plafond de 3 réplicas (codespace de 4 cœurs).
- Après un redémarrage du codespace, le réseau entre les nœuds kind ne marchait plus (DNS,
  puis API de métriques de KEDA). Le plus simple est de recréer le cluster.

## Pistes

- Passer sur GKE avec un GPU et vLLM, où le démarrage d'un nœud est vraiment lent : c'est là
  que le prédictif devrait le plus servir.
- Entraîner le modèle avec une perte asymétrique (sous-provisionner coûte plus cher que
  l'inverse).

## Décisions d'architecture

Voir [`docs/decisions/`](docs/decisions/).
