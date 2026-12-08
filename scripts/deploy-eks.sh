#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TMP_DIR="$(mktemp -d)"

cleanup() {
  rm -rf "${TMP_DIR}"
}
trap cleanup EXIT INT TERM

log() {
  printf '[INFO] %s\n' "$*"
}

warn() {
  printf '[WARN] %s\n' "$*" >&2
}

die() {
  printf '[ERROR] %s\n' "$*" >&2
  exit 1
}

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || die "Required command not found: $1"
}

read_configmap_value() {
  local key="$1"
  awk -F': *' -v k="$key" '$1 ~ "^[[:space:]]*" k "$" { gsub(/"/, "", $2); print $2; exit }' "${ROOT_DIR}/k8s/configmap.yaml"
}

generate_password() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  else
    python3 -c "import secrets; print(secrets.token_hex(16))"
  fi
}

for cmd in aws kubectl docker; do
  require_cmd "$cmd"
done

AWS_REGION="${AWS_REGION:-ap-south-1}"
EKS_CLUSTER_NAME="${EKS_CLUSTER_NAME:-postgres-app-eks}"
NAMESPACE="${NAMESPACE:-postgres-app}"
ECR_REPO="${ECR_REPO:-postgres-k8s-app}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"
DOCKER_PLATFORM="${DOCKER_PLATFORM:-linux/amd64}"
USE_EXTERNAL_DB="${USE_EXTERNAL_DB:-false}"
APPLY_NETWORK_POLICY="${APPLY_NETWORK_POLICY:-false}"

DB_HOST="${DB_HOST:-$(read_configmap_value DB_HOST)}"
DB_PORT="${DB_PORT:-$(read_configmap_value DB_PORT)}"
DB_NAME="${DB_NAME:-$(read_configmap_value DB_NAME)}"
DB_SSLMODE="${DB_SSLMODE:-$(read_configmap_value DB_SSLMODE)}"
DB_USER="${DB_USER:-appuser}"
DB_PASSWORD="${DB_PASSWORD:-}"

AWS_ACCOUNT_ID="${AWS_ACCOUNT_ID:-$(aws sts get-caller-identity --query Account --output text)}"
ECR_REGISTRY="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"
ECR_URI="${ECR_REGISTRY}/${ECR_REPO}:${IMAGE_TAG}"

log "Account: ${AWS_ACCOUNT_ID} | Region: ${AWS_REGION} | Cluster: ${EKS_CLUSTER_NAME}"
log "DB Host: ${DB_HOST}:${DB_PORT}/${DB_NAME} | Image: ${ECR_URI}"

log "[1/6] Updating kubeconfig for EKS cluster '${EKS_CLUSTER_NAME}'..."
aws eks update-kubeconfig --region "${AWS_REGION}" --name "${EKS_CLUSTER_NAME}" >/dev/null
kubectl get nodes >/dev/null || die "Unable to reach EKS cluster '${EKS_CLUSTER_NAME}'"

log "[2/6] Building and pushing container image to Amazon ECR..."
if ! aws ecr describe-repositories --repository-names "${ECR_REPO}" --region "${AWS_REGION}" >/dev/null 2>&1; then
  aws ecr create-repository --repository-name "${ECR_REPO}" --region "${AWS_REGION}" >/dev/null
fi

aws ecr get-login-password --region "${AWS_REGION}" \
  | docker login --username AWS --password-stdin "${ECR_REGISTRY}" >/dev/null

docker build --platform "${DOCKER_PLATFORM}" -t "${ECR_URI}" "${ROOT_DIR}"
docker push "${ECR_URI}"

log "[3/6] Applying Namespace, ServiceAccount, and ConfigMap..."
kubectl apply -f "${ROOT_DIR}/k8s/namespace.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/serviceaccount.yaml"

sed -e "s|DB_HOST: .*|DB_HOST: \"${DB_HOST}\"|" \
    -e "s|DB_PORT: .*|DB_PORT: \"${DB_PORT}\"|" \
    -e "s|DB_NAME: .*|DB_NAME: \"${DB_NAME}\"|" \
    -e "s|DB_SSLMODE: .*|DB_SSLMODE: \"${DB_SSLMODE}\"|" \
    "${ROOT_DIR}/k8s/configmap.yaml" > "${TMP_DIR}/configmap.yaml"
kubectl apply -f "${TMP_DIR}/configmap.yaml"

log "[4/6] Ensuring Secret 'postgres-credentials' exists..."
if ! kubectl -n "${NAMESPACE}" get secret postgres-credentials >/dev/null 2>&1; then
  if [[ -z "${DB_PASSWORD}" ]]; then
    if [[ "${USE_EXTERNAL_DB}" == "true" ]]; then
      die "DB_PASSWORD must be provided when USE_EXTERNAL_DB=true and Secret does not exist."
    fi
    DB_PASSWORD="$(generate_password)"
    log "Generated random DB_PASSWORD for Secret 'postgres-credentials'."
  fi
  kubectl -n "${NAMESPACE}" create secret generic postgres-credentials \
    --from-literal=DB_USER="${DB_USER}" \
    --from-literal=DB_PASSWORD="${DB_PASSWORD}" >/dev/null
else
  log "Using existing Secret 'postgres-credentials'."
fi

log "[5/6] Configuring PostgreSQL backend..."
if [[ "${USE_EXTERNAL_DB}" == "true" ]]; then
  log "USE_EXTERNAL_DB=true; skipping in-cluster PostgreSQL StatefulSet."
else
  if ! kubectl get storageclass -o name 2>/dev/null | grep -q .; then
    warn "No StorageClass found; ensure aws-ebs-csi-driver is installed on EKS for StatefulSet PVC."
  fi
  kubectl apply -f "${ROOT_DIR}/k8s/postgres-statefulset.yaml"
  if ! kubectl -n "${NAMESPACE}" rollout status statefulset/postgres --timeout=180s; then
    die "PostgreSQL StatefulSet failed to become ready. Check PVC status (aws-ebs-csi-driver add-on required on EKS): kubectl -n ${NAMESPACE} describe pvc"
  fi
fi

if [[ "${APPLY_NETWORK_POLICY}" == "true" ]]; then
  log "Applying NetworkPolicy 'allow-app-to-postgres'..."
  kubectl apply -f "${ROOT_DIR}/k8s/networkpolicy.yaml"
fi

log "[6/6] Deploying application and waiting for rollout..."
sed "s|image: postgres-k8s-app:1.0.0|image: ${ECR_URI}|" \
  "${ROOT_DIR}/k8s/deployment.yaml" > "${TMP_DIR}/deployment.yaml"
kubectl apply -f "${TMP_DIR}/deployment.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/service.yaml"

kubectl -n "${NAMESPACE}" rollout status deployment/postgres-notes-app --timeout=180s
kubectl -n "${NAMESPACE}" get pods,pvc,svc -o wide

LB_HOST="$(kubectl -n "${NAMESPACE}" get svc postgres-notes-app -o jsonpath='{.status.loadBalancer.ingress[0].hostname}' 2>/dev/null || true)"
LB_IP="$(kubectl -n "${NAMESPACE}" get svc postgres-notes-app -o jsonpath='{.status.loadBalancer.ingress[0].ip}' 2>/dev/null || true)"
ENDPOINT="${LB_HOST:-${LB_IP}}"

echo ""
if [[ -n "${ENDPOINT}" ]]; then
  log "Application LoadBalancer endpoint: http://${ENDPOINT}"
  echo "  curl -s http://${ENDPOINT}/healthz"
  echo "  curl -s http://${ENDPOINT}/api/db/status"
else
  log "LoadBalancer external address is still provisioning. Check with:"
  echo "  kubectl -n ${NAMESPACE} get svc postgres-notes-app -w"
  echo "Or test immediately via port-forward:"
  echo "  kubectl -n ${NAMESPACE} port-forward svc/postgres-notes-app 8080:80"
  echo "  curl -s http://localhost:8080/api/db/status"
fi
