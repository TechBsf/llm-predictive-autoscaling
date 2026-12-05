# 02. Monitoring, gateway et évaluation

Étapes c et d.

## Monitoring : kube-prometheus-stack allégé
- Chart épinglé (94.5.0) : Prometheus Operator, Prometheus, Alertmanager, Grafana,
  kube-state-metrics. Tout est décrit par des ressources Kubernetes versionnées
  (`ServiceMonitor`, `PrometheusRule`, dashboard en ConfigMap).
- Version allégée pour tenir en 8 Go : pas de node-exporter, pas de scraping d'etcd ni du
  scheduler (inaccessibles dans kind), 2 jours de rétention, dashboards par défaut désactivés.
- Règles d'enregistrement `llm:*` : chaque indicateur est calculé une seule fois et réutilisé
  par le dashboard, les alertes et l'autoscaler.
- Les alertes ont des tests unitaires `promtool` : elles se déclenchent quand il faut, et pas
  avant la durée `for`.
- Pas de mot de passe dans le dépôt, celui de Grafana est généré par le chart.
- Les seuils (p95 de 20 s, 1 min de file d'attente) sont des objectifs que j'ai choisis, pas
  des mesures.

### Incident pendant le test (2026-12-04)
6 requêtes simultanées pour 2 slots pendant ~3 min. `LLMQueueBacklog` est bien passée en
pending après ~23 s. Puis la VM Docker (3,75 Go, défaut de WSL2) a manqué de mémoire et l'OOM
killer a tué kube-apiserver, puis le scheduler, le controller-manager et d'autres ont
redémarré en cascade. Le pod LLM, lui, a survécu : en QoS Guaranteed il passe en dernier,
après l'API server qui est Burstable. Depuis, je demande au moins 5 Go pour WSL2.

Refait avec 5 Go (2026-12-05) : pas d'OOM, alerte pending ~30 s après le début, firing ~1 min
plus tard, reçue par Alertmanager, puis résolue après la charge.

## Gateway (FastAPI, compatible OpenAI)
- llama.cpp n'expose que des compteurs et des moyennes, pas d'histogramme, donc pas de p95. La
  gateway mesure ce que l'utilisateur vit : TTFT, durée totale, tokens/s, requêtes en cours,
  avec des histogrammes.
- Elle appelle toujours le backend en streaming, sinon impossible de savoir quand arrive le
  premier token. Le nombre de tokens vient de `stream_options.include_usage`.
- La durée n'est observée que sur les requêtes réussies, les erreurs sont comptées à part.
- Peu de labels (modèle, version de prompt, statut) pour éviter l'explosion de cardinalité.
- Liveness sur `/healthz`, readiness sur `/readyz` (le LLM est prêt). Si le LLM tombe,
  redémarrer la gateway ne réparerait rien.

## Versions de prompts
`prompts/vN/system.yaml`, immuables, toutes dans l'image. `PROMPT_VERSION` choisit la version
active : la changer fait un rollout, `make rollback` revient en arrière. Une version inconnue
fait échouer le démarrage, donc un mauvais déploiement ne devient jamais prêt.

## Évaluation
- 25 questions, 5 catégories, vérifications déterministes (mots attendus, regex, JSON, nombre
  de mots). Pas de LLM juge : pas de deuxième source d'aléa et pas de coût.
- Température 0, graine fixe, en passant par la gateway : on note ce qui est vraiment servi
  (modèle + prompt).
- Porte de qualité sur le total et par catégorie (`eval/thresholds.yaml`).

Pourquoi par catégorie (kind, 2026-12-05) :

| | prompt v1 | prompt v2 |
|---|---|---|
| Total | 17/25 | 17/25 |
| format | 2/6 | 4/6 |
| calcul | 5/5 | 3/5 |
| latence p50 par question | 0,94 s | 0,53 s |
| porte de qualité | OK | échec (calcul 3/5 < 80 %) |

v2 demande des réponses réduites au format attendu. Le format progresse et c'est plus rapide,
mais le modèle n'écrit plus son raisonnement et le calcul régresse. Le total identique cachait
la régression, la porte par catégorie la bloque (code de sortie 1). J'ai vérifié le cycle
complet dans le cluster : passage à v2 (rollout en 16 s), évaluation bloquée, `rollout undo`
vers v1 (8 s), puis `kubectl apply` pour revenir à l'état de Git.

Reproductibilité : deux évaluations de v1 donnent les mêmes scores et 24/25 réponses
identiques. Même à température 0, llama.cpp n'est pas parfaitement déterministe (cache de
prompt, regroupement des requêtes), d'où une marge d'une question par catégorie.

Choses à savoir :
- Une première série de latences (p50 de 6,1 s et 3,2 s) a été faite pendant que Windows
  paginait la VM WSL. Je l'ai écartée. Leçon : vérifier la mémoire libre avant de mesurer.
- Le modèle répondait Tokio (orthographe française) et le test n'acceptait que Tokyo. Faux
  négatif corrigé avant les mesures de référence.
- Premières valeurs dans Prometheus, sur le trafic des évaluations : p95 2,6 s, TTFT p95
  0,9 s, ~21 tokens/s en p50. Ce sont des ordres de grandeur, pas un test de capacité.

## Assistant d'astreinte (étape g)
Un script (`scripts/oncall.py`, `make oncall`) plutôt qu'un service branché sur
Alertmanager : un webhook aurait demandé un service de plus à déployer et à surveiller. Le
script prend les alertes LLM en cours, la section du runbook et 6 métriques, et demande une
piste au LLM du projet via la gateway. Pas de clé dans le dépôt : avec une API externe, la clé
passe par `LLM_API_KEY`. Si le LLM ne répond pas, le contexte s'affiche quand même.

Ce que j'ai constaté en le testant (Codespaces, 2026-12-05) :
- Alerte forcée sans charge (`ALERT=LLMQueueBacklog`) : réponse en ~15 s, mais le modèle
  recopie le runbook. Il ne remarque pas que les métriques ne montrent aucune file d'attente.
- Vraie alerte, 8 utilisateurs : `LLMQueueBacklog` firing, contexte affiché avec 8 requêtes en
  cours, 4 en attente, p95 de 41,84 s, et seulement 2 réplicas voulus par le HPA alors qu'il
  en fallait 3. Le modèle a encore recopié le runbook.
- Ces 2 réplicas cachaient un vrai incident : depuis le redémarrage du codespace, l'API de
  métriques externes de KEDA était indisponible (`FailedDiscoveryCheck`), le HPA ne recevait
  plus rien. Je l'ai trouvé en lisant le contexte affiché, pas grâce au LLM.

Conclusion : la partie utile est le contexte rassemblé au même endroit. Un modèle de 0.5B est
trop petit pour raisonner dessus. Pistes : un modèle plus gros via `--llm`, ou des règles
simples avant le LLM (par exemple, signaler quand les réplicas voulus sont inférieurs aux
réplicas nécessaires).
