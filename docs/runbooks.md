# Runbooks des alertes

Chaque alerte de `monitoring/prometheus/llm-rules.yaml` pointe ici (annotation `runbook`).
`make oncall` lit aussi ce fichier pour donner le contexte au LLM.

## LLMLatencyP95High

**Signification :** la latence p95 de bout en bout dépasse l'objectif de 20 s depuis 2 min.

**Vérifier :**
1. `make alerts` : `LLMQueueBacklog` est-elle active aussi ? Si oui, c'est un manque de capacité.
2. Dashboard « LLM serving » : CPU utilisé / limite proche de 100 % ? Nombre de réplicas ?
3. Débit de tokens générés : en baisse alors que la charge monte ? Possible contention CPU.

**Actions :**
- Capacité insuffisante : vérifier que l'autoscaler ajoute des réplicas ; sinon augmenter
  `replicas` (ou `maxReplicas`) temporairement.
- Prompts anormalement longs : vérifier `llm:prompt_tokens:rate1m`.

## LLMQueueBacklog

**Signification :** des requêtes attendent un slot libre depuis plus d'1 min ;
tous les slots (`LLAMA_ARG_N_PARALLEL` par réplica) sont occupés.

**Vérifier :** nombre de réplicas prêts, pods en `Pending` (manque de ressources sur les nœuds)
ou en démarrage (pull de l'image : environ 60 s sur un nœud sans l'image).

**Actions :** ajouter des réplicas ; si des pods restent `Pending`, la limite vient des nœuds.

## LLMServerUnavailable

**Signification :** aucun réplica de `llm-server` n'est prêt depuis plus d'1 min.

**Vérifier :**
1. `make k8s-status` : pods en `CrashLoopBackOff`, `ImagePullBackOff`, `Pending` ?
2. `kubectl -n llm logs deploy/llm-server` : erreur de chargement du modèle ?
3. `kubectl -n llm describe pod <pod>` : OOMKilled (limite 768 Mio) ? sonde en échec ?

**Actions :** si un déploiement récent est en cause, `make rollback` (puis `git revert`).

## LLMAutoscalerAtMax

**Signification :** le HPA (créé par KEDA) demande déjà le nombre maximal de réplicas et des
requêtes attendent encore depuis 5 min. L'autoscaling ne peut plus absorber la charge.

**Vérifier :**
1. `kubectl -n llm get hpa,scaledobject` : réplicas désirés = maximum ?
2. `make k8s-status` : des pods `Pending` ? (le plafond local vient du CPU du worker kind)
3. Le pic est-il durable ou ponctuel (dashboard « LLM serving », panneau Autoscaling) ?

**Actions :** relever `maxReplicaCount` s'il reste de la capacité sur les nœuds ; sinon ajouter
des nœuds (GKE : cluster autoscaler), limiter le débit à l'entrée ou servir un modèle plus léger.

## LLMPredictorStale

**Signification :** le predictor n'a publié aucune prévision depuis plus de 2 min. En mode
prédictif, KEDA ne reçoit plus de signal et applique son repli (2 réplicas) ; en mode
hybride, le déclencheur réactif continue de fonctionner.

**Vérifier :**
1. `kubectl -n llm get pods -l app.kubernetes.io/name=predictor` et ses logs
   (`prévision impossible : historique incomplet` = trou dans les données de Prometheus).
2. Prometheus répond-il ? (`make prometheus-ui`)
3. `kubectl -n llm describe scaledobject llm-server` : état du repli (`FALLBACK True`).

**Actions :** si le modèle déployé est en cause, revenir à la version précédente
(`kubectl -n llm rollout undo deploy/predictor`, puis corriger dans Git) ; sinon, passer
en mode réactif ou hybride (`make autoscaling MODE=hybrid`).
