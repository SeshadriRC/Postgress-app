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
- `scripts/deploy-local.sh` — Optional automated deploy script for Kind, Minikube, or Docker Desktop Kubernetes
- `scripts/deploy-eks.sh` — Optional automated Amazon EKS build, ECR push, and deploy script (supports StatefulSet or external RDS)
- `scripts/cleanup.sh` — Optional teardown script for Kubernetes resources (and optional ECR cleanup)

---

## Prerequisites

- **Docker** and **kubectl**
- For local practice: **Kind**, **Minikube**, or **Docker Desktop** Kubernetes
- For Amazon EKS practice: **AWS CLI v2** and **eksctl** (plus **Amazon EBS CSI Driver** if using the in-cluster PostgreSQL `StatefulSet`)

---

## Option 1: Local Kubernetes Manual Step-by-Step (Kind / Minikube / Docker Desktop)

### 1. Run Unit Tests Locally

Verify the application before building the container image:

```bash
docker build -t postgres-k8s-app:1.0.0 .
docker run --rm -v "$PWD/app":/app -w /app postgres-k8s-app:1.0.0 pytest -v
```

*(Or locally with Python: `uv venv .venv && source .venv/bin/activate && uv pip install -r app/requirements.txt && PYTHONPATH=app pytest -v app/test_main.py`)*

### 2. Load Image into Your Local Cluster

- **Kind:**
  ```bash
  kind load docker-image postgres-k8s-app:1.0.0 --name <YOUR_KIND_CLUSTER_NAME>
  ```
- **Minikube:**
  ```bash
  minikube image load postgres-k8s-app:1.0.0
  ```
- **Docker Desktop Kubernetes:** No load step needed (shares the local Docker daemon).

### 3. Create Namespace, ServiceAccount, ConfigMap, and Secret

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml
kubectl apply -f k8s/configmap.yaml

kubectl -n postgres-app create secret generic postgres-credentials \
  --from-literal=DB_USER=appuser \
  --from-literal=DB_PASSWORD='CHANGE_ME_STRONG_PASSWORD'
```

*(Alternatively, copy `k8s/secret.example.yaml` to `k8s/secret.yaml`, edit `DB_PASSWORD`, and run `kubectl apply -f k8s/secret.yaml`.)*

### 4. Deploy PostgreSQL StatefulSet

```bash
kubectl apply -f k8s/postgres-statefulset.yaml
kubectl -n postgres-app rollout status statefulset/postgres --timeout=180s
kubectl -n postgres-app get pods,pvc,svc
```

### 5. Deploy FastAPI Application & Service

```bash
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/service.yaml
kubectl -n postgres-app rollout status deployment/postgres-notes-app --timeout=180s
kubectl -n postgres-app get pods,svc -o wide
```

### 6. Access Locally via Port-Forward

```bash
kubectl -n postgres-app port-forward svc/postgres-notes-app 8080:80
export APP_URL="http://localhost:8080"
```

Open `http://localhost:8080` in your browser or test with `curl`:

```bash
curl -s "${APP_URL}/healthz" | jq
curl -s "${APP_URL}/readyz" | jq
curl -s "${APP_URL}/api/db/status" | jq
```

*(Optional automated shortcut: `./scripts/deploy-local.sh`)*

---

## Option 2: Amazon EKS Manual Step-by-Step Practicals

### 1. Set Lab Environment Variables

```bash
export AWS_REGION="ap-south-1"
export EKS_CLUSTER_NAME="postgres-app-eks"
export AWS_ACCOUNT_ID="$(aws sts get-caller-identity --query Account --output text)"
export ECR_REPO="postgres-k8s-app"
export IMAGE_TAG="1.0.0"
export ECR_URI="${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com/${ECR_REPO}:${IMAGE_TAG}"
```

### 2. Create Amazon EKS Cluster (Skip If You Already Have One)

1. **Create the EKS control plane without a nodegroup:**
   ```bash
   eksctl create cluster --name="$EKS_CLUSTER_NAME" \
                         --region="$AWS_REGION" \
                         --zones="${AWS_REGION}a,${AWS_REGION}b" \
                         --without-nodegroup
   ```

2. **Associate the IAM OIDC provider (required for EBS CSI IRSA):**
   ```bash
   eksctl utils associate-iam-oidc-provider \
     --region "$AWS_REGION" \
     --cluster "$EKS_CLUSTER_NAME" \
     --approve
   ```

3. **Create the managed nodegroup:**
   ```bash
   eksctl create nodegroup --cluster="$EKS_CLUSTER_NAME" \
                           --region="$AWS_REGION" \
                           --name="${EKS_CLUSTER_NAME}-ng-private" \
                           --node-type=t3.medium \
                           --nodes-min=2 \
                           --nodes-max=3 \
                           --node-volume-size=20 \
                           --managed \
                           --full-ecr-access \
                           --alb-ingress-access \
                           --node-private-networking
   ```

4. **Update `~/.kube/config` and verify cluster nodes:**
   ```bash
   aws eks update-kubeconfig --region "$AWS_REGION" --name "$EKS_CLUSTER_NAME"
   kubectl get nodes
   ```

### 3. Install Amazon EBS CSI Driver (Required for StatefulSet PVCs on EKS)

EKS clusters require the `aws-ebs-csi-driver` add-on to dynamically provision `PersistentVolumeClaim`s for the PostgreSQL `StatefulSet`:

```bash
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

*(Skip this step if you are connecting to **Amazon RDS PostgreSQL** instead of running PostgreSQL inside EKS.)*

### 4. Build and Push Image to Amazon ECR

```bash
aws ecr create-repository --repository-name "$ECR_REPO" --region "$AWS_REGION" || true

aws ecr get-login-password --region "$AWS_REGION" \
  | docker login --username AWS --password-stdin "${AWS_ACCOUNT_ID}.dkr.ecr.${AWS_REGION}.amazonaws.com"

# Use --platform linux/amd64 when building on Apple Silicon/ARM for x86_64 EKS nodes
docker build --platform linux/amd64 -t "$ECR_URI" .
docker push "$ECR_URI"
```

### 5. Apply Namespace, ServiceAccount, ConfigMap, and Secret

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/serviceaccount.yaml
kubectl apply -f k8s/configmap.yaml

kubectl -n postgres-app create secret generic postgres-credentials \
  --from-literal=DB_USER=appuser \
  --from-literal=DB_PASSWORD='CHANGE_ME_STRONG_PASSWORD'
```

> **Using Amazon RDS PostgreSQL instead of in-cluster PostgreSQL?**
> Update `k8s/configmap.yaml` (or patch it) with `DB_HOST: "<your-rds-endpoint>"`, `DB_NAME: "<your-db-name>"`, and `DB_SSLMODE: "require"`, create `postgres-credentials` with your RDS username/password, and skip **Step 6a** below.

### 6. Deploy PostgreSQL & FastAPI Application to EKS

**6a. Deploy in-cluster PostgreSQL StatefulSet (skip if using RDS):**
```bash
kubectl apply -f k8s/postgres-statefulset.yaml
kubectl -n postgres-app rollout status statefulset/postgres --timeout=180s
```

**6b. Deploy FastAPI Deployment & LoadBalancer Service:**
```bash
sed "s|image: postgres-k8s-app:1.0.0|image: ${ECR_URI}|" k8s/deployment.yaml | kubectl apply -f -
kubectl apply -f k8s/service.yaml

kubectl -n postgres-app rollout status deployment/postgres-notes-app --timeout=180s
kubectl -n postgres-app get pods,pvc,svc -o wide
```

*(Optional automated shortcut: `./scripts/deploy-eks.sh`, or for RDS: `USE_EXTERNAL_DB=true DB_HOST=<rds-endpoint> DB_SSLMODE=require DB_USER=postgres DB_PASSWORD='...' ./scripts/deploy-eks.sh`)*

### 7. Access the Application on EKS

- **Via AWS LoadBalancer (Browser / Public Endpoint):**
  ```bash
  kubectl -n postgres-app get svc postgres-notes-app -w
  # Once EXTERNAL-IP (ELB/NLB hostname) appears:
  export APP_URL="http://$(kubectl -n postgres-app get svc postgres-notes-app -o jsonpath='{.status.loadBalancer.ingress[0].hostname}')"
  echo "$APP_URL"
  ```
- **Via Port-Forward (Private / No Public Exposure):**
  ```bash
  kubectl -n postgres-app port-forward svc/postgres-notes-app 8080:80
  export APP_URL="http://localhost:8080"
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
   curl -s -X DELETE "${APP_URL}/api/notes/1" | jq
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

## Cleanup (Manual Step-by-Step)

1. **Delete Kubernetes namespace (removes Deployments, StatefulSet, PVCs, ConfigMap, Secret, and Service):**
   ```bash
   kubectl delete namespace postgres-app || true
   ```

2. **Delete ECR repository (EKS labs only):**
   ```bash
   aws ecr delete-repository --repository-name "$ECR_REPO" --region "$AWS_REGION" --force || true
   ```

3. **Delete the lab EKS cluster (if you created a dedicated one):**
   ```bash
   eksctl delete cluster --name "$EKS_CLUSTER_NAME" --region "$AWS_REGION"
   ```

*(Optional helper script is also included in `scripts/cleanup.sh`.)*
