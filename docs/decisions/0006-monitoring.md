# ADR 0006 : monitoring avec kube-prometheus-stack et alertes testées

**Statut :** accepté (étape c)

## Contexte
Il faut des métriques, un dashboard et des alertes, dont une sur la latence p95, sur une
machine de 8 Go qui fait déjà tourner kind et le LLM. Sur GKE (étape j), on utilisera
Managed Service for Prometheus.

## Décisions
- **kube-prometheus-stack** (chart épinglé en 94.5.0) : Prometheus Operator, Prometheus,
  Alertmanager, Grafana, kube-state-metrics. Tout se configure par des ressources
  Kubernetes (`ServiceMonitor`, `PrometheusRule`, ConfigMap de dashboard) versionnées dans Git.
- **Version allégée** : pas de node-exporter (les métriques des conteneurs viennent du
  kubelet), pas de scraping d'etcd, du scheduler ni du controller-manager (inaccessibles
  dans kind), rétention de 2 jours, dashboards par défaut désactivés.
- **Règles d'enregistrement `llm:*`** : chaque indicateur a un nom stable et un calcul unique,
  réutilisé par le dashboard, les alertes et plus tard l'autoscaler prédictif.
- **Alertes testées unitairement avec `promtool`** sur des séries synthétiques : on vérifie
  qu'une alerte se déclenche quand il faut, et pas avant la durée `for`.
- **Aucun mot de passe dans le dépôt** : le mot de passe Grafana est généré par le chart.

## La latence p95 et llama.cpp
llama.cpp n'expose que des compteurs et des moyennes, pas d'histogramme de latence. Un p95
exige un histogramme : il sera exposé par la gateway à l'étape (d) sous le nom
`llm_request_duration_seconds`. La règle et son alerte existent déjà et sont testées ;
elles produiront des valeurs dès que la gateway sera déployée.

## Incident observé lors du test de bout en bout (2026-12-04)
- Test : 6 requêtes simultanées pour 2 slots pendant ~3 min. La file est montée à 4 et
  `LLMQueueBacklog` est passée en *pending* après ~23 s, comme prévu.
- Ensuite, la VM Docker (3,75 Go, valeur par défaut de WSL2 sur 8 Go) a manqué de mémoire :
  l'OOM killer du noyau a tué **kube-apiserver** (code 137), puis le scheduler, le
  controller-manager, kube-state-metrics et les sidecars Grafana ont redémarré en cascade.
- **Le pod LLM a survécu** : en QoS Guaranteed, il est le dernier candidat de l'OOM killer,
  alors que l'API server (QoS Burstable) passe avant lui. C'est le comportement voulu par
  l'ADR 0005.
- Conséquence : l'étape (c) exige au moins 5 Go pour WSL2 (`.wslconfig`). Sur GKE, le
  control-plane est géré par Google et ce risque disparaît.

## Test de bout en bout avec 5 Go (2026-12-05)
Même charge (6 requêtes simultanées pour 2 slots), aucun OOM du noyau :
- file d'attente à 4 et alerte *pending* environ 30 s après le début de la charge ;
- alerte *firing* environ 1 min plus tard, conformément à `for: 1m` ;
- alerte reçue par Alertmanager (receiver `null` en attendant l'étape g) ;
- alerte résolue après l'arrêt de la charge.

## Seuils
Les seuils (20 s pour le p95, 1 min de file d'attente) sont des objectifs choisis, pas des
mesures. Ils seront recalibrés après les tests de charge (étape h).
