#!/usr/bin/env bash
# Initialize the Self-Healing AI Infrastructure Brain platform
# Run after: docker-compose up -d

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m' # No Color

log_info()    { echo -e "${BLUE}[INFO]${NC} $*"; }
log_success() { echo -e "${GREEN}[OK]${NC} $*"; }
log_warn()    { echo -e "${YELLOW}[WARN]${NC} $*"; }
log_error()   { echo -e "${RED}[ERROR]${NC} $*"; }

wait_for_service() {
    local name="$1"
    local url="$2"
    local max_attempts="${3:-30}"
    local attempt=0

    log_info "Waiting for $name at $url..."
    while ! curl -sf "$url" > /dev/null 2>&1; do
        attempt=$((attempt + 1))
        if [ $attempt -ge $max_attempts ]; then
            log_error "$name did not become ready after ${max_attempts} attempts"
            return 1
        fi
        echo -n "."
        sleep 5
    done
    echo ""
    log_success "$name is ready"
}

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║     Self-Healing AI Infrastructure Brain — Init Script       ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""

# Check .env exists
if [ ! -f .env ]; then
    log_warn ".env not found — copying from .env.example"
    cp .env.example .env
    log_warn "Please edit .env with your API keys before running the agent"
fi

# Wait for core services
log_info "Waiting for services to be ready..."
wait_for_service "PostgreSQL" "http://localhost:5432" 20 || true
wait_for_service "MLflow" "http://localhost:5000/health" 40
wait_for_service "Kafka" "http://localhost:29092" 20 || true
wait_for_service "Qdrant" "http://localhost:6333/healthz" 20
wait_for_service "Grafana" "http://localhost:3000/api/health" 30
wait_for_service "Prometheus" "http://localhost:9090/-/healthy" 20

# Create Kafka topics
log_info "Creating Kafka topics..."
docker exec kafka kafka-topics \
    --bootstrap-server localhost:9092 \
    --create --if-not-exists \
    --topic infra.alerts \
    --partitions 3 \
    --replication-factor 1 2>/dev/null || log_warn "Could not create Kafka topics (may already exist)"

docker exec kafka kafka-topics \
    --bootstrap-server localhost:9092 \
    --create --if-not-exists \
    --topic ml.pipeline.events \
    --partitions 3 \
    --replication-factor 1 2>/dev/null || true

docker exec kafka kafka-topics \
    --bootstrap-server localhost:9092 \
    --create --if-not-exists \
    --topic ml.predictions.summary \
    --partitions 3 \
    --replication-factor 1 2>/dev/null || true

log_success "Kafka topics created"

# Initialize MLflow experiment
log_info "Initializing MLflow experiment..."
python3 -c "
import mlflow
mlflow.set_tracking_uri('http://localhost:5000')
mlflow.set_experiment('fraud_detection')
print('MLflow experiment initialized')
" 2>/dev/null || log_warn "Could not initialize MLflow experiment"

# Train initial model
log_info "Training initial fraud detection model..."
if [ -d "ml_pipeline/training" ]; then
    cd ml_pipeline/training
    pip install -r requirements.txt -q 2>/dev/null || true
    python generate_dataset.py
    MLFLOW_TRACKING_URI=http://localhost:5000 \
    MLFLOW_S3_ENDPOINT_URL=http://localhost:9000 \
    AWS_ACCESS_KEY_ID=minioadmin \
    AWS_SECRET_ACCESS_KEY=minioadmin \
    python train.py --data-dir data --promote
    cd ../..
    log_success "Initial model trained and promoted to Production"
else
    log_warn "Training directory not found, skipping model training"
fi

# Initialize Qdrant collection
log_info "Initializing Qdrant incident memory collection..."
python3 -c "
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, VectorParams
client = QdrantClient(host='localhost', port=6333)
collections = [c.name for c in client.get_collections().collections]
if 'incident_memory' not in collections:
    client.create_collection(
        collection_name='incident_memory',
        vectors_config=VectorParams(size=1536, distance=Distance.COSINE),
    )
    print('Qdrant collection created')
else:
    print('Qdrant collection already exists')
" 2>/dev/null || log_warn "Could not initialize Qdrant collection"

# Seed some historical incidents for demo
log_info "Seeding incident history for demo..."
python3 scripts/seed_incident_history.py 2>/dev/null || log_warn "Could not seed incident history"

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║                    Platform Ready! 🚀                        ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  Grafana:    http://localhost:3000  (admin/admin)            ║"
echo "║  MLflow:     http://localhost:5000                           ║"
echo "║  Airflow:    http://localhost:8080  (admin/admin)            ║"
echo "║  Prometheus: http://localhost:9090                           ║"
echo "║  Qdrant:     http://localhost:6333                           ║"
echo "║  MinIO:      http://localhost:9001  (minioadmin/minioadmin)  ║"
echo "╠══════════════════════════════════════════════════════════════╣"
echo "║  Next steps:                                                  ║"
echo "║  1. Edit .env with your OPENAI_API_KEY                       ║"
echo "║  2. python scripts/traffic_simulator.py                      ║"
echo "║  3. python scripts/chaos_injector.py full                    ║"
echo "║  4. Watch Grafana dashboard for agent activity               ║"
echo "╚══════════════════════════════════════════════════════════════╝"
