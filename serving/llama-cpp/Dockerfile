# Serveur LLM : llama.cpp server (CPU) + un modèle GGUF intégré à l'image.
# Le tag de l'image est l'identifiant du modèle dans models/registry.yaml,
# donc changer de modèle ou revenir en arrière = changer de tag.
#
# Construire via `make build-llm` (les --build-arg viennent du registre).

# Image officielle llama.cpp épinglée par digest (tag "server" au 2026-12-04).
ARG LLAMA_CPP_IMAGE=ghcr.io/ggml-org/llama.cpp:server@sha256:274fd90110965ee3c3bf519894745d139eb537c2ea045225c86a9fec8601a21c

# --- Étape 1 : téléchargement vérifié du modèle -------------------------------
FROM alpine:3.20 AS model
ARG MODEL_REPO
ARG MODEL_REVISION
ARG MODEL_FILE
ARG MODEL_SHA256
RUN test -n "$MODEL_REPO" && test -n "$MODEL_REVISION" && test -n "$MODEL_FILE" && test -n "$MODEL_SHA256" \
    || { echo "Arguments de build manquants : utilisez 'make build-llm'" >&2; exit 1; }
RUN apk add --no-cache curl \
 && curl -fSL --retry 3 -o /model.gguf \
      "https://huggingface.co/${MODEL_REPO}/resolve/${MODEL_REVISION}/${MODEL_FILE}" \
 && echo "${MODEL_SHA256}  /model.gguf" | sha256sum -c -

# --- Étape 2 : image finale ---------------------------------------------------
FROM ${LLAMA_CPP_IMAGE}
ARG MODEL_ID
ARG MODEL_REPO
ARG MODEL_REVISION
ARG MODEL_SHA256

# Pas de --chmod ici : BuildKit l'appliquerait aussi au dossier /models créé au passage
# (0444 sans bit x = dossier non traversable par l'utilisateur non root).
COPY --from=model /model.gguf /models/model.gguf

# Configuration par variables d'environnement (llama-server lit LLAMA_ARG_*) :
# Kubernetes pourra les surcharger sans reconstruire l'image.
# THREADS doit correspondre à la limite CPU du conteneur, sinon les threads
# se battent pour les mêmes cœurs et la latence se dégrade.
ENV LLAMA_ARG_MODEL=/models/model.gguf \
    LLAMA_ARG_ALIAS=${MODEL_ID} \
    LLAMA_ARG_HOST=0.0.0.0 \
    LLAMA_ARG_PORT=8080 \
    LLAMA_ARG_CTX_SIZE=4096 \
    LLAMA_ARG_N_PARALLEL=2 \
    LLAMA_ARG_THREADS=2 \
    LLAMA_ARG_ENDPOINT_METRICS=1

LABEL org.opencontainers.image.title="llm-server" \
      org.opencontainers.image.description="llama.cpp server avec modèle ${MODEL_ID}" \
      ai.model.id="${MODEL_ID}" \
      ai.model.repo="${MODEL_REPO}" \
      ai.model.revision="${MODEL_REVISION}" \
      ai.model.sha256="${MODEL_SHA256}"

# Utilisateur non root (exigé plus tard par le securityContext Kubernetes).
USER 10001
EXPOSE 8080
