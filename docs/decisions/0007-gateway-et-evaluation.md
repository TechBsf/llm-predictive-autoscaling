# ADR 0007 : gateway, métriques LLM et évaluation versionnée

**Statut :** accepté (étape d)

## Gateway
Un service FastAPI placé devant le serveur LLM, compatible avec l'API OpenAI.

- **Mesure ce que l'utilisateur vit** : temps avant le premier token (TTFT), durée de bout
  en bout, tokens/s, longueur des réponses, requêtes en cours. llama.cpp n'expose que des
  compteurs et des moyennes ; la gateway fournit les **histogrammes** nécessaires aux p95.
- **Toujours en streaming vers le backend**, même si le client veut une réponse complète :
  sans streaming, impossible de savoir quand arrive le premier token.
- **Nombre de tokens exact** : `stream_options.include_usage` (supporté par llama.cpp et
  vLLM) ; à défaut, le nombre de chunks sert d'approximation.
- **Durée observée sur les requêtes réussies uniquement** : les erreurs sont comptées à part
  (`llm_requests_total{status=...}`) et ne faussent pas le p95.
- **Labels limités** (modèle, version de prompt, statut) : pas d'explosion de cardinalité.
- **Sondes distinctes** : liveness sur `/healthz` (le processus répond), readiness sur
  `/readyz` (le LLM est prêt). Si le LLM tombe, redémarrer la gateway ne réparerait rien.
- Le serveur LLM reste un simple moteur, remplaçable par vLLM sur GKE sans changer le client.

## Versions de prompts
- `prompts/vN/system.yaml`, immuables ; toutes les versions sont dans l'image de la gateway.
- La version active est choisie par `PROMPT_VERSION` : la changer déclenche un rollout,
  `make rollback` revient à la précédente, comme pour le modèle (ADR 0002).
- Une version inconnue fait échouer le démarrage : un mauvais déploiement ne devient jamais prêt.

## Évaluation
- 25 questions, 5 catégories, vérifications **déterministes** (mots attendus, regex, JSON,
  nombre de mots...) : pas de LLM juge, donc pas de seconde source d'aléa ni de coût.
- Température 0 et graine fixe ; l'évaluation passe par la gateway, donc elle note la
  combinaison réellement servie (modèle + prompt).
- **Porte de qualité sur le total ET par catégorie** (`eval/thresholds.yaml`).

### Constat qui justifie la porte par catégorie (cluster kind, 2026-12-05)
| | prompt v1 | prompt v2 |
|---|---|---|
| Total | 17/25 | 17/25 |
| format | 2/6 | 4/6 |
| calcul | 5/5 | 3/5 |
| latence p50 par question | 0,94 s | 0,53 s |
| porte de qualité | OK | **échec (calcul 3/5 < 80 %)** |

v2 impose des réponses réduites au format demandé : le format progresse et les réponses,
plus courtes, sont plus rapides, mais le modèle n'écrit plus son raisonnement avant le
résultat et le calcul régresse. Le total identique masquait cette régression ; la porte par
catégorie la bloque (code de sortie 1, donc CI en échec).

Cycle complet vérifié dans le cluster : passage à v2 (rollout en 16 s), évaluation bloquée
par la porte, `rollout undo` vers v1 (8 s), puis `kubectl apply` pour réaligner sur Git.

### Reproductibilité
Deux évaluations successives de v1 : scores identiques (17/25, mêmes catégories) et 24/25
réponses identiques mot pour mot. La seule différence (consigne-02) est au-delà du 40e
caractère et ne change pas le verdict. Même à température 0, llama.cpp n'est pas
parfaitement déterministe (réutilisation du cache de prompt, regroupement des requêtes) :
d'où la marge d'une question par catégorie dans les seuils.

### Mesures invalidées
Une première série (latences p50 de 6,1 s et 3,2 s, premières requêtes à plus de 75 s) a été
faite alors que Windows manquait de RAM et paginait la VM WSL (voir ADR 0004). Les scores
étaient corrects, mais les latences étaient faussées d'un facteur ~6 ; elles sont écartées.
Leçon : vérifier la mémoire libre de l'hôte avant toute mesure de performance.

### Premières valeurs dans Prometheus (trafic des évaluations, pas un test de charge)
p95 de bout en bout 2,6 s, TTFT p95 0,9 s, vitesse de génération p50 ~21 tokens/s,
longueur p50 des réponses ~10 tokens. Valeurs issues d'histogrammes (interpolées par
bucket) : ordres de grandeur, pas des mesures de capacité (étape h).

### Erreur corrigée dans le jeu d'évaluation
Le modèle répondait « Tokio » (orthographe française correcte) et la vérification
n'acceptait que « Tokyo » : faux négatif corrigé avant toute mesure de référence.
