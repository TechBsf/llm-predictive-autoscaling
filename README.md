# LLM Predictive Autoscaling

Plateforme de serving LLM sur Kubernetes dont l'autoscaling est piloté par un modèle de
prédiction de saturation (XGBoost, [projet 1](LIEN_PROJET_1)), comparé à l'autoscaling
réactif classique (HPA), avec un assistant d'astreinte qui explique chaque alerte.

> 🚧 En construction. Les résultats ci-dessous seront remplis à partir de mesures réelles.

## Avancement

| Étape | Contenu | Statut |
|---|---|---|
| a | Service LLM en conteneur | ✅ |
| b | Cluster local kind + manifestes | ✅ |
| c | Monitoring (Prometheus, Grafana, alertes) | ✅ |
| d | Métriques LLM + jeu d'évaluation | ✅ |
| e | Autoscaling réactif (KEDA → HPA) | ✅ |
| f | Contrôleur prédictif | ⏳ |
| g | Assistant d'astreinte | ⏳ |
| h | Tests de charge | ⏳ |
| i | CI/CD complète | ⏳ |
| j | Déploiement GKE (Terraform) | ⏳ |
| k | Benchmark GPU | ⏳ |
| l | README final | ⏳ |

## Prérequis (local)

- Docker Desktop (backend WSL2) et une distribution **Ubuntu sous WSL2** pour `make` et bash.
- Python 3.11+, `make`, `curl`.
- Mémoire allouée à WSL2 : **au moins 5 Go** à partir de l'étape c, via
  `%UserProfile%\.wslconfig`. Avec les 4 Go par défaut (machine de 8 Go), kind, le LLM et la
  stack de monitoring ne tiennent pas : l'OOM killer tue kube-apiserver sous charge
  (voir [ADR 0006](docs/decisions/0006-monitoring.md)).
- **Mesures de charge et d'autoscaling : GitHub Codespaces** (4 cœurs, 16 Go, `.devcontainer/`).
  Sur la machine de 8 Go, kind + monitoring + KEDA + une charge ne tiennent pas : Windows
  pagine la VM WSL et l'API Kubernetes ne répond plus (voir
  [ADR 0008](docs/decisions/0008-autoscaling-reactif.md)). Arrêter le codespace après chaque
  session : `gh codespace stop`.
- Sur une machine de 8 Go, **fermer les applications lourdes (IDE, etc.) pendant les tests
  de charge** : si Windows manque de RAM, il pagine la VM WSL sur disque et les latences
  mesurées deviennent fausses (voir [ADR 0004](docs/decisions/0004-kind-registre-local.md)).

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
requêtes en cours ([ADR 0007](docs/decisions/0007-gateway-et-evaluation.md)).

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
une régression (constaté entre les prompts v1 et v2, voir l'ADR).

Historique des évaluations : [`eval/results/history.csv`](eval/results/) (rempli par `make eval`).

## Autoscaling réactif (étape e)

KEDA crée un HPA standard et l'alimente avec une requête Prometheus : les requêtes en cours à
la gateway, cible 2 par réplica (= slots de llama.cpp). Montée immédiate, descente après 3 min.
Le mode prédictif (étape f) utilisera le même mécanisme avec un autre signal
([ADR 0008](docs/decisions/0008-autoscaling-reactif.md)).

```bash
make keda-up                    # KEDA (chart 2.21.1)
make autoscaling MODE=reactive  # ScaledObject -> HPA keda-hpa-llm-server (1 à 3 réplicas)
make load-steps                 # Job de charge dans le cluster : 1, puis 6, puis 0 utilisateur
make hpa-status                 # dans un autre terminal : signal, réplicas désirés, pods
make autoscaling-off
```

Attendu : sous 6 utilisateurs, `hpa-status` passe à `desired=2` puis `3` en moins d'une
minute ; après la charge, retour à 1 réplica en ~4 min (stabilisation de 180 s puis −1 pod/min).
Dashboard « LLM serving » : panneau Autoscaling (réplicas nécessaires, désirés, prêts).

## Versionnage des modèles

Voir [`models/registry.yaml`](models/registry.yaml) : chaque version pointe vers un commit
Hugging Face épinglé et une empreinte SHA-256 vérifiée au build. Le tag de l'image est
l'identifiant de version (voir [ADR 0002](docs/decisions/0002-modele-integre-image.md)).

## Résultats

_À remplir à partir des mesures (aucun chiffre n'est estimé)._

| Mesure | Local (CPU) | GKE |
|---|---|---|
| Démarrage d'un pod, nœud sans l'image | `[À MESURER]` | `[À MESURER]` |
| Démarrage d'un pod, image en cache sur le nœud | `[À MESURER]` | `[À MESURER]` |
| TTFT p95 | `[À MESURER]` | `[À MESURER]` |
| Tokens/s par réplica | `[À MESURER]` | `[À MESURER]` |
| Évaluation prompt v1 (réussite / latence p50) | `[À MESURER]` | `[À MESURER]` |
| Évaluation prompt v2 (réussite / latence p50) | `[À MESURER]` | `[À MESURER]` |
| Réactif : délai pic → réplica prêt (image en cache) | `[À MESURER]` | `[À MESURER]` |
| Réactif : latence p95 au début du pic / en régime | `[À MESURER]` | `[À MESURER]` |

## Limites

_À compléter au fil des étapes._

- Modèles locaux de petite taille (0.5B à 1.5B) : qualité limitée.
- Charge simulée (Locust), aucun trafic réel.
- En local, les nœuds kind partagent les mêmes cœurs physiques : ajouter des réplicas
  n'ajoute de la capacité que jusqu'à saturation du CPU de la machine (mesuré : 3 réplicas
  donnent ~2 fois le débit d'un seul, pas 3 fois).
- En local, réplicas de 1 CPU et plafond de 3 réplicas (codespace de 4 cœurs).

## Décisions d'architecture

Voir [`docs/decisions/`](docs/decisions/).
