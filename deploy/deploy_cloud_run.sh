#!/usr/bin/env bash
# Reproducible scale-to-zero Google Cloud Run deployment script (Section 11.3)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

: "${GCP_PROJECT_ID:?Set GCP_PROJECT_ID in environment or .env before deploying.}"

GCP_REGION="${GCP_REGION:-asia-south1}"
SERVICE_NAME="${SERVICE_NAME:-karnataka-aq-investigator}"
AR_REPO="${AR_REPO:-cloud-run-source-deploy}"
IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT_ID}/${AR_REPO}/${SERVICE_NAME}:latest"

echo "==> Configuring project ${GCP_PROJECT_ID} (${GCP_REGION})..."
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  --project "${GCP_PROJECT_ID}"

if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --location "${GCP_REGION}" \
  --project "${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${GCP_REGION}" \
    --project="${GCP_PROJECT_ID}"
fi

TMP_CLOUDBUILD="$(mktemp)"
trap 'rm -f "${TMP_CLOUDBUILD}"' EXIT

cat > "${TMP_CLOUDBUILD}" <<EOF
steps:
  - name: 'gcr.io/cloud-builders/docker'
    args:
      - 'build'
      - '-f'
      - 'deploy/Dockerfile'
      - '--build-arg'
      - 'VITE_GOOGLE_MAPS_API_KEY=\${_VITE_GOOGLE_MAPS_API_KEY}'
      - '-t'
      - '${IMAGE_URI}'
      - '.'
images:
  - '${IMAGE_URI}'
EOF

echo "==> Building container image via Cloud Build..."
gcloud builds submit "${REPO_ROOT}" \
  --project "${GCP_PROJECT_ID}" \
  --config "${TMP_CLOUDBUILD}" \
  --substitutions="_VITE_GOOGLE_MAPS_API_KEY=${VITE_GOOGLE_MAPS_API_KEY:-}"

ENV_VARS=(
  "DEFAULT_REGION_ID=${DEFAULT_REGION_ID:-karnataka}"
  "GEMINI_LEAD_MODEL=${GEMINI_LEAD_MODEL:-gemini-4-neon}"
  "GEMINI_FALLBACK_MODEL=${GEMINI_FALLBACK_MODEL:-gemini-4-hydrogen}"
  "GEMINI_SUBAGENT_MODEL=${GEMINI_SUBAGENT_MODEL:-gemini-4-hydrogen}"
  "GEMINI_DECISION_MODEL=${GEMINI_DECISION_MODEL:-gemini-decision-1}"
)

[[ -n "${GEMINI_API_KEY:-}" ]] && ENV_VARS+=("GEMINI_API_KEY=${GEMINI_API_KEY}")
[[ -n "${VITE_GOOGLE_MAPS_API_KEY:-}" ]] && ENV_VARS+=("VITE_GOOGLE_MAPS_API_KEY=${VITE_GOOGLE_MAPS_API_KEY}")
[[ -n "${GOOGLE_CSE_API_KEY:-}" ]] && ENV_VARS+=("GOOGLE_CSE_API_KEY=${GOOGLE_CSE_API_KEY}")
[[ -n "${GOOGLE_CSE_CX:-}" ]] && ENV_VARS+=("GOOGLE_CSE_CX=${GOOGLE_CSE_CX}")
[[ -n "${YOUTUBE_API_KEY:-}" ]] && ENV_VARS+=("YOUTUBE_API_KEY=${YOUTUBE_API_KEY}")

IFS=, eval 'ENV_VARS_CSV="${ENV_VARS[*]}"'

echo "==> Deploying scale-to-zero Cloud Run service (${SERVICE_NAME})..."
gcloud run deploy "${SERVICE_NAME}" \
  --project "${GCP_PROJECT_ID}" \
  --region "${GCP_REGION}" \
  --image "${IMAGE_URI}" \
  --platform managed \
  --allow-unauthenticated \
  --min-instances=0 \
  --max-instances=3 \
  --cpu=2 \
  --memory=2Gi \
  --timeout=300 \
  --port=8080 \
  --set-env-vars "${ENV_VARS_CSV}"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project "${GCP_PROJECT_ID}" \
  --region "${GCP_REGION}" \
  --format='value(status.url)')"

echo "==> Deployed successfully (min-instances=0, zero-login access): ${SERVICE_URL}"
