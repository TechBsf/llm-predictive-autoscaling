# ADR 0008 : autoscaling réactif avec KEDA, sur les requêtes en cours

**Statut :** accepté (étape e)

## Contexte
Il faut une référence réactive solide à laquelle comparer l'autoscaling prédictif (étape f).
Comparer le prédictif à une référence mal réglée ne prouverait rien.

## Mécanisme : KEDA plutôt qu'un HPA écrit à la main
- KEDA **crée un HPA standard** (`keda-hpa-llm-server`) et lui fournit une métrique externe
  calculée par une requête Prometheus. Les règles du HPA (calcul, stabilisation, politiques)
  restent celles de Kubernetes.
- Les trois modes de l'étape f utilisent le **même mécanisme** ; seule la requête change :
  réactif = charge actuelle, prédictif = charge prédite, hybride = deux déclencheurs (le HPA
  prend le maximum). La comparaison est équitable : un seul paramètre varie.
- Alternative écartée : prometheus-adapter + HPA. Même résultat, mais une configuration de
  règles plus opaque et pas de repli intégré en cas de panne de Prometheus.
- Webhooks KEDA désactivés en local (un pod de moins, ils ne font que valider).

## Signal : requêtes en cours, pas le CPU
- llama.cpp consomme tout son CPU dès qu'**une** requête est en génération : le CPU est un
  signal tout ou rien, qui ne distingue pas 1 requête de 10 en attente (mesure ci-dessous).
- Signal retenu : `sum(llm_gateway_inflight_requests)` (en génération + en attente), mesuré à
  la gateway, donc indépendant du moteur (valable aussi pour vLLM sur GKE).
- Cible : **2 par réplica** = `LLAMA_ARG_N_PARALLEL`. Au-delà, les requêtes attendent un slot.
  Le HPA calcule `ceil(charge / 2)` réplicas.

## Comportement
- Montée : stabilisation 0 s, +1 pod / 15 s. Un pod LLM est long à démarrer : réagir vite.
- Descente : stabilisation 180 s, −1 pod / min. Évite le yo-yo ; chaque remontée recoûte un
  démarrage.
- `pollingInterval` 15 s = intervalle de scrape : interroger plus vite n'apporte rien.
- Repli : si Prometheus ne répond plus 3 fois, 2 réplicas (surcoût plutôt que saturation).
- Plafond local : **3 réplicas** de 1 CPU (QoS Guaranteed) sur un worker de 4 CPU, le reste
  du cluster réservant ~0,5 CPU : un 4e réplica resterait `Pending` (voir la révision plus bas).
- Alerte `LLMAutoscalerAtMax` : HPA au plafond et file d'attente pendant 5 min.

## Deux corrections nécessaires
1. **`replicas` retiré du Deployment.** Sinon chaque `kubectl apply` remet le nombre de
   réplicas à la valeur du fichier et combat le HPA.
2. **Plus de keep-alive entre la gateway et le LLM.** Un Service Kubernetes (kube-proxy)
   répartit les **connexions**, pas les requêtes. Avec des connexions réutilisées, le réplica
   ajouté ne reçoit presque rien. Une connexion TCP par requête coûte ~1 ms, une réponse
   plusieurs secondes. Sur GKE, une répartition par requête (Gateway API / inference
   extension) serait l'étape suivante.

## Premier essai sur la machine de développement : échec, et ce qu'il a appris (2026-12-05)
Charge par paliers (1 puis 6 utilisateurs) envoyée depuis le poste via `kubectl port-forward`.
Résultat : 760 requêtes sur 760 en erreur de connexion, API Kubernetes injoignable pendant
6 minutes, KEDA, kube-state-metrics, controller-manager et scheduler en redémarrage en boucle.

Diagnostic (mesuré, pas supposé) :
- Windows : 0,24 Go libres. La VM WSL avait engagé ses 5 Go (dont 2,7 Go de cache disque)
  mais n'en gardait que 0,7 Go en RAM : Windows paginait la VM sur disque.
- Dans les nœuds : load average ~60 pour 6 vCPU, 40 % du temps CPU dans le noyau.
- Le port-forward faisait passer chaque requête par kube-apiserver, déjà affamé.

Décisions :
1. Les mesures se font dans **GitHub Codespaces** (4 cœurs, 16 Go, `.devcontainer/`) ; le
   poste de 8 Go sert au développement.
2. Le générateur de charge tourne **dans le cluster** (`autoscaling/load-job.yaml`) : le trafic
   passe par le Service comme un vrai client, jamais par l'API Kubernetes.

## Révision : réplicas de 1 CPU en local
Le codespace a 4 cœurs. Avec des réplicas de 2 CPU, le 2e restait `Pending` (2,5 CPU déjà
réservés) : aucun autoscaling possible. L'overlay local passe à **1 CPU par réplica**
(`LLAMA_ARG_THREADS` suit `limits.cpu`) et le plafond à **3 réplicas**. La base reste à 2 CPU.

## Repli observé au démarrage
Juste après l'installation, la série de la gateway n'était pas encore dans Prometheus : la
requête KEDA ne renvoyait rien, KEDA a appliqué le repli (2 réplicas) et affiché une valeur de
4 (= 2 réplicas × cible 2). Comportement voulu (`ignoreNullValues: false`) : sans signal, on
sur-provisionne plutôt que de risquer la saturation.

## Mesures (Codespaces 4 cœurs / 16 Go, kind 1 worker, 2026-12-05, un seul essai)
Charge `make load-steps` : 1 utilisateur 60 s, 6 utilisateurs 300 s, 0 pendant 300 s ;
prompts variés, 128 tokens max ; générateur dans le cluster. 173 requêtes, **0 erreur**.

Chronologie (UTC, événements Kubernetes et relevé toutes les 5 s) :

| Instant | Événement |
|---|---|
| 11:33:53 | passage de 1 à 6 utilisateurs |
| 11:33:57 | HPA : 1 → 2 réplicas (+4 s) |
| 11:34:09 | 2e réplica prêt (+16 s) |
| 11:34:12 | HPA : 2 → 3 réplicas (+19 s) |
| 11:34:19 | 3e réplica prêt (+26 s) |
| 11:39:03 | fin de la charge |
| 11:41:58 | 3 → 2 (fenêtre de stabilisation de 180 s) |
| 11:42:58 | 2 → 1 (politique : −1 pod par minute) |

Latence de bout en bout (requêtes réussies) :

| Phase | Requêtes | p50 | p95 |
|---|---|---|---|
| 1 utilisateur, 1 réplica | 16 | 3,7 s | 5,1 s |
| 6 u., lancées dans les 30 premières s (montée) | 17 | 12,4 s | 23,4 s |
| 6 u., après 60 s (3 réplicas) | 125 | 10,7 s | 20,2 s |

Ce que ces chiffres montrent :
- **Réaction rapide ici** : la décision a pris 4 s (le pire cas théorique est d'environ 45 s :
  scrape 15 s + interrogation KEDA 15 s + cycle du HPA 15 s) et un pod est prêt en ~12 s car
  l'image est **déjà en cache sur l'unique worker**. Le début du pic n'est donc que peu
  dégradé (p95 23,4 s contre 20,2 s). **Conséquence pour l'étape f** : en local, le
  prédictif a peu de retard à rattraper ; son intérêt se mesure là où le démarrage est lent
  (image absente du nœud, ~62 s mesurés à l'étape b ; création de nœud sur GKE).
- **3 réplicas ne font pas 3 fois la capacité** : ~0,52 requête/s à 3 réplicas contre
  ~0,27 à 1 réplica et 1 utilisateur. Les réplicas partagent les 4 cœurs du codespace avec
  le reste du cluster, et 2 requêtes par réplica se partagent un seul thread.
- **Le CPU ne voit pas la file d'attente** : `llm:cpu_usage:ratio` reste entre 0,55 et 0,90
  pendant tout le palier, alors que la file (`llamacpp:requests_deferred`) varie de 0 à 4.
  C'est la justification mesurée du signal « requêtes en cours » plutôt que le CPU.
- Le p95 en régime (20,2 s) dépasse le seuil de l'alerte `LLMLatencyP95High` (20 s) : avec
  des réplicas de 1 CPU, 6 utilisateurs simultanés sont la limite de ce plafond local.

Limites : un seul essai, 4 cœurs partagés, modèle 0.5B. Les chiffres valident le mécanisme,
pas une capacité de production.
