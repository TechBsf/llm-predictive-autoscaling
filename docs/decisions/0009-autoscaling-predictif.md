# ADR 0009 : autoscaling prédictif et hybride

**Statut :** accepté (étape f)

## Point de départ : pourquoi le modèle du projet 1 n'est pas branché tel quel
Le projet 1 ([cloud-node-saturation-mlops](LIEN_PROJET_1)) sert une **LinearRegression** (sa
porte de promotion a rejeté XGBoost, gain de RMSE < 1 %) qui calcule un score de risque à
partir de la télémétrie **actuelle**, entraînée sur des données synthétiques. Il n'a pas
d'horizon : branché dans l'autoscaler, ce serait du réactif sous un autre nom. On reprend donc
sa **méthode** (baseline, candidats, porte de promotion, métadonnées, variables partagées
entraînement / service), appliquée à un vrai problème de prévision, sur des données mesurées
dans ce cluster.

## Ce qu'on prédit
- La **charge** (requêtes en cours à la gateway, moyennée sur 1 min) **dans H = 90 s**.
- H couvre le délai à masquer : démarrage d'un pod (60 s simulés + ~12 s de chargement)
  et décision KEDA / HPA (jusqu'à ~30 s).
- Générateur en **boucle fermée** : la charge mesure la demande (nombre d'utilisateurs actifs)
  quel que soit le nombre de réplicas, donc la cible ne dépend pas de la décision qu'elle
  pilote. Avec un trafic en boucle ouverte, on prédirait le débit d'arrivée et on le
  convertirait en concurrence (loi de Little : concurrence = débit × durée).

## Charge simulée, et ce qu'elle ne prouve pas
« Journée » compressée en 15 min (creux, montée, pic, creux de midi, second pic, descente),
fonction de l'heure (temps Unix modulo 15 min), avec bruit et **pics aléatoires** de +2
utilisateurs pendant 60 s. La saisonnalité est **simulée et parfaitement régulière** : elle
représente le cas favorable au prédictif (trafic quotidien). Les pics, eux, sont imprévisibles
par construction : c'est ce que le mode hybride doit couvrir.

## Modèle (predictor/)
- Variables (`features.py`, partagé entraînement / service) : charge actuelle, retards de
  15 s à 4 min, variations sur 1 et 2 min, moyenne et max sur 5 min, phase du cycle
  (sinus, cosinus) = « heure de la journée ».
- Découpage **chronologique** (validation = derniers 25 %) : un découpage aléatoire ferait voir
  le futur au modèle.
- Baseline **persistance** (« dans 90 s comme maintenant ») = l'hypothèse du réactif.
- Candidats : LinearRegression ; XGBoost retenu seulement s'il gagne ≥ 1 % de MAE sur la
  linéaire (règle de simplicité du projet 1).
- **Porte de promotion** : ≥ 10 % de MAE en moins que la persistance, sinon aucun modèle n'est
  écrit (code de sortie 1). Mesures complémentaires : taux de sous-provisionnement (la
  prévision aurait donné trop peu de réplicas) et réplicas en trop.
- Sérialisation sans pickle (coefficients JSON ou format natif XGBoost), version immuable,
  intégrée à l'image ; `MODEL_VERSION` choisit la version servie (rollback = rollout undo).

## Service et déclenchement
- `predictor` interroge Prometheus toutes les 15 s et publie `llm_predicted_inflight`.
- En cas d'échec, la série est **retirée** (pas de valeur périmée) : KEDA passe en repli
  (2 réplicas) et l'alerte `LLMPredictorStale` se déclenche.
- Prédictif : un déclencheur sur la prévision. Hybride : prévision + charge actuelle, le HPA
  prend le maximum. Mêmes bornes, fenêtres et cible que le réactif : seul le signal change.
- Suivi : `llm:predictor_abs_error:h90` compare la prévision d'il y a 90 s à la charge réelle.

## Démarrage à froid simulé
En local, un pod est prêt en ~12 s (image en cache) : presque rien à anticiper. L'overlay
`k8s/overlays/local-coldstart` ajoute un initContainer `sleep 60`, ordre de grandeur du
démarrage sur un nœud sans l'image (~62 s mesurés à l'étape b). **C'est une simulation** ;
la mesure réelle du gain se fera sur GKE (étape j).

## Entraînement
Données : `make load` profil journée, graine 1, 60 min (4 cycles), 1462 requêtes, 0 erreur.
Après construction des variables : 162 exemples d'entraînement, 54 de validation.

| Modèle | MAE (validation) | Sous-provisionnement |
|---|---|---|
| Persistance | 1,389 | 27,8 % |
| LinearRegression | 0,604 | 9,3 % |
| XGBoost | 0,442 | 13,0 % |

J'ai retenu XGBoost (26,8 % de MAE en moins que la linéaire, 68,2 % de moins que la
persistance, donc la porte de promotion passe). Mais il sous-provisionne plus souvent que la
linéaire : sa MAE est meilleure en moyenne, il se trompe plus souvent du mauvais côté. Pour un
autoscaler c'est le mauvais côté. Une perte asymétrique (ou une régression quantile) serait
l'amélioration logique.

## Résultats
Codespaces 4 cœurs / 16 Go, kind, réplicas de 1 CPU (max 3), démarrage à froid simulé de 60 s.
Même charge pour les trois modes : profil journée, graine 2, 30 min (2 cycles), alignée sur le
début d'un cycle. Un seul run par mode (2026-12-05). Fichier :
`loadtest/results/summary-autoscaling.csv` (`scripts/compare_runs.py`).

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
- Le prédictif réduit le p95 de 15 % (de 22 % sur les montées) et le temps en sous-capacité
  de 15,8 % à 5,8 %, pour 9 % de réplicas-secondes en plus.
- Le générateur est en boucle fermée : des réponses plus rapides donnent plus de requêtes
  traitées. Rapporté à la requête, le coût est quasi identique (6,43 réplicas-secondes par
  requête en réactif, 6,39 en prédictif, 6,29 en hybride).
- L'hybride ne fait pas mieux que le prédictif ici. La prévision est presque toujours au-dessus
  de la charge actuelle, donc le maximum des deux est en général la prévision. L'écart entre
  les deux est dans le bruit d'un seul run.

## Ce que j'ai constaté en plus (limite du modèle)
Le premier essai de comparaison s'est arrêté : avant chaque mode, le script attendait le retour
à 1 réplica, et en mode prédictif ce retour n'arrivait jamais. Sans aucune charge, le modèle
prédisait 5,3 requêtes en cours parce que l'horloge du cycle indiquait un pic. Le modèle
s'appuie donc beaucoup sur la phase (l'heure) et pas assez sur la charge réelle. Si le trafic
disparaît (jour férié, panne en amont), le prédictif continue de payer 3 réplicas. J'ai corrigé
le script (retour à 1 réplica en réactif avant d'activer chaque mode). Pistes : réentraîner
avec des périodes sans trafic, ou plafonner la prévision quand la charge réelle reste à 0.

## Limites des mesures
- Un seul run par mode et une seule graine : pas d'intervalle de confiance.
- Le run réactif (13 h 17 UTC) et les deux autres (16 h 07) n'ont pas tourné au même moment
  sur une machine partagée.
- La saisonnalité est simulée et parfaitement régulière, c'est le cas favorable au prédictif.
- Le démarrage à froid est simulé (`sleep 60`).
- Le modèle n'a vu qu'une heure de données (4 cycles).
