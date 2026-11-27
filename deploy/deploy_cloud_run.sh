#!/usr/bin/env bash
# Reproducible scale-to-zero Google Cloud Run deployment script (Section 11.3)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

ENABLE_APIS="${ENABLE_APIS:-false}"
while [[ $# -gt 0 ]]; do
  case "$1" in
    --enable-apis)
      ENABLE_APIS="true"
      shift
      ;;
    -h|--help)
      cat <<USAGE
Usage: $(basename "$0") [--enable-apis]

Options:
  --enable-apis   Enable run, cloudbuild, and artifactregistry APIs (or set ENABLE_APIS=true).

Environment Variables:
  GCP_PROJECT_ID          Required target Google Cloud project ID.
  GCP_REGION              Cloud Run & Artifact Registry region (default: asia-south1).
  ALLOW_UNAUTHENTICATED   Set to 'true' (default) for --allow-unauthenticated or 'false' for --no-allow-unauthenticated.
  CLOUD_BUILD_REGION      Optional regional worker pool for gcloud builds submit.
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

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
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-true}"
IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT_ID}/${AR_REPO}/${SERVICE_NAME}:latest"

if [[ "${ALLOW_UNAUTHENTICATED,,}" == "true" || "${ALLOW_UNAUTHENTICATED}" == "1" ]]; then
  AUTH_FLAG="--allow-unauthenticated"
else
  AUTH_FLAG="--no-allow-unauthenticated"
fi

echo "==> Configuring project ${GCP_PROJECT_ID} (${GCP_REGION})..."
if [[ "${ENABLE_APIS,,}" == "true" || "${ENABLE_APIS}" == "1" ]]; then
  echo "==> Enabling required Google Cloud APIs (--enable-apis)..."
  gcloud services enable \
    run.googleapis.com \
    cloudbuild.googleapis.com \
    artifactregistry.googleapis.com \
    --project="${GCP_PROJECT_ID}" \
    --quiet
else
  echo "==> Skipping proactive 'gcloud services enable' (pass --enable-apis if APIs are not yet enabled)."
fi

if ! gcloud artifacts repositories describe "${AR_REPO}" \
  --location="${GCP_REGION}" \
  --project="${GCP_PROJECT_ID}" \
  --quiet >/dev/null 2>&1; then
  gcloud artifacts repositories create "${AR_REPO}" \
    --repository-format=docker \
    --location="${GCP_REGION}" \
    --project="${GCP_PROJECT_ID}" \
    --quiet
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

BUILD_ARGS=(
  "${REPO_ROOT}"
  "--project=${GCP_PROJECT_ID}"
  "--config=${TMP_CLOUDBUILD}"
  "--substitutions=_VITE_GOOGLE_MAPS_API_KEY=${VITE_GOOGLE_MAPS_API_KEY:-}"
  "--quiet"
)
if [[ -n "${CLOUD_BUILD_REGION:-}" ]]; then
  BUILD_ARGS+=("--region=${CLOUD_BUILD_REGION}")
fi

echo "==> Building container image via Cloud Build..."
gcloud builds submit "${BUILD_ARGS[@]}"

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

echo "==> Deploying scale-to-zero Cloud Run service (${SERVICE_NAME}, ${AUTH_FLAG})..."
gcloud run deploy "${SERVICE_NAME}" \
  --project="${GCP_PROJECT_ID}" \
  --region="${GCP_REGION}" \
  --image="${IMAGE_URI}" \
  --platform=managed \
  "${AUTH_FLAG}" \
  --min-instances=0 \
  --max-instances=3 \
  --cpu=2 \
  --memory=2Gi \
  --timeout=300 \
  --port=8080 \
  --set-env-vars="${ENV_VARS_CSV}" \
  --quiet

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project="${GCP_PROJECT_ID}" \
  --region="${GCP_REGION}" \
  --format='value(status.url)' \
  --quiet)"

echo "==> Deployed successfully (min-instances=0, ${AUTH_FLAG}): ${SERVICE_URL}"
