#!/usr/bin/env bash
set -euo pipefail

log() {
  printf '[INFO] %s\n' "$*"
}

warn() {
  printf '[WARN] %s\n' "$*" >&2
}

AWS_REGION="${AWS_REGION:-ap-south-1}"
NAMESPACE="${NAMESPACE:-postgres-app}"
ECR_REPO="${ECR_REPO:-postgres-k8s-app}"
DELETE_AWS_RESOURCES="${DELETE_AWS_RESOURCES:-false}"

log "Deleting Kubernetes namespace '${NAMESPACE}' (includes Deployments, StatefulSet, PVCs, Secrets)..."
kubectl delete namespace "${NAMESPACE}" --ignore-not-found=true

if [[ "${DELETE_AWS_RESOURCES}" == "true" ]]; then
  if command -v aws >/dev/null 2>&1; then
    log "Deleting ECR repository '${ECR_REPO}'..."
    aws ecr delete-repository --repository-name "${ECR_REPO}" --region "${AWS_REGION}" --force || true
  else
    warn "aws CLI not found; skipping ECR repository deletion."
  fi
else
  log "Preserved AWS ECR repository '${ECR_REPO}'."
  log "Set DELETE_AWS_RESOURCES=true to also delete the ECR repository."
fi
