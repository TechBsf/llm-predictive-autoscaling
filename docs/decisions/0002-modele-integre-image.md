# ADR 0002 : modèle intégré à l'image, version = tag

**Statut :** accepté (étape a)

## Contexte
Il faut versionner le modèle et pouvoir revenir en arrière rapidement.

## Options
1. **Poids dans l'image** (téléchargés au build, vérifiés par SHA-256).
2. Poids sur un volume (PVC) ou téléchargés au démarrage par un initContainer.

## Décision
Option 1 pour les petits modèles (0.5B à 1.5B, 0,5 à 1,1 Go).

- Artefact **immuable** : un tag d'image = un modèle précis (commit Hugging Face + SHA-256).
- Retour arrière = `kubectl rollout undo` ou changement de tag, sans état externe.
- Aucune dépendance à Hugging Face au démarrage du pod.
- Le build échoue si le fichier téléchargé ne correspond pas à l'empreinte du registre.

## Conséquences
- Image plus lourde, donc **temps de pull plus long au démarrage à froid** : c'est à mesurer,
  et c'est justement ce délai que l'autoscaling prédictif doit anticiper.
- Pour le 7B en phase 2 (plusieurs Go), cette décision sera réévaluée
  (cache sur le nœud ou téléchargement depuis un bucket GCS).
