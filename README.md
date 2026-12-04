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
| d | Métriques LLM + jeu d'évaluation | ⏳ |
| e | HPA (réactif) | ⏳ |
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
make cluster-up       # kind (1 control-plane + 2 workers "workload=llm") + registre localhost:5001
make push-llm         # pousse llm-server:<modèle> dans le registre local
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

## Limites

_À compléter au fil des étapes._

- Modèles locaux de petite taille (0.5B à 1.5B) : qualité limitée.
- Charge simulée (Locust), aucun trafic réel.
- En local, les nœuds kind partagent les mêmes cœurs physiques : ajouter des réplicas
  n'ajoute de la capacité que jusqu'à saturation du CPU de la machine.

## Décisions d'architecture

Voir [`docs/decisions/`](docs/decisions/).
