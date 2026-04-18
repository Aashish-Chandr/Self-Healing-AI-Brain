#!/usr/bin/env bash
# Deploy the Self-Healing AI Infrastructure Brain to AWS EKS
# Prerequisites: AWS CLI configured, kubectl, docker, terraform applied

set -euo pipefail

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
BLUE='\033[0;34m'
NC='\033[0m'

log_info()    { echo -e "${BLUE}[INFO]${NC} $*"; }
log_success() { echo -e "${GREEN}[OK]${NC} $*"; }
log_warn()    { echo -e "${YELLOW}[WARN]${NC} $*"; }
log_error()   { echo -e "${RED}[ERROR]${NC} $*"; exit 1; }

# Configuration
AWS_REGION="${AWS_REGION:-us-east-1}"
EKS_CLUSTER_NAME="${EKS_CLUSTER_NAME:-self-healing-ai-production}"
AWS_ACCOUNT_ID=$(aws sts get-caller-identity --query Account --output text)
ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
PROJECT_PREFIX="self-healing-ai-production"
NAMESPACE="ml-platform"
GIT_SHA=$(git rev-parse --short HEAD)

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║     Deploying to AWS EKS                                     ║"
echo "╚══════════════════════════════════════════════════════════════╝"
echo ""
log_info "Cluster: ${EKS_CLUSTER_NAME}"
log_info "Region:  ${AWS_REGION}"
log_info "SHA:     ${GIT_SHA}"
echo ""

# Update kubeconfig
log_info "Updating kubeconfig..."
aws eks update-kubeconfig \
    --region "${AWS_REGION}" \
    --name "${EKS_CLUSTER_NAME}"
log_success "kubeconfig updated"

# Login to ECR
log_info "Logging in to ECR..."
aws ecr get-login-password --region "${AWS_REGION}" | \
    docker login --username AWS --password-stdin "${ECR_REGISTRY}"
log_success "ECR login successful"

# Build and push images
build_and_push() {
    local name="$1"
    local context="$2"
    local dockerfile="${3:-Dockerfile}"
    local repo="${ECR_REGISTRY}/${PROJECT_PREFIX}/${name}"

    log_info "Building ${name}..."
    docker build -t "${repo}:${GIT_SHA}" -t "${repo}:latest" \
        -f "${context}/${dockerfile}" "${context}"

    log_info "Pushing ${name}..."
    docker push "${repo}:${GIT_SHA}"
    docker push "${repo}:latest"
    log_success "${name} pushed: ${GIT_SHA}"
}

build_and_push "model-server" "ml_pipeline/model_server"
build_and_push "agent" "." "agent/Dockerfile"
build_and_push "kafka-bridge" "kafka/producers"

# Create namespace if not exists
log_info "Creating namespace..."
kubectl apply -f k8s/base/namespace.yaml

# Apply secrets (from environment variables)
log_info "Applying secrets..."
kubectl create secret generic agent-secrets \
    --namespace="${NAMESPACE}" \
    --from-literal=OPENAI_API_KEY="${OPENAI_API_KEY:-}" \
    --from-literal=SLACK_BOT_TOKEN="${SLACK_BOT_TOKEN:-}" \
    --from-literal=SLACK_SIGNING_SECRET="${SLACK_SIGNING_SECRET:-}" \
    --from-literal=SLACK_ONCALL_CHANNEL="${SLACK_ONCALL_CHANNEL:-#ml-oncall}" \
    --from-literal=GITHUB_TOKEN="${GITHUB_TOKEN:-}" \
    --from-literal=GITHUB_REPO="${GITHUB_REPO:-}" \
    --from-literal=AIRFLOW_PASSWORD="admin" \
    --from-literal=POSTGRES_HOST="${POSTGRES_HOST:-postgres}" \
    --from-literal=POSTGRES_PASSWORD="${POSTGRES_PASSWORD:-mlops_secret}" \
    --dry-run=client -o yaml | kubectl apply -f -

# Update image tags in manifests
log_info "Updating image tags..."
sed -i "s|image: self-healing-ai/model-server:.*|image: ${ECR_REGISTRY}/${PROJECT_PREFIX}/model-server:${GIT_SHA}|g" \
    k8s/base/model-server.yaml
sed -i "s|image: self-healing-ai/agent:.*|image: ${ECR_REGISTRY}/${PROJECT_PREFIX}/agent:${GIT_SHA}|g" \
    k8s/base/agent.yaml

# Apply Kubernetes manifests
log_info "Applying Kubernetes manifests..."
kubectl apply -f k8s/base/namespace.yaml
kubectl apply -f k8s/base/postgres.yaml
kubectl apply -f k8s/base/kafka.yaml
kubectl apply -f k8s/base/model-server.yaml
kubectl apply -f k8s/base/agent.yaml

# Wait for rollouts
log_info "Waiting for deployments to roll out..."
kubectl rollout status deployment/fraud-detection-model-server \
    -n "${NAMESPACE}" --timeout=300s
kubectl rollout status deployment/self-healing-agent \
    -n "${NAMESPACE}" --timeout=300s

log_success "Deployments rolled out successfully"

# Verify
echo ""
log_info "Deployment status:"
kubectl get deployments -n "${NAMESPACE}"
echo ""
kubectl get pods -n "${NAMESPACE}"

echo ""
echo "╔══════════════════════════════════════════════════════════════╗"
echo "║                    Deployment Complete! ✅                   ║"
echo "╚══════════════════════════════════════════════════════════════╝"
