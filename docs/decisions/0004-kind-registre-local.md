# ADR 0004 : kind avec registre local plutôt que `kind load`

**Statut :** accepté (étape b)

## Contexte
Il faut un cluster local proche de GKE, et l'autoscaling prédictif repose sur une hypothèse :
démarrer un pod LLM est lent. Ce délai doit donc être réaliste en local.

## Options
- **kind vs k3d** : kind exécute Kubernetes standard (kubeadm), c'est l'outil de la CI de
  Kubernetes lui-même. k3d (k3s) est plus léger mais s'éloigne de GKE.
- **`kind load docker-image`** : copie l'image dans chaque nœud. Le pod ne tire jamais l'image,
  donc le démarrage à froid mesuré est irréaliste.
- **Registre local** (`localhost:5001`, procédure officielle kind) : les nœuds tirent l'image
  comme sur GKE avec Artifact Registry.

## Décision
kind (1 control-plane + 2 workers étiquetés `workload=llm`) avec registre local.

## Conséquences
- Le premier pod d'un nœud paie le pull de l'image ; les suivants profitent du cache du nœud,
  comme sur GKE. Les deux cas devront être mesurés séparément.
- Les nœuds kind partagent les cœurs physiques de la machine : chaque nœud annonce tous les
  CPU de la VM Docker. Le scheduler croit donc disposer de plus de CPU qu'il n'y en a ;
  le nombre maximal de réplicas sera plafonné en conséquence (limite à documenter).
