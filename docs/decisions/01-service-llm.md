# 01. Servir le LLM : serveur, modèle, cluster, pod

Étapes a et b. Contrainte de départ : tout en local, CPU seulement, budget nul, sur un PC de
8 Go.

## Serveur : llama.cpp server
J'ai comparé trois options :
- Ollama : le plus simple, mais pas de métriques Prometheus et une API surtout propre à Ollama.
- vLLM : la référence sur GPU, mais lourd et lent sur CPU.
- llama.cpp server : `/metrics` natif, API compatible OpenAI, configuration par variables
  `LLAMA_ARG_*`, et `/health` renvoie 503 pendant le chargement du modèle (pratique pour les
  sondes).

J'ai pris llama.cpp. Comme la gateway et les tests parlent l'API OpenAI, passer à vLLM plus
tard ne changerait que le backend. Les noms de métriques diffèrent (`llamacpp:*` contre
`vllm:*`), c'est pour ça que les métriques importantes (TTFT, tokens/s) sont mesurées dans la
gateway.

## Modèle : Qwen2.5-0.5B, dans l'image
- Qwen2.5-0.5B-Instruct en Q4_K_M (~0,5 Go, Apache 2.0). Le 1.5B reste dans le registre pour
  des tests. Avec 8 Go, un plus gros modèle ne permettrait pas d'avoir 2 ou 3 réplicas, donc
  pas de vrai test de scaling. La qualité des réponses est limitée, le jeu d'évaluation en
  tient compte.
- Les poids sont téléchargés au build et vérifiés par SHA-256 (`models/registry.yaml`). Si
  l'empreinte ne correspond pas, le build échoue.
- Un tag d'image = un modèle précis. Revenir en arrière = `kubectl rollout undo`, sans état
  externe et sans dépendre de Hugging Face au démarrage du pod.
- Le prix : une image plus lourde, donc un démarrage plus lent sur un nœud qui ne l'a pas.
  C'est justement ce délai que l'autoscaling prédictif essaie d'anticiper. Pour un modèle de
  plusieurs Go il faudrait revoir ce choix (cache sur le nœud ou bucket).

## Cluster : kind avec un registre local
- kind plutôt que k3d : c'est du Kubernetes standard (kubeadm), plus proche de GKE.
- Registre local (`localhost:5001`) plutôt que `kind load docker-image`. Avec `kind load`
  l'image est déjà dans le nœud, le pod ne la tire jamais et le temps de démarrage mesuré est
  faux. Avec un registre, les nœuds tirent l'image comme en production.
- J'avais 2 workers au début. Sur mon PC, Windows paginait la VM WSL (une requête de 25 tokens
  a pris 760 s), donc je suis passé à 1 worker et j'ai activé `autoMemoryReclaim=gradual`.
  Mesures faites avec 2 workers et toujours valables : environ 62 s pour démarrer un pod sur
  un nœud qui doit tirer l'image (791 Mo), environ 13 s sur un nœud qui l'a déjà.
- Limite : les nœuds kind partagent les cœurs de la machine, ajouter des réplicas n'ajoute de
  la capacité que jusqu'à un certain point.

## Ressources et sondes du pod LLM
- Mesure (Qwen 0.5B, 2 requêtes parallèles de ~1 300 tokens) : ~140 Mio au repos, ~220 Mio en
  pointe hors fichier du modèle. Les poids sont lus par mmap et comptent dans le cgroup, donc
  limite = fichier (469 Mio) + pointe + marge = 768 Mio.
- requests = limits (QoS Guaranteed) : chaque réplica a une capacité fixe, donc N réplicas font
  à peu près N fois la capacité. Ça rend la comparaison des autoscalers lisible. C'est aussi
  ce qui a sauvé le pod LLM quand l'OOM killer a tué kube-apiserver (voir 02).
- `LLAMA_ARG_THREADS` est lu depuis `limits.cpu`, les deux ne peuvent pas diverger.
- startupProbe : jusqu'à 5 min pour charger le modèle. Liveness tolérante (6 échecs x 10 s) :
  sous charge `/health` ralentit, et redémarrer un pod saturé enlèverait de la capacité au
  pire moment.
- Arrêt propre : `preStop: sleep 15` (le pod sort des endpoints avant le SIGTERM) et 60 s de
  grâce pour finir les générations en cours.
- Mise à jour sans creux : `maxUnavailable: 0`, `maxSurge: 1`. `make rollback` fait un
  `rollout undo`, mais c'est un geste d'urgence : ensuite je remets Git en accord
  (`git revert` puis `make deploy`). Git reste la source de vérité.
