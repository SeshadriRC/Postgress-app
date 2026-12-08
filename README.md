# Kubernetes PostgreSQL Notes App (K8s & Amazon EKS Practical Lab)

A lightweight **FastAPI + Psycopg3 Connection Pool** Kubernetes application built for hands-on **Kubernetes** and **Amazon EKS** practicals with **PostgreSQL** — supporting both an **in-cluster PostgreSQL StatefulSet with PersistentVolumeClaim (PVC)** and **external managed PostgreSQL (e.g., Amazon RDS)**.

## Repository Structure

- `app/main.py` — FastAPI REST API + Psycopg3 pool (`/healthz`, `/readyz`, `/api/db/status`, `/api/db/init`, `/api/notes`)
- `app/static/index.html` — Web UI to inspect PostgreSQL status, serving pod identity, and CRUD notes
- `app/test_main.py` — Pytest unit tests with mocked PostgreSQL cursor/connection
- `Dockerfile` — Non-root (`10001:10001`) `python:3.12-slim` image listening on port `8000`
- `k8s/namespace.yaml` — `postgres-app` Namespace
- `k8s/serviceaccount.yaml` — `postgres-app-sa` ServiceAccount
- `k8s/configmap.yaml` — `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_SSLMODE`, pool sizing, and `READYZ_CHECK_DB`
- `k8s/secret.example.yaml` — `postgres-credentials` Secret template (`DB_USER`, `DB_PASSWORD`)
- `k8s/postgres-statefulset.yaml` — Hardened non-root (`70:70`) PostgreSQL 16 `StatefulSet` + headless `Service` + `5Gi` `volumeClaimTemplate`
- `k8s/deployment.yaml` — 2-replica hardened FastAPI Deployment with `/healthz` & `/readyz` DB readiness probes and Downward API `POD_NAME`
- `k8s/service.yaml` — `LoadBalancer` Service (`80 -> 8000`)
- `k8s/networkpolicy.yaml` — Optional `NetworkPolicy` allowing port `5432` ingress only from `postgres-notes-app` pods
- `scripts/deploy-local.sh` — Quick deploy script for Kind, Minikube, or Docker Desktop Kubernetes
- `scripts/deploy-eks.sh` — Automated Amazon EKS build, ECR push, and deploy script (supports StatefulSet or external RDS)
- `scripts/cleanup.sh` — Safe teardown script for Kubernetes resources (and optional ECR cleanup)

---

## Prerequisites

- **Docker** and **kubectl**
- For local practice: **Kind**, **Minikube**, or **Docker Desktop** Kubernetes
- For Amazon EKS practice: **AWS CLI v2** and **eksctl** (plus **Amazon EBS CSI Driver** if using the in-cluster PostgreSQL `StatefulSet`)

---

## Option 1: Quick Local Kubernetes Lab (Kind / Minikube / Docker Desktop)

1. **Run unit tests locally:**
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r app/requirements.txt
   pytest -v app/test_main.py
   ```
   *(Or inside Docker: `docker build -t postgres-k8s-app:1.0.0 . && docker run --rm -v "$PWD/app":/app -w /app postgres-k8s-app:1.0.0 pytest -v`)*

2. **Deploy everything locally with one script:**
   ```bash
   ./scripts/deploy-local.sh
   ```

3. **Access the Web UI and API:**
   ```bash
   kubectl -n postgres-app port-forward svc/postgres-notes-app 8080:80
   ```
   Open `http://localhost:8080` in your browser or curl:
   ```bash
   curl -s http://localhost:8080/api/db/status | jq
   ```

---

## Option 2: Amazon EKS Step-by-Step Practicals

### 1. Set Lab Environment Variables

```bash
export AWS_REGION="ap-south-1"
export EKS_CLUSTER_NAME="postgres-app-eks"
export AWS_ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
export ECR_REPO="postgres-k8s-app"
export IMAGE_TAG="1.0.0"
export ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPO}:${IMAGE_TAG}"
```

### 2. Ensure EBS CSI Driver Add-On (Required for StatefulSet PVCs on EKS)

EKS clusters require the `aws-ebs-csi-driver` add-on (with IAM permissions) to dynamically provision `PersistentVolumeClaim`s for PostgreSQL:

```bash
eksctl utils associate-iam-oidc-provider \
  --region "$AWS_REGION" \
  --cluster "$EKS_CLUSTER_NAME" \
  --approve

eksctl create iamserviceaccount \
  --name ebs-csi-controller-sa \
  --namespace kube-system \
  --cluster "$EKS_CLUSTER_NAME" \
  --region "$AWS_REGION" \
  --role-name AmazonEKS_EBS_CSI_DriverRole \
  --attach-policy-arn arn:aws:iam::aws:policy/service-role/AmazonEBSCSIDriverPolicy \
  --approve

eksctl create addon \
  --name aws-ebs-csi-driver \
  --cluster "$EKS_CLUSTER_NAME" \
  --region "$AWS_REGION" \
  --service-account-role-arn "arn:aws:iam::${AWS_ACCOUNT_ID}:role/AmazonEKS_EBS_CSI_DriverRole" \
  --force
```

*(If you are connecting to **Amazon RDS PostgreSQL** instead of running PostgreSQL in-cluster, you can skip this step and set `DB_HOST` to your RDS endpoint and `DB_SSLMODE=require`.)*

### 3. Build and Push Image to Amazon ECR

```bash
aws ecr create-repository --repository-name "$ECR_REPO" --region "$AWS_REGION" || true

aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin "${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

docker build --platform linux/amd64 -t "$ECR_URI" .
docker push "$ECR_URI"
```

### 4. Apply Namespace, ServiceAccount, ConfigMap, and Secret

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml
kubectl apply -f k8s/configmap.yaml

kubectl -n postgres-app create secret generic postgres-credentials \
  --from-literal=DB_USER=appuser \
  --from-literal=DB_PASSWORD='CHANGE_ME_STRONG_PASSWORD'
```

### 5. Deploy PostgreSQL StatefulSet & FastAPI Application

```bash
kubectl apply -f k8s/postgres-statefulset.yaml
kubectl -n postgres-app rollout status statefulset/postgres --timeout=180s

sed "s|image: postgres-k8s-app:1.0.0|image: ${ECR_URI}|" k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml

kubectl -n postgres-app rollout status deployment/postgres-notes-app --timeout=180s
kubectl -n postgres-app get pods,pvc,svc -o wide
```

*(Optional automated deploy: `./scripts/deploy-eks.sh`, or for RDS: `USE_EXTERNAL_DB=true DB_HOST=<rds-endpoint> DB_SSLMODE=require DB_USER=postgres DB_PASSWORD='...' ./scripts/deploy-eks.sh`)*

### 6. Access the Application on EKS

```bash
export APP_URL="http://$(kubectl -n postgres-app get svc postgres-notes-app -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')"
echo "$APP_URL"
```

---

## Real-Time PostgreSQL & Kubernetes Troubleshooting Exercises

1. **Check health, readiness, and DB status:**
   ```bash
   curl -s "${APP_URL}/healthz" | jq
   curl -s "${APP_URL}/readyz" | jq
   curl -s "${APP_URL}/api/db/status" | jq
   ```

2. **Create, list, update, and delete records via REST API:**
   ```bash
   curl -s -X POST "${APP_URL}/api/notes" \
     -H "Content-Type: application/json" \
     -d '{"title":"EKS Pod Test","content":"Inserted through Kubernetes Service"}' | jq

   curl -s "${APP_URL}/api/notes" | jq
   curl -s -X PUT "${APP_URL}/api/notes/1" \
     -H "Content-Type: application/json" \
     -d '{"title":"Updated Note","content":"Edited via API"}' | jq
   ```

3. **Verify PVC Data Persistence across PostgreSQL Pod Deletion:**
   ```bash
   kubectl -n postgres-app delete pod postgres-0
   kubectl -n postgres-app wait --for=condition=Ready pod/postgres-0 --timeout=120s
   # Your notes are still intact on the PersistentVolumeClaim!
   curl -s "${APP_URL}/api/notes" | jq
   ```

4. **Test Kubernetes `readinessProbe` Behavior When DB Goes Down:**
   ```bash
   # Scale PostgreSQL StatefulSet to 0
   kubectl -n postgres-app scale statefulset/postgres --replicas=0

   # App pods stay Running (/healthz = 200) but become NotReady (/readyz = 503)
   kubectl -n postgres-app get pods -w
   # Restore PostgreSQL:
   kubectl -n postgres-app scale statefulset/postgres --replicas=1
   ```

5. **Inspect PostgreSQL Directly with `psql` inside the Cluster:**
   ```bash
   kubectl -n postgres-app exec -it postgres-0 -- sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT id, title, pod_name, created_at FROM notes;"'
   ```

6. **Test Load Balancing Across 2 Replicas:**
   Call `POST /api/notes` several times and check `pod_name` in the returned rows to see traffic distributed across both `postgres-notes-app` pods.

7. **Apply NetworkPolicy (Zero-Trust DB Access):**
   ```bash
   kubectl apply -f k8s/networkpolicy.yaml
   ```

---

## Cleanup

```bash
./scripts/cleanup.sh
# Or also remove the ECR repository:
DELETE_AWS_RESOURCES=true ./scripts/cleanup.sh
```
