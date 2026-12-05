# 03. Autoscaling réactif, prédictif et hybride

Étapes e et f. L'idée du projet : un pod LLM est lent à démarrer, donc attendre la saturation
pour ajouter un pod arrive trop tard. Est-ce qu'anticiper la charge fait mieux ?

## Mécanisme commun : KEDA
- KEDA crée un HPA standard (`keda-hpa-llm-server`) et lui donne une métrique calculée par une
  requête Prometheus. Les règles de scaling restent celles de Kubernetes.
- Les trois modes utilisent le même ScaledObject, seule la requête change. Réactif : la
  charge actuelle. Prédictif : la charge prévue. Hybride : les deux, le HPA prend le maximum.
  Un seul paramètre change, la comparaison est équitable.
- J'ai écarté prometheus-adapter : même résultat, mais une configuration plus opaque et pas de
  repli intégré si Prometheus tombe.

## Signal : les requêtes en cours, pas le CPU
llama.cpp prend tout son CPU dès qu'une seule requête tourne. Le CPU ne fait pas la différence
entre 1 requête et 10 en attente. Mesuré : le CPU est resté entre 0,55 et 0,90 pendant que la
file variait de 0 à 4. J'utilise donc `sum(llm_gateway_inflight_requests)`, mesuré à la
gateway, avec une cible de 2 par réplica (= `LLAMA_ARG_N_PARALLEL`, les slots de llama.cpp).

## Réglages
- Montée : pas de stabilisation, +1 pod toutes les 15 s.
- Descente : 180 s de stabilisation, puis -1 pod par minute, pour éviter le yo-yo.
- `pollingInterval` 15 s, comme le scrape.
- Repli : après 3 échecs de Prometheus, 2 réplicas. Je l'ai vu au démarrage, quand la série
  n'existait pas encore : KEDA affichait 4 (2 réplicas x cible 2). Sans signal, je préfère
  payer un peu trop que saturer.
- Local : réplicas de 1 CPU, 3 au maximum (codespace de 4 cœurs, avec 2 CPU le 2e réplica
  restait Pending).
- Alerte `LLMAutoscalerAtMax` : HPA au plafond avec une file d'attente pendant 5 min.

Deux corrections que j'ai dû faire :
1. Enlever `replicas` du Deployment, sinon chaque `kubectl apply` remet la valeur du fichier
   et se bat avec le HPA.
2. Couper le keep-alive entre la gateway et le LLM. kube-proxy répartit les connexions, pas
   les requêtes : avec des connexions réutilisées, le nouveau réplica ne recevait presque
   rien. Une connexion par requête coûte ~1 ms, une réponse plusieurs secondes.

## Où mesurer
Premier essai sur mon PC : 760 requêtes sur 760 en erreur, API Kubernetes injoignable 6 min.
Windows n'avait plus que 0,24 Go libres et paginait la VM WSL (load average ~60 dans les
nœuds), et le port-forward faisait passer chaque requête par kube-apiserver. J'ai donc :
- fait les mesures dans GitHub Codespaces (4 cœurs, 16 Go, `.devcontainer/`) ;
- lancé le générateur de charge dans le cluster (`autoscaling/load-job.yaml`), pour que le
  trafic passe par le Service comme un vrai client.

## Réactif seul (Codespaces, 2026-12-05, un essai)
1 utilisateur 60 s, puis 6 pendant 300 s, puis 0. 173 requêtes, 0 erreur.

| Instant | Événement |
|---|---|
| 11:33:53 | passage de 1 à 6 utilisateurs |
| 11:33:57 | HPA 1 -> 2 (+4 s) |
| 11:34:09 | 2e réplica prêt (+16 s) |
| 11:34:12 | HPA 2 -> 3 (+19 s) |
| 11:34:19 | 3e réplica prêt (+26 s) |
| 11:39:03 | fin de la charge |
| 11:41:58 | 3 -> 2 (après 180 s de stabilisation) |
| 11:42:58 | 2 -> 1 |

| Phase | Requêtes | p50 | p95 |
|---|---|---|---|
| 1 utilisateur, 1 réplica | 16 | 3,7 s | 5,1 s |
| 6 u., 30 premières secondes | 17 | 12,4 s | 23,4 s |
| 6 u., après 60 s (3 réplicas) | 125 | 10,7 s | 20,2 s |

Ici le réactif est rapide parce que l'image est déjà en cache (pod prêt en ~12 s). Il n'y a
presque rien à anticiper, d'où le démarrage à froid simulé pour la suite. Autre constat : 3
réplicas ne font pas 3 fois le débit (~0,52 requête/s contre ~0,27 avec 1 réplica), ils
partagent les 4 cœurs du codespace.

## Prédictif

### Lien avec mon projet 1
Je me suis basé sur [cloud-node-saturation-mlops](https://github.com/TechBsf/cloud-node-saturation-mlops). Son modèle donne un score de
risque à partir de la télémétrie actuelle, sans horizon : branché ici, ce serait du réactif
sous un autre nom. J'ai repris la méthode (baseline, candidats, porte de promotion,
métadonnées, mêmes variables à l'entraînement et en service), pas le modèle.

### Ce que je prédis
La charge (requêtes en cours, moyenne sur 1 min) dans 90 s. 90 s couvre le démarrage d'un pod
(60 s simulés + ~12 s) et le temps de décision KEDA/HPA. Le générateur est en boucle fermée :
la charge reflète le nombre d'utilisateurs, quel que soit le nombre de réplicas. Avec du trafic
en boucle ouverte, il faudrait prédire le débit et le convertir en concurrence (loi de Little).

### Charge simulée
Une journée compressée en 15 min (creux, montée, pic, creux de midi, second pic, descente),
avec du bruit et des pics aléatoires de +2 utilisateurs pendant 60 s. Le cycle est
parfaitement régulier, c'est le cas favorable au prédictif. Les pics aléatoires sont
imprévisibles exprès, c'est ce que l'hybride doit rattraper.

### Modèle (`predictor/`)
- Variables (`features.py`, partagé entre entraînement et service) : charge actuelle, retards
  de 15 s à 4 min, variations sur 1 et 2 min, moyenne et max sur 5 min, phase du cycle
  (sinus et cosinus, l'heure de la journée).
- Découpage chronologique (les derniers 25 % en validation), sinon le modèle voit le futur.
- Baseline : persistance (dans 90 s comme maintenant), c'est l'hypothèse du réactif.
- LinearRegression, et XGBoost seulement s'il gagne au moins 1 % de MAE sur la linéaire.
- Porte : au moins 10 % de MAE en moins que la persistance, sinon rien n'est écrit (code 1).
- Pas de pickle (coefficients JSON ou format natif XGBoost). Les versions sont dans l'image et
  `MODEL_VERSION` choisit celle servie.
- Le service `predictor` interroge Prometheus toutes les 15 s et publie
  `llm_predicted_inflight`. S'il échoue, il retire la série au lieu de garder une vieille
  valeur : KEDA passe en repli et l'alerte `LLMPredictorStale` se déclenche.

Démarrage à froid simulé : en local un pod est prêt en ~12 s. L'overlay
`k8s/overlays/local-coldstart` ajoute un initContainer `sleep 60`, l'ordre de grandeur d'un
nœud sans l'image (~62 s mesurés). C'est une simulation.

### Entraînement
Profil journée, graine 1, 60 min (4 cycles), 1462 requêtes, 0 erreur. 162 exemples
d'entraînement, 54 de validation.

| Modèle | MAE (validation) | Sous-provisionnement |
|---|---|---|
| Persistance | 1,389 | 27,8 % |
| LinearRegression | 0,604 | 9,3 % |
| XGBoost | 0,442 | 13,0 % |

XGBoost est retenu (26,8 % de MAE en moins que la linéaire, 68,2 % de moins que la
persistance). Mais il sous-provisionne plus souvent que la linéaire : meilleur en moyenne, il
se trompe plus souvent du mauvais côté pour un autoscaler. Une perte asymétrique (ou une
régression quantile) serait l'amélioration logique.

## Comparaison des trois modes
Codespaces 4 cœurs / 16 Go, réplicas de 1 CPU (max 3), démarrage à froid simulé de 60 s. Même
charge pour les trois : profil journée, graine 2, 30 min, alignée sur le début d'un cycle. Un
seul run par mode (2026-12-05). Fichier : `loadtest/results/summary-autoscaling.csv`.

| | Réactif | Prédictif | Hybride |
|---|---|---|---|
| Requêtes (0 erreur) | 693 | 761 | 782 |
| Latence p50 | 8,4 s | 7,79 s | 7,51 s |
| Latence p95 | 21,59 s | 18,27 s | 18,26 s |
| p95 des requêtes lancées pendant une montée | 23,56 s | 18,46 s | 19,24 s |
| Requêtes au-delà de 20 s | 6,5 % | 2,4 % | 3,2 % |
| Temps en sous-capacité | 15,8 % | 5,8 % | 6,7 % |
| Réplicas-secondes | 4455 | 4860 | 4920 |
| Réplicas en moyenne | 2,48 | 2,70 | 2,73 |

Ce que j'en retiens :
- Le prédictif baisse le p95 de 15 % (de 22 % sur les montées) et le temps en sous-capacité de
  15,8 % à 5,8 %, pour 9 % de réplicas-secondes en plus.
- Boucle fermée : des réponses plus rapides donnent plus de requêtes traitées. Par requête, le
  coût est presque le même (6,43 réplicas-secondes en réactif, 6,39 en prédictif, 6,29 en
  hybride).
- L'hybride ne fait pas mieux que le prédictif ici. La prévision est presque toujours au-dessus
  de la charge actuelle, donc le maximum des deux est en général la prévision. L'écart est
  dans le bruit d'un seul run.

### Limite du modèle, découverte par accident
Mon premier essai de comparaison s'est arrêté : avant chaque mode, le script attendait le
retour à 1 réplica, et en prédictif ça n'arrivait jamais. Sans aucune charge, le modèle
prédisait 5,3 requêtes en cours parce que l'horloge du cycle indiquait un pic. Il s'appuie
beaucoup sur l'heure et pas assez sur la charge réelle. Si le trafic disparaît (jour férié,
panne en amont), le prédictif continue de payer 3 réplicas. J'ai corrigé le script (retour à 1
réplica en réactif avant chaque mode). Pistes : entraîner avec des périodes sans trafic, ou
plafonner la prévision quand la charge réelle reste à 0.

### Limites des mesures
- Un seul run par mode et une seule graine, pas d'intervalle de confiance.
- Le réactif (13 h 17 UTC) et les deux autres (16 h 07) n'ont pas tourné au même moment, sur
  une machine partagée.
- Cycle simulé et parfaitement régulier, le cas favorable au prédictif.
- Démarrage à froid simulé (`sleep 60`).
- Le modèle n'a vu qu'une heure de données.
