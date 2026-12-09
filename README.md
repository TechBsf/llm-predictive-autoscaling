# LLM Predictive Autoscaling

[![ci](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml/badge.svg)](https://github.com/TechBsf/llm-predictive-autoscaling/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Kubernetes](https://img.shields.io/badge/Kubernetes-kind%20%2B%20KEDA-326CE5?logo=kubernetes&logoColor=white)
![Prometheus](https://img.shields.io/badge/monitoring-Prometheus%20%2B%20Grafana-E6522C?logo=prometheus&logoColor=white)

**Self-hosted LLM serving on Kubernetes, scaled ahead of demand.** A small forecasting model (XGBoost, 90 s horizon) predicts
the load from Prometheus, KEDA scales on that prediction, and the result is compared with classic reactive autoscaling (HPA)
under the same load. The platform also has LLM metrics, a versioned prompt with an evaluation quality gate, alerts with runbooks,
and an on-call assistant that explains each alert.

## At a glance

| | |
|---|---|
| **Result** | Same load (30 min, daily profile, 60 s simulated cold start): predictive scaling cuts p95 latency from **21.6 s to 18.3 s (−15 %)** and time under capacity from **15.8 % to 5.8 %**, for **+9 %** replica-seconds. One run per mode, read as a trend. |
| **Quality gate** | Prompts v1 and v2 score the same total (17/25), but v2 regresses on arithmetic (3/5, below the 80 % per-category threshold): the per-category gate blocks it. |
| **Try it** | `make venv test` · `make build-llm run-llm smoke` (LLM in Docker) · `make cluster-up push-llm deploy k8s-smoke` (on kind) |
| **Stack** | Kubernetes (kind), KEDA, llama.cpp (GGUF, Qwen 2.5), FastAPI gateway (OpenAI-compatible), XGBoost, Prometheus, Grafana, promtool, Kustomize, Helm, GitHub Actions, Codespaces |

**What it shows**

- **LLM ops end to end**: pinned and checksummed model versions, rollout / rollback, user-facing metrics (time to first token, tokens/s, queue).
- **ML for infrastructure**: a load forecaster trained on Prometheus data, promoted only if it beats a persistence baseline, monitored for forecast error and staleness.
- **Evaluation and operations**: a 25-question evaluation with a per-category gate, unit-tested alerts, runbooks, and an assistant that gathers alert context for the on-call engineer.
- **Honest measurement**: every number below comes from a run described in [`docs/decisions/`](docs/decisions/), and the limits are listed.

## Architecture

```mermaid
flowchart LR
    U[Users / load generator] --> G[Gateway<br/>FastAPI, OpenAI API,<br/>versioned prompt]
    G --> L[llm-server pods<br/>llama.cpp]
    G -- metrics --> P[(Prometheus)]
    L -- metrics --> P
    P --> PR[Predictor<br/>XGBoost, load in 90 s]
    PR -- llm_predicted_inflight --> P
    P --> K[KEDA ScaledObject<br/>reactive / predictive / hybrid]
    K --> H[HPA] --> L
    P --> A[Alerts + Grafana]
    A --> O[On-call assistant<br/>runbook + metrics + LLM]
```

## Results

Comparison under the same load (daily profile, 30 min, simulated 60 s pod cold start), from
[`loadtest/results/summary-autoscaling.csv`](loadtest/results/summary-autoscaling.csv):

| | Reactive | Predictive | Hybrid |
|---|---|---|---|
| p95 latency | 21.59 s | 18.27 s | 18.26 s |
| p95 during ramp-ups | 23.56 s | 18.46 s | 19.24 s |
| Time under capacity | 15.8 % | 5.8 % | 6.7 % |
| Replica-seconds | 4455 | 4860 | 4920 |

Predictive scaling lowers p95 by 15 % for 9 % more replica-seconds. With one run per mode and a very regular simulated
load, this is a trend, not a proof.

Other measurements (single runs, details in [`docs/decisions/`](docs/decisions/)):

| Measurement | Value |
|---|---|
| Pod start, node without the image (791 MB to pull) | ~62 s |
| Pod start, image cached on the node | ~13 s |
| TTFT p95 (evaluation traffic, order of magnitude) | 0.9 s |
| Tokens/s per replica (p50) | ~21 |
| Prompt v1 evaluation (pass / p50 latency) | 17/25, gate OK / 0.94 s |
| Prompt v2 evaluation (pass / p50 latency) | 17/25, blocked by the gate (arithmetic 3/5) / 0.53 s |
| Reactive: decision to ready pods (image cached) | 2nd replica ready at +16 s, 3rd at +26 s |
| Reactive: p95 latency at the start of the peak / steady state | 23.4 s / 20.2 s |

## Requirements (local)

- Docker Desktop (WSL2 backend) and an **Ubuntu WSL2** distribution for `make` and bash.
- Python 3.11+, `make`, `curl`.
- WSL2 memory: **at least 5 GB** from the monitoring step on, via `%UserProfile%\.wslconfig`. With the default 4 GB
  (8 GB machine), kind, the LLM and the monitoring stack do not fit: the OOM killer kills kube-apiserver under load.
- **Load and autoscaling measurements: GitHub Codespaces** (4 cores, 16 GB, `.devcontainer/`). On an 8 GB machine,
  kind + monitoring + KEDA + load do not fit. Stop the codespace after each session: `gh codespace stop`.
- On an 8 GB machine, close heavy applications during load tests: if Windows runs out of RAM it pages the WSL VM and
  the measured latencies become wrong.

## Run it

### LLM service in Docker

```bash
make venv          # Python dev environment
make test          # unit tests
make build-llm     # llm-server:<model> image (downloads and verifies the GGUF)
make run-llm       # starts the container and waits for /health
make smoke         # health, OpenAI API, streaming, /metrics
make stop-llm
```

Switch model: `make build-llm run-llm smoke MODEL=qwen2.5-1.5b-q4km-v1`.

### Local Kubernetes

```bash
make cluster-up       # kind (1 control plane + 1 worker "workload=llm") + local registry localhost:5001
make push-llm         # push llm-server:<model> to the local registry
make push-gateway     # push gateway:<version>
make deploy           # kubectl apply -k k8s/overlays/local + wait for rollout
make k8s-status
make k8s-smoke        # same smoke tests, through the Service
make rollout-history
make rollback         # emergency action; then git revert + make deploy
make cluster-down
```

Switch model in the cluster: `make build-llm push-llm MODEL=<id>`, then change `newTag` in
[`k8s/overlays/local/kustomization.yaml`](k8s/overlays/local/kustomization.yaml), commit and `make deploy`.

### Monitoring

```bash
make monitoring-up      # kube-prometheus-stack (chart 94.5.0) + ServiceMonitors, rules, dashboard
make test-alerts        # alert unit tests with promtool
make grafana-password   # admin password generated by the chart
make grafana            # http://localhost:3000 -> "LLM serving" dashboard
make alerts             # LLM alerts pending / firing
```

| Alert | Condition | Severity |
|---|---|---|
| `LLMLatencyP95High` | p95 latency > 20 s for 2 min (gateway histogram) | warning |
| `LLMQueueBacklog` | requests queued for 1 min | warning |
| `LLMServerUnavailable` | no ready replica for 1 min | critical |

Thresholds are chosen objectives, to be recalibrated after load tests. Procedures: [`docs/runbooks.md`](docs/runbooks.md).

### Gateway, LLM metrics and evaluation

The gateway (FastAPI, OpenAI-compatible) injects the versioned prompt and measures what the user experiences: time to first
token, duration, tokens/s, response length, in-flight requests.

```bash
make build-gateway
make run-stack PROMPT_VERSION=v1   # LLM + gateway in Docker (http://localhost:8000)
make eval                          # 25 questions, quality gate eval/thresholds.yaml
make stop-stack
make push-gateway && make deploy && make k8s-eval   # same thing in the cluster
```

Change the prompt: create `prompts/vN/system.yaml`, change `PROMPT_VERSION` in
[`k8s/base/gateway-deployment.yaml`](k8s/base/gateway-deployment.yaml), then `make deploy`. The gate checks the total
**and every category**: the same total can hide a regression (seen between prompts v1 and v2).

### Reactive autoscaling

KEDA creates a standard HPA and feeds it a Prometheus query: in-flight requests at the gateway, target 2 per replica
(= llama.cpp slots). Immediate scale-up, scale-down after 3 min.

```bash
make keda-up                    # KEDA (chart 2.21.1)
make autoscaling MODE=reactive  # ScaledObject -> HPA keda-hpa-llm-server (1 to 3 replicas)
make load                       # in-cluster load Job: 1, then 6, then 0 users
make hpa-status                 # in another terminal: signal, desired replicas, pods
make autoscaling-off
```

Expected: under 6 users, `hpa-status` goes to `desired=2` then `3` in less than a minute; after the load, back to 1 replica
in ~4 min (180 s stabilisation then −1 pod/min).

### Predictive autoscaling

A small service (`predictor/`) forecasts the load 90 s ahead from Prometheus and publishes `llm_predicted_inflight`. The
predictive ScaledObject scales on this forecast instead of the current load; the hybrid one takes the maximum of both.

```bash
make deploy OVERLAY=k8s/overlays/local-coldstart   # pod start slowed down by 60 s
make load RUN=train-1 LOAD_ARGS="--profile day --period 900 --duration 3600 --seed 1"
make collect START=<ISO start> END=<ISO end> OUT=predictor/data/train-1.csv
make train DATA=predictor/data/train-1.csv VERSION=load-h90-v1  # rejected if it does not beat persistence
make build-predictor push-predictor predictor-deploy
bash scripts/run_comparison.sh 2 1800               # reactive, predictive, hybrid (~2 h 30)
```

### On-call assistant

`scripts/oncall.py` takes the firing LLM alerts from Prometheus, the matching runbook section (`docs/runbooks.md`) and a few
key metrics, then asks the project's LLM for a diagnostic lead through the gateway. If the LLM does not answer, the context is
still printed. `--llm` accepts any OpenAI-compatible API; an API key goes through the `LLM_API_KEY` variable (never in the repo).

```bash
make oncall                          # current alerts
make oncall ALERT=LLMQueueBacklog    # test without a real alert
```

Tested on a real alert (8 users for 6 slots at most). The gathered context is useful, but Qwen 0.5B only paraphrases the
runbook and does not use the metrics.

## Model versioning

See [`models/registry.yaml`](models/registry.yaml): each version points to a pinned Hugging Face commit and a SHA-256 checksum
verified at build time. The image tag is the version id.

## Limits

- Small local models (0.5B to 1.5B): limited answer quality.
- Simulated load (in-cluster generator), no real traffic.
- The forecaster mostly follows the time in the cycle: at zero load it still predicts a peak and keeps 3 replicas.
- Locally, kind nodes share the same physical cores: adding replicas adds capacity only until the machine's CPU is saturated
  (measured: 3 replicas give ~2x the throughput of one, not 3x).
- Locally, 1-CPU replicas and a cap of 3 replicas (4-core codespace).
- After a codespace restart, networking between kind nodes broke (DNS, then the KEDA metrics API). Recreating the cluster is
  the simplest fix.
- Locust and a GKE + GPU deployment were left out of scope.

## Next steps

- Move to GKE with a GPU and vLLM, where node start-up is really slow: that is where predictive scaling should matter most.
- Train the forecaster with an asymmetric loss (under-provisioning costs more than the opposite).

## Architecture decisions

See [`docs/decisions/`](docs/decisions/) (in French): LLM service, monitoring and evaluation, autoscaling.

Related project: [cloud-node-saturation-mlops](https://github.com/TechBsf/cloud-node-saturation-mlops) (saturation model, promotion gate, Cloud Run).
