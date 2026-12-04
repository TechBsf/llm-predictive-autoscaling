# ADR 0001 : llama.cpp server pour le serving local

**Statut :** accepté (étape a)

## Contexte
Phase 1 en local, CPU uniquement, budget nul. Il faut un serveur qui expose des métriques
exploitables par Prometheus et une API que l'on retrouvera sur GKE avec vLLM.

## Options
- **Ollama** : très simple, mais pas de endpoint Prometheus natif ; API propre à Ollama
  (une API compatible OpenAI existe mais reste secondaire).
- **llama.cpp server** : endpoint `/metrics` natif (`--metrics`), API compatible OpenAI,
  configuration complète par variables `LLAMA_ARG_*`, `/health` qui renvoie 503 pendant le
  chargement du modèle (utile pour la readiness probe).
- **vLLM en CPU** : possible mais lourd et lent sur CPU ; réservé au GPU en phase 2.

## Décision
llama.cpp server. Le client (gateway, tests, Locust) parle l'API OpenAI : le même code
fonctionnera contre vLLM sur GKE, seul le backend change.

## Conséquences
- Les noms de métriques diffèrent entre llama.cpp (`llamacpp:*`) et vLLM (`vllm:*`) :
  les métriques métier (TTFT, tokens/s) seront mesurées dans la gateway pour être comparables.
- `LLAMA_ARG_THREADS` doit être aligné sur la limite CPU du conteneur.
