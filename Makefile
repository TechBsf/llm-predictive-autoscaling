# Point d'entrée unique du projet. Prévu pour Linux / WSL2 (bash) et la CI.
SHELL := bash
.SHELLFLAGS := -eu -o pipefail -c
.DEFAULT_GOAL := help

VENV ?= .venv
PY ?= $(VENV)/bin/python

# Modèle servi : identifiant de models/registry.yaml (défaut du registre si vide).
MODEL ?= $(shell $(PY) scripts/model_registry.py default)
LLM_IMAGE ?= llm-server:$(MODEL)
LLM_CONTAINER ?= llm-server
LLM_PORT ?= 8080
# Ressources du conteneur local : THREADS doit suivre CPUS.
LLM_CPUS ?= 2
LLM_MEMORY ?= 2g

# Kubernetes local (kind + registre localhost:5001)
KIND ?= kind
KUBECTL ?= kubectl
NS ?= llm
REGISTRY ?= localhost:5001
OVERLAY ?= k8s/overlays/local

# Gateway et évaluation
GATEWAY_VERSION ?= $(shell cat services/gateway/VERSION)
GATEWAY_IMAGE ?= gateway:$(GATEWAY_VERSION)
PROMPT_VERSION ?= v1
GATEWAY_PORT ?= 8000
EVAL_THRESHOLDS ?= eval/thresholds.yaml

# Monitoring (kube-prometheus-stack, version épinglée)
HELM ?= helm
KPS_VERSION ?= 94.5.0
MON_NS ?= monitoring
PROM_IMAGE ?= quay.io/prometheus/prometheus:v3.16.0

# Autoscaling (KEDA, version épinglée). MODE = reactive | predictive | hybrid (étape f).
KEDA_VERSION ?= 2.21.1
MODE ?= reactive
# Charge (scripts/loadgen.py, exécuté dans le cluster). RUN = nom des fichiers de résultats.
LOAD_ARGS ?= --profile steps --steps 1:60,6:300,0:300
RUN ?= run-$(shell date -u +%Y%m%dT%H%M%SZ)

# Prévision (étape f)
PREDICTOR_VERSION ?= $(shell cat predictor/VERSION)
PREDICTOR_IMAGE ?= predictor:$(PREDICTOR_VERSION)
HORIZON ?= 90
PERIOD ?= 900
# Profil « journée » : 4 cycles de 15 min ; SEED change le bruit et les pics.
DAY_ARGS ?= --profile day --period $(PERIOD) --duration 3600

.PHONY: help venv lint fmt test build-llm run-llm wait-llm smoke logs-llm stop-llm \
	cluster-up cluster-down push-llm deploy k8s-status k8s-smoke rollout-history rollback \
	monitoring-up monitoring-down test-alerts grafana grafana-password prometheus-ui alerts \
	build-gateway push-gateway run-stack stop-stack eval k8s-eval \
	keda-up keda-down autoscaling autoscaling-off hpa-status load \
	build-predictor push-predictor predictor-deploy collect train compare

help: ## Affiche cette aide
	@grep -E '^[a-zA-Z_-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-12s %s\n", $$1, $$2}'

venv: ## Crée l'environnement Python de dev
	python3 -m venv $(VENV)
	$(PY) -m pip install -q --upgrade pip
	$(PY) -m pip install -q -r requirements-dev.txt

lint: ## Lint et vérification du format (ruff)
	$(PY) -m ruff check .
	$(PY) -m ruff format --check .

fmt: ## Formate le code
	$(PY) -m ruff format .
	$(PY) -m ruff check --fix .

test: ## Tests unitaires
	$(PY) -m pytest -q

build-llm: ## Construit l'image du serveur LLM (MODEL=<id> pour changer)
	docker build $$($(PY) scripts/model_registry.py build-args $(MODEL)) \
		-t $(LLM_IMAGE) serving/llama-cpp

run-llm: ## Démarre le serveur LLM en local et attend qu'il soit prêt
	-docker rm -f $(LLM_CONTAINER) >/dev/null 2>&1
	docker run -d --name $(LLM_CONTAINER) -p $(LLM_PORT):8080 \
		--cpus $(LLM_CPUS) --memory $(LLM_MEMORY) -e LLAMA_ARG_THREADS=$(LLM_CPUS) \
		$(LLM_IMAGE)
	$(MAKE) --no-print-directory wait-llm

wait-llm: ## Attend que /health réponde 200 (120 s max)
	@for i in $$(seq 1 60); do \
		if curl -fs http://localhost:$(LLM_PORT)/health >/dev/null; then \
			echo "llm-server prêt après ~$$((i*2)) s"; exit 0; fi; sleep 2; done; \
	echo "llm-server pas prêt après 120 s" >&2; docker logs --tail 50 $(LLM_CONTAINER); exit 1

smoke: ## Smoke tests contre le serveur démarré
	LLM_BASE_URL=http://localhost:$(LLM_PORT) EXPECTED_MODEL_ID=$(MODEL) \
		$(PY) -m pytest -q -m smoke tests/smoke

logs-llm: ## Logs du serveur LLM
	docker logs -f $(LLM_CONTAINER)

stop-llm: ## Arrête et supprime le conteneur
	-docker rm -f $(LLM_CONTAINER)

# --- Gateway et évaluation -----------------------------------------------------

build-gateway: ## Construit l'image de la gateway (tag = services/gateway/VERSION)
	docker build -f services/gateway/Dockerfile -t $(GATEWAY_IMAGE) .

run-stack: ## LLM + gateway en Docker sur un réseau dédié (PROMPT_VERSION=v1|v2)
	-docker rm -f $(LLM_CONTAINER) gateway >/dev/null 2>&1
	docker network create llmnet >/dev/null 2>&1 || true
	docker run -d --name $(LLM_CONTAINER) --network llmnet --cpus $(LLM_CPUS) --memory 768m \
		-e LLAMA_ARG_THREADS=$(LLM_CPUS) $(LLM_IMAGE)
	docker run -d --name gateway --network llmnet -p $(GATEWAY_PORT):8000 \
		-e LLM_BACKEND_URL=http://$(LLM_CONTAINER):8080 -e PROMPT_VERSION=$(PROMPT_VERSION) \
		$(GATEWAY_IMAGE)
	@for i in $$(seq 1 90); do curl -fs localhost:$(GATEWAY_PORT)/readyz >/dev/null && \
		{ echo "stack prête (prompt $(PROMPT_VERSION))"; exit 0; }; sleep 2; done; \
		echo "stack pas prête" >&2; exit 1

stop-stack: ## Arrête LLM + gateway Docker
	-docker rm -f $(LLM_CONTAINER) gateway
	-docker network rm llmnet

eval: ## Évalue la gateway locale (porte de qualité : $(EVAL_THRESHOLDS))
	$(PY) eval/run_eval.py --url http://localhost:$(GATEWAY_PORT) --thresholds $(EVAL_THRESHOLDS)

k8s-eval: ## Évalue la gateway du cluster (port-forward)
	$(KUBECTL) -n $(NS) port-forward svc/gateway $(GATEWAY_PORT):8000 >/dev/null & PF=$$!; \
	trap "kill $$PF" EXIT; sleep 3; \
	$(PY) eval/run_eval.py --url http://localhost:$(GATEWAY_PORT) --thresholds $(EVAL_THRESHOLDS)

# --- Kubernetes local ----------------------------------------------------------

cluster-up: ## Crée le cluster kind + le registre local
	KIND=$(KIND) bash scripts/kind-up.sh

cluster-down: ## Supprime le cluster kind et le registre local
	KIND=$(KIND) bash scripts/kind-down.sh

push-llm: ## Pousse l'image llm-server:<MODEL> dans le registre local
	docker tag $(LLM_IMAGE) $(REGISTRY)/llm-server:$(MODEL)
	docker push -q $(REGISTRY)/llm-server:$(MODEL)

push-gateway: ## Pousse l'image de la gateway dans le registre local
	docker tag $(GATEWAY_IMAGE) $(REGISTRY)/$(GATEWAY_IMAGE)
	docker push -q $(REGISTRY)/$(GATEWAY_IMAGE)

deploy: ## Applique l'overlay et attend la fin du rollout
	$(KUBECTL) apply -k $(OVERLAY)
	$(KUBECTL) -n $(NS) annotate deploy/llm-server --overwrite \
		kubernetes.io/change-cause="image=$$($(KUBECTL) -n $(NS) get deploy/llm-server \
		-o jsonpath='{.spec.template.spec.containers[0].image}') git=$$(git rev-parse --short HEAD 2>/dev/null || echo none)"
	$(KUBECTL) -n $(NS) rollout status deploy/llm-server --timeout=300s
	$(KUBECTL) -n $(NS) rollout status deploy/gateway --timeout=200s

k8s-status: ## Pods, nœuds et image servie
	$(KUBECTL) -n $(NS) get deploy,pods,svc,pdb -o wide

k8s-smoke: ## Smoke tests à travers le Service (port-forward)
	$(KUBECTL) -n $(NS) port-forward svc/llm-server $(LLM_PORT):8080 >/dev/null & PF=$$!; \
	trap "kill $$PF" EXIT; sleep 3; \
	$(MAKE) --no-print-directory smoke MODEL=$$($(KUBECTL) -n $(NS) get deploy/llm-server \
		-o jsonpath='{.spec.template.spec.containers[0].image}' | cut -d: -f3)

rollout-history: ## Historique des révisions du Deployment
	$(KUBECTL) -n $(NS) rollout history deploy/llm-server

# Geste d'urgence : ensuite, remettre Git en accord (git revert + make deploy).
rollback: ## Revient à la révision précédente (REVISION=<n> pour une révision précise)
	$(KUBECTL) -n $(NS) rollout undo deploy/llm-server $(if $(REVISION),--to-revision=$(REVISION))
	$(KUBECTL) -n $(NS) rollout status deploy/llm-server --timeout=300s

# --- Monitoring ----------------------------------------------------------------

monitoring-up: ## Installe Prometheus, Grafana, Alertmanager + règles et dashboard du projet
	$(HELM) repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update >/dev/null
	$(HELM) upgrade --install kps prometheus-community/kube-prometheus-stack --version $(KPS_VERSION) \
		-n $(MON_NS) --create-namespace -f monitoring/helm/kube-prometheus-stack.values.yaml \
		--wait --timeout 15m
	$(KUBECTL) apply -k monitoring

monitoring-down: ## Désinstalle la stack de monitoring
	-$(KUBECTL) delete -k monitoring --ignore-not-found
	-$(HELM) uninstall kps -n $(MON_NS)

test-alerts: ## Tests unitaires des alertes (promtool, via Docker)
	$(PY) scripts/extract_rules.py monitoring/prometheus/llm-rules.yaml \
		monitoring/prometheus/tests/llm-rules.extracted.yaml
	docker run --rm -v "$(CURDIR)/monitoring/prometheus/tests:/tests" --entrypoint promtool \
		$(PROM_IMAGE) test rules /tests/llm-rules.test.yaml

check-manifests: ## Vérifie que les manifestes Kustomize se construisent (sans cluster)
	@for d in k8s/overlays/local k8s/overlays/local-coldstart monitoring; do \
		$(KUBECTL) kustomize $$d > /dev/null && echo "ok $$d" || exit 1; \
	done

grafana-password: ## Affiche le mot de passe admin Grafana (généré par le chart)
	@$(KUBECTL) -n $(MON_NS) get secret kps-grafana -o jsonpath='{.data.admin-password}' | base64 -d; echo

grafana: ## Grafana sur http://localhost:3000 (utilisateur admin)
	$(KUBECTL) -n $(MON_NS) port-forward svc/kps-grafana 3000:80

prometheus-ui: ## Prometheus sur http://localhost:9090
	$(KUBECTL) -n $(MON_NS) port-forward svc/kps-prometheus 9090:9090

alerts: ## Liste les alertes LLM (pending / firing)
	@$(KUBECTL) -n $(MON_NS) port-forward svc/kps-prometheus 9090:9090 >/dev/null & PF=$$!; \
	trap "kill $$PF" EXIT; sleep 3; \
	curl -s localhost:9090/api/v1/alerts | $(PY) -c "import json,sys; \
	[print(a['state'].ljust(8), a['labels']['alertname']) for a in json.load(sys.stdin)['data']['alerts'] \
	 if a['labels']['alertname'].startswith('LLM')] or print('aucune alerte LLM')"

oncall: ## Assistant d'astreinte : alertes en cours + runbook + piste du LLM (ALERT=nom pour tester)
	@$(KUBECTL) -n $(MON_NS) port-forward svc/kps-prometheus 9090:9090 >/dev/null & PF1=$$!; \
	$(KUBECTL) -n $(NS) port-forward svc/gateway $(GATEWAY_PORT):8000 >/dev/null & PF2=$$!; \
	trap "kill $$PF1 $$PF2" EXIT; sleep 3; \
	$(PY) scripts/oncall.py --llm http://localhost:$(GATEWAY_PORT) $(if $(ALERT),--alert $(ALERT))

# --- Autoscaling -----------------------------------------------------------------

keda-up: ## Installe KEDA (crée et alimente le HPA de llm-server)
	$(HELM) repo add kedacore https://kedacore.github.io/charts --force-update >/dev/null
	$(HELM) upgrade --install keda kedacore/keda --version $(KEDA_VERSION) \
		-n keda --create-namespace -f autoscaling/helm/keda.values.yaml --wait --timeout 10m

keda-down: ## Désinstalle KEDA (supprimer d'abord le ScaledObject : make autoscaling-off)
	-$(HELM) uninstall keda -n keda

autoscaling: ## Active un mode d'autoscaling (MODE=reactive par défaut)
	$(KUBECTL) apply -f autoscaling/$(MODE)/scaledobject.yaml
	$(KUBECTL) -n $(NS) wait scaledobject/llm-server --for=condition=Ready --timeout=120s

autoscaling-off: ## Désactive l'autoscaling (le nombre de réplicas reste figé à sa valeur)
	-$(KUBECTL) -n $(NS) delete scaledobject llm-server --ignore-not-found

hpa-status: ## Signal, réplicas désirés / actuels et pods llm-server
	@$(KUBECTL) -n $(NS) get scaledobject llm-server
	@$(KUBECTL) -n $(NS) get hpa keda-hpa-llm-server
	@$(KUBECTL) -n $(NS) get pods -l app.kubernetes.io/name=llm-server

load: ## Charge DANS le cluster (Job ; LOAD_ARGS="--profile day ...", RUN=nom)
	$(KUBECTL) -n $(NS) delete job loadgen --ignore-not-found
	$(KUBECTL) -n $(NS) create configmap loadgen-script --from-file=scripts/loadgen.py \
		--dry-run=client -o yaml | $(KUBECTL) apply -f -
	sed 's#value: "--profile steps --steps 1:60,6:300,0:300"#value: "$(LOAD_ARGS)"#' \
		autoscaling/load-job.yaml | $(KUBECTL) apply -f -
	@echo "Suivi : make hpa-status ; logs : kubectl -n $(NS) logs -f job/loadgen"
	$(KUBECTL) -n $(NS) wait job/loadgen --for=condition=complete --timeout=3h
	@mkdir -p loadtest/results/raw
	$(KUBECTL) -n $(NS) logs job/loadgen > loadtest/results/raw/$(RUN).log
	sed -n '/^--- CSV ---$$/,/^--- SCHEDULE ---$$/p' loadtest/results/raw/$(RUN).log \
		| sed '1d;$$d' > loadtest/results/raw/$(RUN).csv
	sed -n '/^--- SCHEDULE ---$$/,$$p' loadtest/results/raw/$(RUN).log | sed '1d' \
		> loadtest/results/raw/$(RUN).schedule.csv
	sed '/^--- CSV ---$$/,$$d' loadtest/results/raw/$(RUN).log

# --- Prévision (étape f) ---------------------------------------------------------

build-predictor: ## Image du predictor (code + toutes les versions de modèle)
	docker build -f predictor/Dockerfile -t $(PREDICTOR_IMAGE) .

push-predictor: build-predictor ## Pousse le predictor dans le registre local
	docker tag $(PREDICTOR_IMAGE) $(REGISTRY)/$(PREDICTOR_IMAGE)
	docker push $(REGISTRY)/$(PREDICTOR_IMAGE)

predictor-deploy: ## Déploie le predictor (version de modèle : autoscaling/predictor/deployment.yaml)
	$(KUBECTL) apply -f autoscaling/predictor/deployment.yaml
	$(KUBECTL) -n $(NS) rollout status deploy/predictor --timeout=180s

collect: ## Exporte la charge depuis Prometheus (START=, END= en ISO UTC, OUT=fichier.csv)
	$(KUBECTL) -n $(MON_NS) port-forward svc/kps-prometheus 9090:9090 >/dev/null & PF=$$!; \
	trap "kill $$PF" EXIT; sleep 3; \
	PYTHONPATH=predictor/src $(PY) predictor/collect.py --start $(START) --end $(END) --out $(OUT)

train: ## Entraîne et passe la porte de promotion (VERSION=load-h90-vN, DATA="fichiers")
	PYTHONPATH=predictor/src $(PY) predictor/train.py --data $(DATA) --version $(VERSION) \
		--horizon $(HORIZON) --period $(PERIOD)

compare: ## Résume un run (RUN=nom, MODE=reactive|predictive|hybrid)
	$(KUBECTL) -n $(MON_NS) port-forward svc/kps-prometheus 9090:9090 >/dev/null & PF=$$!; \
	trap "kill $$PF" EXIT; sleep 3; \
	PYTHONPATH=scripts $(PY) scripts/compare_runs.py --run loadtest/results/raw/$(RUN) \
		--mode $(MODE) --period $(PERIOD) --summary loadtest/results/summary-autoscaling.csv
