# Gateway LLM. Contexte de build = racine du dépôt (pour copier prompts/).
#   docker build -f services/gateway/Dockerfile -t gateway:<version> .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    PROMPTS_DIR=/app/prompts

WORKDIR /app
COPY services/gateway/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY services/gateway/src/ src/
# Toutes les versions de prompts sont dans l'image ; la version active est choisie
# par la variable PROMPT_VERSION (changer = rollout, revenir = rollout undo).
COPY prompts/ prompts/

USER 10001
EXPOSE 8000
CMD ["uvicorn", "gateway.main:app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
