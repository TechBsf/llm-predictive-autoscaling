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
- Plafond local : **2 réplicas**. Le worker kind a 6 CPU, un réplica en réserve 2 (QoS
  Guaranteed), le reste du cluster ~0,7 CPU : un 3e réplica resterait `Pending`.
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

## Mesures (Codespaces, kind)
`[À MESURER]` : délai entre le dépassement du seuil et la décision du HPA, délai jusqu'au
réplica prêt, latence p95 pendant la montée, CPU d'un réplica à 1 requête vs 2.
