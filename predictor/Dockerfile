# Service de prévision de charge. Contexte de build : racine du dépôt (voir .dockerignore).
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    MODELS_DIR=/app/models

WORKDIR /app
COPY predictor/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY predictor/src/ src/
# Toutes les versions de modèle sont dans l'image ; MODEL_VERSION choisit la version servie
# (changer de version = rollout, rollback = revenir à la précédente, comme les prompts).
COPY predictor/models/ models/

USER 10001
EXPOSE 8000
CMD ["python", "-m", "predictor.service"]
