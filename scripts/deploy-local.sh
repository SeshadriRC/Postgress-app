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

generate_password() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 16
  else
    python3 -c "import secrets; print(secrets.token_hex(16))"
  fi
}

for cmd in docker kubectl; do
  require_cmd "$cmd"
done

NAMESPACE="${NAMESPACE:-postgres-app}"
IMAGE_NAME="${IMAGE_NAME:-postgres-k8s-app}"
IMAGE_TAG="${IMAGE_TAG:-1.0.0}"
IMAGE_URI="${IMAGE_NAME}:${IMAGE_TAG}"
DB_USER="${DB_USER:-appuser}"
DB_PASSWORD="${DB_PASSWORD:-}"
APPLY_NETWORK_POLICY="${APPLY_NETWORK_POLICY:-false}"

log "[1/6] Verifying Kubernetes cluster connectivity..."
kubectl cluster-info >/dev/null || die "Unable to reach Kubernetes cluster"
CONTEXT="$(kubectl config current-context 2>/dev/null || true)"
log "Using context: ${CONTEXT:-unknown}"

log "[2/6] Building container image '${IMAGE_URI}'..."
docker build -t "${IMAGE_URI}" "${ROOT_DIR}"

if [[ "${CONTEXT}" == kind-* ]] && command -v kind >/dev/null 2>&1; then
  KIND_CLUSTER="${CONTEXT#kind-}"
  log "Detected Kind cluster '${KIND_CLUSTER}'; loading image..."
  kind load docker-image "${IMAGE_URI}" --name "${KIND_CLUSTER}"
elif [[ "${CONTEXT}" == "minikube" ]] && command -v minikube >/dev/null 2>&1; then
  log "Detected Minikube; loading image..."
  minikube image load "${IMAGE_URI}"
fi

log "[3/6] Applying Namespace, ServiceAccount, and ConfigMap..."
kubectl apply -f "${ROOT_DIR}/k8s/namespace.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/serviceaccount.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/configmap.yaml"

log "[4/6] Ensuring Secret 'postgres-credentials' exists..."
if ! kubectl -n "${NAMESPACE}" get secret postgres-credentials >/dev/null 2>&1; then
  if [[ -z "${DB_PASSWORD}" ]]; then
    DB_PASSWORD="$(generate_password)"
    log "Generated random DB_PASSWORD for Secret 'postgres-credentials'."
  fi
  kubectl -n "${NAMESPACE}" create secret generic postgres-credentials \
    --from-literal=DB_USER="${DB_USER}" \
    --from-literal=DB_PASSWORD="${DB_PASSWORD}" >/dev/null
else
  log "Using existing Secret 'postgres-credentials'."
fi

log "[5/6] Deploying PostgreSQL StatefulSet and waiting for readiness..."
kubectl apply -f "${ROOT_DIR}/k8s/postgres-statefulset.yaml"
kubectl -n "${NAMESPACE}" rollout status statefulset/postgres --timeout=180s

if [[ "${APPLY_NETWORK_POLICY}" == "true" ]]; then
  log "Applying NetworkPolicy 'allow-app-to-postgres'..."
  kubectl apply -f "${ROOT_DIR}/k8s/networkpolicy.yaml"
fi

log "[6/6] Deploying FastAPI application and Service..."
kubectl apply -f "${ROOT_DIR}/k8s/deployment.yaml"
kubectl apply -f "${ROOT_DIR}/k8s/service.yaml"
kubectl -n "${NAMESPACE}" rollout status deployment/postgres-notes-app --timeout=180s
kubectl -n "${NAMESPACE}" get pods,pvc,svc -o wide

echo ""
log "Local deployment ready! Access via port-forward:"
echo "  kubectl -n ${NAMESPACE} port-forward svc/postgres-notes-app 8080:80"
echo "  curl -s http://localhost:8080/healthz"
echo "  curl -s http://localhost:8080/api/db/status"
