# Self-Healing AI Infrastructure Brain

An autonomous MLOps agent that monitors, diagnoses, and heals ML systems in production using LLMs, Kubernetes, and event-driven architecture.

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────┐
│                     Self-Healing AI Brain                        │
│                                                                   │
│  ┌──────────┐    ┌──────────┐    ┌──────────┐    ┌──────────┐  │
│  │  FastAPI  │    │ Airflow  │    │  MLflow  │    │ Postgres │  │
│  │  Model   │    │  DAGs    │    │ Registry │    │ Feature  │  │
│  │  Server  │    │          │    │          │    │  Store   │  │
│  └────┬─────┘    └────┬─────┘    └────┬─────┘    └──────────┘  │
│       │               │               │                          │
│  ┌────▼───────────────▼───────────────▼──────────────────────┐  │
│  │                    Kafka Event Bus                          │  │
│  │  infra.alerts | ml.pipeline.events | ml.predictions.summary│  │
│  └────────────────────────┬───────────────────────────────────┘  │
│                            │                                      │
│  ┌─────────────────────────▼──────────────────────────────────┐  │
│  │                   LLM Agent Brain                           │  │
│  │  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌──────────┐  │  │
│  │  │ Metrics  │  │  Logs    │  │  K8s     │  │ Incident │  │  │
│  │  │  Tool    │  │  Tool    │  │  Tool    │  │ Memory   │  │  │
│  │  └──────────┘  └──────────┘  └──────────┘  └──────────┘  │  │
│  └────────────────────────┬───────────────────────────────────┘  │
│                            │                                      │
│  ┌─────────────────────────▼──────────────────────────────────┐  │
│  │              Actions (with Risk Scoring)                    │  │
│  │  Rollback | Retrain | Scale | PR | Slack Approval           │  │
│  └────────────────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────────────┘
```

## Quick Start

### Prerequisites
- Docker & Docker Compose
- Python 3.11+
- kubectl + minikube (for local K8s)
- Terraform >= 1.5 (for cloud deployment)

### Local Development

```bash
# 1. Clone and setup
git clone <your-repo>
cd self-healing-ai-infra
cp .env.example .env
# Edit .env with your API keys

# 2. Start all services locally
docker-compose up -d

# 3. Initialize the platform
./scripts/init_platform.sh

# 4. Start traffic simulation
python scripts/traffic_simulator.py

# 5. Run chaos injection (in another terminal)
python scripts/chaos_injector.py

# 6. Watch the agent heal the system
# Open Grafana: http://localhost:3000 (admin/admin)
# Open Airflow: http://localhost:8080 (admin/admin)
# Open MLflow: http://localhost:5000
```

### Cloud Deployment (AWS)

```bash
cd terraform
terraform init
terraform plan
terraform apply

# Deploy to EKS
./scripts/deploy_to_eks.sh
```

## Components

| Component | Technology | Purpose |
|-----------|-----------|---------|
| Model Server | FastAPI + XGBoost | Fraud detection inference |
| Feature Store | PostgreSQL | Feature storage & retrieval |
| Experiment Tracking | MLflow | Model versioning & registry |
| Orchestration | Apache Airflow | Retraining pipeline DAGs |
| Metrics | Prometheus + Grafana | Observability & dashboards |
| Logs | Loki + Promtail | Centralized log aggregation |
| Event Bus | Apache Kafka | Real-time event streaming |
| Vector DB | Qdrant | Incident memory & similarity search |
| Agent | Python + OpenAI | Autonomous healing brain |
| Notifications | Slack | Human-in-the-loop approvals |
| IaC | Terraform | Cloud infrastructure |
| GitOps | ArgoCD + GitHub Actions | CI/CD pipeline |

## Demo Script

See [DEMO.md](DEMO.md) for the 8-minute demo walkthrough.

## Environment Variables

See [.env.example](.env.example) for all required configuration.

## Project Structure

```
.
├── ml_pipeline/
│   ├── model_server/       # FastAPI inference service
│   ├── training/           # Model training scripts
│   └── feature_store/      # Feature engineering
├── agent/
│   ├── brain.py            # Main agent loop
│   ├── tools/              # Agent tool implementations
│   └── memory/             # Qdrant vector memory
├── airflow/
│   └── dags/               # Retraining DAG definitions
├── observability/
│   ├── prometheus/         # Prometheus config & alerts
│   ├── grafana/            # Dashboard definitions
│   └── loki/               # Log aggregation config
├── kafka/
│   └── producers/          # Event producers
├── k8s/
│   ├── base/               # Base Kubernetes manifests
│   └── overlays/           # Environment-specific overlays
├── terraform/
│   └── modules/            # Terraform modules
├── scripts/                # Utility scripts
└── docker-compose.yml      # Local development stack
```
