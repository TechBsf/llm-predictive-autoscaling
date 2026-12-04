# ADR 0005 : ressources, sondes et arrêt propre du pod LLM

**Statut :** accepté (étape b)

## Ressources : QoS Guaranteed, dimensionnée par mesure
- Mesure (2026-12-04, Qwen2.5-0.5B Q4_K_M, 2 requêtes parallèles de ~1 300 tokens) :
  ~140 Mio au repos, ~220 Mio en pointe hors pages de fichier, CPU plafonné à 2 cœurs.
- Les poids sont lus par mmap et comptent dans la mémoire du cgroup : la limite est
  fichier (469 Mio) + pointe + marge = **768 Mio**. Trop bas, le noyau relirait sans cesse
  le modèle sur disque.
- **requests = limits** (QoS Guaranteed) : chaque réplica a une capacité fixe, donc
  « N réplicas = N fois la capacité » ; c'est ce qui rend la comparaison des autoscalers lisible.
- `LLAMA_ARG_THREADS` est lu depuis `limits.cpu` (resourceFieldRef) : threads et CPU
  ne peuvent pas diverger.

## Sondes
- **startupProbe** : `/health` renvoie 503 pendant le chargement du modèle ; jusqu'à 5 min
  tolérées sans que la liveness n'intervienne.
- **readinessProbe** : retire le pod du Service s'il ne répond plus.
- **livenessProbe tolérante** (6 échecs x 10 s) : sous forte charge, `/health` ralentit.
  Redémarrer un pod saturé retirerait de la capacité au pire moment (défaillance en cascade).

## Arrêt propre
- `preStop: sleep 15` : le pod est retiré des endpoints du Service avant de recevoir SIGTERM,
  donc aucune nouvelle requête ne lui arrive pendant l'arrêt.
- `terminationGracePeriodSeconds: 60` : laisse finir les générations en cours lors d'un
  scale-down ou d'un changement de modèle.

## Mise à jour et retour arrière
- `maxUnavailable: 0`, `maxSurge: 1` : aucun creux de capacité pendant un changement de modèle.
- `revisionHistoryLimit: 5` + annotation `kubernetes.io/change-cause` (image et commit git) :
  `make rollback` revient à la révision précédente.
- **`rollout undo` est un geste d'urgence** : il rétablit le service en quelques secondes mais
  fait diverger le cluster de Git (kubectl l'indique par un avertissement). Ensuite, on remet
  Git en accord (`git revert` du changement fautif, puis `make deploy`). La source de vérité
  reste Git.

## Observé lors du test (2026-12-04, kind local)
- Démarrage d'un pod sur un nœud **sans l'image** : dominé par le pull (~62 s pour 791 Mo).
- Démarrage sur un nœud qui a **déjà l'image** : environ 13 s (rollback).
- Conséquence pour l'autoscaling : le délai à anticiper dépend du nœud choisi ; sur GKE,
  le streaming d'image ou une image préchargée sur les nœuds pourront réduire ce délai.
