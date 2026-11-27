#!/usr/bin/env bash
# Reproducible scale-to-zero Google Cloud Run deployment script (Section 11.3)
# Zero secrets in Docker build-args, Cloud Build logs, CLI flags, or plain-text Cloud Run env vars.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

CLI_ENABLE_APIS=""
CLI_AUTO_PROVISION_KEYS=""
CLI_GRANT_SECRET_IAM=""
CLI_ALLOW_UNAUTHENTICATED=""
CLI_GCP_PROJECT_ID=""
CLI_GCP_REGION=""
CLI_SERVICE_ACCOUNT=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --enable-apis)
      CLI_ENABLE_APIS="true"
      shift
      ;;
    --auto-provision-keys)
      CLI_AUTO_PROVISION_KEYS="true"
      shift
      ;;
    --no-auto-provision-keys)
      CLI_AUTO_PROVISION_KEYS="false"
      shift
      ;;
    --grant-secret-iam)
      CLI_GRANT_SECRET_IAM="true"
      shift
      ;;
    --no-grant-secret-iam)
      CLI_GRANT_SECRET_IAM="false"
      shift
      ;;
    --allow-unauthenticated)
      CLI_ALLOW_UNAUTHENTICATED="true"
      shift
      ;;
    --no-allow-unauthenticated)
      CLI_ALLOW_UNAUTHENTICATED="false"
      shift
      ;;
    --project=*)
      CLI_GCP_PROJECT_ID="${1#*=}"
      shift
      ;;
    --project)
      [[ $# -ge 2 ]] || { echo "Missing value for --project" >&2; exit 2; }
      CLI_GCP_PROJECT_ID="$2"
      shift 2
      ;;
    --region=*)
      CLI_GCP_REGION="${1#*=}"
      shift
      ;;
    --region)
      [[ $# -ge 2 ]] || { echo "Missing value for --region" >&2; exit 2; }
      CLI_GCP_REGION="$2"
      shift 2
      ;;
    --service-account=*)
      CLI_SERVICE_ACCOUNT="${1#*=}"
      shift
      ;;
    --service-account)
      [[ $# -ge 2 ]] || { echo "Missing value for --service-account" >&2; exit 2; }
      CLI_SERVICE_ACCOUNT="$2"
      shift 2
      ;;
    -h|--help)
      cat <<USAGE
Usage: $(basename "$0") [OPTIONS]

Deploys the Karnataka Air-Quality Anomaly Investigator to Google Cloud Run with:
  - Zero Docker build-args or Cloud Build substitutions (runtime Maps JS hydration via /api/public-config)
  - Automated discovery/reuse or provisioning of API-restricted GCP API keys
  - GCP Secret Manager storage & Cloud Run --set-secrets mounting for all API keys
  - Post-deploy HTTP referrer lock on the Maps JS API key to the Cloud Run service URL

Options:
  --enable-apis               Enable required GCP APIs (run, cloudbuild, artifactregistry,
                              secretmanager, apikeys, generativelanguage, maps-backend, youtube).
  --auto-provision-keys       Discover existing API-restricted GCP keys (matching displayName or
                              generativelanguage/maps-backend API targets) or create strictly scoped
                              keys (karnataka-aq-backend-key & karnataka-aq-maps-js-key), and lock
                              Maps JS HTTP referrers after deployment.
  --no-auto-provision-keys    Disable automatic GCP API key discovery/provisioning when .env keys are absent.
  --grant-secret-iam          Grant roles/secretmanager.secretAccessor on managed secrets to the
                              Cloud Run runtime service account.
  --no-grant-secret-iam       Skip IAM policy binding changes on Secret Manager secrets (default).
  --allow-unauthenticated     Allow public unauthenticated HTTP access to Cloud Run (default).
  --no-allow-unauthenticated  Require IAM authentication for Cloud Run invocations.
  --project <PROJECT_ID>      Target Google Cloud project ID (auto-discovered from gcloud if omitted).
  --region <REGION>           Cloud Run & Artifact Registry region (default: asia-south1).
  --service-account <EMAIL>   Explicit Cloud Run runtime service account email.
  -h, --help                  Show this help message and exit.

Environment Variables:
  GCP_PROJECT_ID              Target Google Cloud project ID (auto-discovered if unset).
  GCP_REGION                  Cloud Run & Artifact Registry region (default: asia-south1).
  ENABLE_APIS                 Set 'true' to enable required GCP APIs (default: false).
  AUTO_PROVISION_KEYS         Set 'true', 'false', or 'auto' (default: auto).
  GRANT_SECRET_IAM            Set 'true' to bind roles/secretmanager.secretAccessor (default: false).
  ALLOW_UNAUTHENTICATED       Set 'true' (default) or 'false' for Cloud Run ingress auth.
  CLOUD_RUN_SERVICE_ACCOUNT   Optional custom runtime service account email.
  CLOUD_BUILD_REGION          Optional regional worker pool for gcloud builds submit.
USAGE
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 2
      ;;
  esac
done

# Preserve caller environment overrides so empty assignments in .env do not clobber them
CALLER_GCP_PROJECT_ID="${GCP_PROJECT_ID:-}"
CALLER_GCP_REGION="${GCP_REGION:-}"
CALLER_ENABLE_APIS="${ENABLE_APIS:-}"
CALLER_AUTO_PROVISION_KEYS="${AUTO_PROVISION_KEYS:-}"
CALLER_GRANT_SECRET_IAM="${GRANT_SECRET_IAM:-}"
CALLER_ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-}"
CALLER_SERVICE_ACCOUNT="${CLOUD_RUN_SERVICE_ACCOUNT:-}"
CALLER_GEMINI_API_KEY="${GEMINI_API_KEY:-}"
CALLER_GOOGLE_MAPS_API_KEY="${GOOGLE_MAPS_API_KEY:-}"
CALLER_VITE_GOOGLE_MAPS_API_KEY="${VITE_GOOGLE_MAPS_API_KEY:-}"
CALLER_YOUTUBE_API_KEY="${YOUTUBE_API_KEY:-}"
CALLER_GOOGLE_CSE_API_KEY="${GOOGLE_CSE_API_KEY:-}"
CALLER_GOOGLE_CSE_CX="${GOOGLE_CSE_CX:-}"
CALLER_OPENAQ_API_KEY="${OPENAQ_API_KEY:-}"
CALLER_DATA_GOV_IN_API_KEY="${DATA_GOV_IN_API_KEY:-}"

if [[ -f "${REPO_ROOT}/.env" ]]; then
  { set +x; } 2>/dev/null
  set -a
  # shellcheck disable=SC1091
  source "${REPO_ROOT}/.env"
  set +a
fi

[[ -n "${CALLER_GCP_PROJECT_ID}" ]] && GCP_PROJECT_ID="${CALLER_GCP_PROJECT_ID}"
[[ -n "${CALLER_GCP_REGION}" ]] && GCP_REGION="${CALLER_GCP_REGION}"
[[ -n "${CALLER_ENABLE_APIS}" ]] && ENABLE_APIS="${CALLER_ENABLE_APIS}"
[[ -n "${CALLER_AUTO_PROVISION_KEYS}" ]] && AUTO_PROVISION_KEYS="${CALLER_AUTO_PROVISION_KEYS}"
[[ -n "${CALLER_GRANT_SECRET_IAM}" ]] && GRANT_SECRET_IAM="${CALLER_GRANT_SECRET_IAM}"
[[ -n "${CALLER_ALLOW_UNAUTHENTICATED}" ]] && ALLOW_UNAUTHENTICATED="${CALLER_ALLOW_UNAUTHENTICATED}"
[[ -n "${CALLER_SERVICE_ACCOUNT}" ]] && CLOUD_RUN_SERVICE_ACCOUNT="${CALLER_SERVICE_ACCOUNT}"
[[ -n "${CALLER_GEMINI_API_KEY}" ]] && GEMINI_API_KEY="${CALLER_GEMINI_API_KEY}"
[[ -n "${CALLER_GOOGLE_MAPS_API_KEY}" ]] && GOOGLE_MAPS_API_KEY="${CALLER_GOOGLE_MAPS_API_KEY}"
[[ -n "${CALLER_VITE_GOOGLE_MAPS_API_KEY}" ]] && VITE_GOOGLE_MAPS_API_KEY="${CALLER_VITE_GOOGLE_MAPS_API_KEY}"
[[ -n "${CALLER_YOUTUBE_API_KEY}" ]] && YOUTUBE_API_KEY="${CALLER_YOUTUBE_API_KEY}"
[[ -n "${CALLER_GOOGLE_CSE_API_KEY}" ]] && GOOGLE_CSE_API_KEY="${CALLER_GOOGLE_CSE_API_KEY}"
[[ -n "${CALLER_GOOGLE_CSE_CX}" ]] && GOOGLE_CSE_CX="${CALLER_GOOGLE_CSE_CX}"
[[ -n "${CALLER_OPENAQ_API_KEY}" ]] && OPENAQ_API_KEY="${CALLER_OPENAQ_API_KEY}"
[[ -n "${CALLER_DATA_GOV_IN_API_KEY}" ]] && DATA_GOV_IN_API_KEY="${CALLER_DATA_GOV_IN_API_KEY}"

[[ -n "${CLI_GCP_PROJECT_ID}" ]] && GCP_PROJECT_ID="${CLI_GCP_PROJECT_ID}"
[[ -n "${CLI_GCP_REGION}" ]] && GCP_REGION="${CLI_GCP_REGION}"
[[ -n "${CLI_ENABLE_APIS}" ]] && ENABLE_APIS="${CLI_ENABLE_APIS}"
[[ -n "${CLI_AUTO_PROVISION_KEYS}" ]] && AUTO_PROVISION_KEYS="${CLI_AUTO_PROVISION_KEYS}"
[[ -n "${CLI_GRANT_SECRET_IAM}" ]] && GRANT_SECRET_IAM="${CLI_GRANT_SECRET_IAM}"
[[ -n "${CLI_ALLOW_UNAUTHENTICATED}" ]] && ALLOW_UNAUTHENTICATED="${CLI_ALLOW_UNAUTHENTICATED}"
[[ -n "${CLI_SERVICE_ACCOUNT}" ]] && CLOUD_RUN_SERVICE_ACCOUNT="${CLI_SERVICE_ACCOUNT}"

# Support legacy VITE_GOOGLE_MAPS_API_KEY from local .env as fallback for canonical GOOGLE_MAPS_API_KEY
if [[ -z "${GOOGLE_MAPS_API_KEY:-}" && -n "${VITE_GOOGLE_MAPS_API_KEY:-}" ]]; then
  GOOGLE_MAPS_API_KEY="${VITE_GOOGLE_MAPS_API_KEY}"
fi

# Auto-discover GCP_PROJECT_ID from active gcloud config or unambiguous single active project
if [[ -z "${GCP_PROJECT_ID:-}" ]]; then
  CFG_PROJECT="$(gcloud config get-value project --quiet 2>/dev/null || true)"
  if [[ -n "${CFG_PROJECT}" && "${CFG_PROJECT}" != "(unset)" ]]; then
    GCP_PROJECT_ID="${CFG_PROJECT}"
    echo "==> Auto-discovered GCP_PROJECT_ID from gcloud config: ${GCP_PROJECT_ID}"
  else
    mapfile -t ACTIVE_PROJECTS < <(
      gcloud projects list \
        --filter="lifecycleState=ACTIVE" \
        --limit=2 \
        --format='value(projectId)' \
        --quiet 2>/dev/null | sed '/^[[:space:]]*$/d'
    )
    if [[ "${#ACTIVE_PROJECTS[@]}" -eq 1 ]]; then
      GCP_PROJECT_ID="${ACTIVE_PROJECTS[0]}"
      echo "==> Auto-discovered single active GCP project: ${GCP_PROJECT_ID}"
    else
      echo "ERROR: Could not unambiguously determine GCP_PROJECT_ID." >&2
      echo "Set GCP_PROJECT_ID in environment/.env, pass --project=<ID>, or run 'gcloud config set project <ID>' after 'gcloud auth login'." >&2
      exit 1
    fi
  fi
fi

GCP_REGION="${GCP_REGION:-asia-south1}"
SERVICE_NAME="${SERVICE_NAME:-karnataka-aq-investigator}"
AR_REPO="${AR_REPO:-cloud-run-source-deploy}"
ENABLE_APIS="${ENABLE_APIS:-false}"
AUTO_PROVISION_KEYS="${AUTO_PROVISION_KEYS:-auto}"
GRANT_SECRET_IAM="${GRANT_SECRET_IAM:-false}"
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-true}"
CLOUD_RUN_SERVICE_ACCOUNT="${CLOUD_RUN_SERVICE_ACCOUNT:-}"
IMAGE_URI="${GCP_REGION}-docker.pkg.dev/${GCP_PROJECT_ID}/${AR_REPO}/${SERVICE_NAME}:latest"

is_truthy() {
  local val="${1:-}"
  [[ "${val,,}" == "true" || "${val}" == "1" || "${val,,}" == "yes" ]]
}

if is_truthy "${ALLOW_UNAUTHENTICATED}"; then
  AUTH_FLAG="--allow-unauthenticated"
else
  AUTH_FLAG="--no-allow-unauthenticated"
fi

TMP_CLOUDBUILD="$(mktemp)"
TMP_GCLOUD_ERR="$(mktemp)"
cleanup() {
  rm -f "${TMP_CLOUDBUILD}" "${TMP_GCLOUD_ERR}"
}
trap cleanup EXIT

echo "==> Configuring project ${GCP_PROJECT_ID} (${GCP_REGION})..."
if is_truthy "${ENABLE_APIS}"; then
  echo "==> Enabling required Google Cloud APIs (--enable-apis)..."
  gcloud services enable \
    run.googleapis.com \
    cloudbuild.googleapis.com \
    artifactregistry.googleapis.com \
    secretmanager.googleapis.com \
    apikeys.googleapis.com \
    generativelanguage.googleapis.com \
    maps-backend.googleapis.com \
    youtube.googleapis.com \
    --project="${GCP_PROJECT_ID}" \
    --quiet
else
  echo "==> Skipping proactive 'gcloud services enable' (pass --enable-apis if required APIs are not yet enabled)."
fi

# Cached metadata-only JSON from 'gcloud services api-keys list' (contains NO key strings)
CACHED_API_KEYS_JSON=""
refresh_api_keys_cache() {
  CACHED_API_KEYS_JSON="$(gcloud services api-keys list \
    --project="${GCP_PROJECT_ID}" \
    --limit=50 \
    --format='json(name,displayName,restrictions)' \
    --quiet 2>"${TMP_GCLOUD_ERR}" || echo "[]")"
  : > "${TMP_GCLOUD_ERR}"
  [[ -n "${CACHED_API_KEYS_JSON}" ]] || CACHED_API_KEYS_JSON="[]"
}

# Select an existing key resource name matching preferred displayName first, then matching API target restriction.
find_existing_scoped_key() {
  local preferred_display_name="$1"
  local required_service="$2"
  python3 - "${preferred_display_name}" "${required_service}" "${CACHED_API_KEYS_JSON}" <<'PY'
import json
import sys

preferred_name = sys.argv[1]
required_svc = sys.argv[2].lower()
try:
    items = json.loads(sys.argv[3]) or []
except Exception:
    items = []

def services_of(item):
    targets = ((item.get("restrictions") or {}).get("apiTargets")) or []
    return {str(t.get("service", "")).lower() for t in targets if isinstance(t, dict)}

# Priority 1: exact displayName match
for item in items:
    if item.get("displayName") == preferred_name:
        svcs = services_of(item)
        if not svcs or required_svc in svcs:
            print(item.get("name", ""))
            sys.exit(0)

# Priority 2: project-specific key ("AQI Project") restricted to required_svc
for item in items:
    if item.get("displayName") == "AQI Project" and required_svc in services_of(item):
        print(item.get("name", ""))
        sys.exit(0)

# Priority 3: any existing key whose apiTargets explicitly includes required_svc
for item in items:
    if required_svc in services_of(item):
        print(item.get("name", ""))
        sys.exit(0)
PY
}

key_allows_service() {
  local key_resource_name="$1"
  local target_service="$2"
  python3 - "${key_resource_name}" "${target_service}" "${CACHED_API_KEYS_JSON}" <<'PY'
import json
import sys

key_name = sys.argv[1]
svc = sys.argv[2].lower()
try:
    items = json.loads(sys.argv[3]) or []
except Exception:
    items = []

for item in items:
    if item.get("name") == key_name:
        targets = ((item.get("restrictions") or {}).get("apiTargets")) or []
        svcs = {str(t.get("service", "")).lower() for t in targets if isinstance(t, dict)}
        sys.exit(0 if svc in svcs else 1)
sys.exit(1)
PY
}

# Discover existing API-restricted GCP key or create a new strictly scoped key without printing key strings.
# Sets RESOLVED_API_KEY_NAME, RESOLVED_API_KEY_STRING, and RESOLVED_KEY_WAS_CREATED in bash memory only.
RESOLVED_API_KEY_NAME=""
RESOLVED_API_KEY_STRING=""
RESOLVED_KEY_WAS_CREATED="false"
ensure_scoped_api_key() {
  { set +x; } 2>/dev/null
  local display_name="$1"
  local primary_service="$2"
  shift 2
  local api_target_args=("$@")

  RESOLVED_API_KEY_NAME=""
  RESOLVED_API_KEY_STRING=""
  RESOLVED_KEY_WAS_CREATED="false"

  [[ -n "${CACHED_API_KEYS_JSON}" ]] || refresh_api_keys_cache
  RESOLVED_API_KEY_NAME="$(find_existing_scoped_key "${display_name}" "${primary_service}")"

  if [[ -n "${RESOLVED_API_KEY_NAME}" ]]; then
    echo "==> Reusing existing scoped GCP API key (${RESOLVED_API_KEY_NAME}) for ${primary_service}..."
  else
    echo "==> Provisioning scoped GCP API key '${display_name}'..."
    if RESOLVED_API_KEY_NAME="$(gcloud services api-keys create \
      --project="${GCP_PROJECT_ID}" \
      --display-name="${display_name}" \
      "${api_target_args[@]}" \
      --format='value(response.name)' \
      --quiet 2>"${TMP_GCLOUD_ERR}")"; then
      RESOLVED_KEY_WAS_CREATED="true"
      : > "${TMP_GCLOUD_ERR}"
      refresh_api_keys_cache
      if [[ -z "${RESOLVED_API_KEY_NAME}" ]]; then
        RESOLVED_API_KEY_NAME="$(find_existing_scoped_key "${display_name}" "${primary_service}")"
      fi
    elif grep -Eiq "PERMISSION_DENIED|403" "${TMP_GCLOUD_ERR}"; then
      echo "WARNING: Skipping 'gcloud services api-keys create' for '${display_name}' (403 PERMISSION_DENIED — active account lacks roles/serviceusage.apiKeysAdmin)." >&2
      : > "${TMP_GCLOUD_ERR}"
      return 0
    else
      grep -v '"keyString"' "${TMP_GCLOUD_ERR}" >&2 || true
      echo "ERROR: Failed to create API key '${display_name}' (ensure apikeys.googleapis.com is enabled via --enable-apis)." >&2
      exit 1
    fi
  fi

  if [[ -z "${RESOLVED_API_KEY_NAME}" ]]; then
    echo "WARNING: Could not resolve an API key resource for '${display_name}'." >&2
    return 0
  fi

  if ! RESOLVED_API_KEY_STRING="$(gcloud services api-keys get-key-string "${RESOLVED_API_KEY_NAME}" \
    --project="${GCP_PROJECT_ID}" \
    --format='value(keyString)' \
    --quiet 2>"${TMP_GCLOUD_ERR}")"; then
    cat "${TMP_GCLOUD_ERR}" >&2 || true
    echo "ERROR: Failed to fetch keyString for '${RESOLVED_API_KEY_NAME}'." >&2
    exit 1
  fi
  : > "${TMP_GCLOUD_ERR}"
}

MANAGED_MAPS_KEY_NAME=""
if [[ "${AUTO_PROVISION_KEYS,,}" != "false" && "${AUTO_PROVISION_KEYS}" != "0" ]]; then
  if is_truthy "${AUTO_PROVISION_KEYS}" || [[ -z "${GEMINI_API_KEY:-}" ]]; then
    if is_truthy "${AUTO_PROVISION_KEYS}" || [[ -z "${GEMINI_API_KEY:-}" || -z "${YOUTUBE_API_KEY:-}" ]]; then
      ensure_scoped_api_key "karnataka-aq-backend-key" "generativelanguage.googleapis.com" \
        "--api-target=service=generativelanguage.googleapis.com" \
        "--api-target=service=youtube.googleapis.com"
      if [[ -n "${RESOLVED_API_KEY_STRING}" ]]; then
        [[ -z "${GEMINI_API_KEY:-}" ]] && GEMINI_API_KEY="${RESOLVED_API_KEY_STRING}"
        if [[ -z "${YOUTUBE_API_KEY:-}" ]] && { [[ "${RESOLVED_KEY_WAS_CREATED}" == "true" ]] || key_allows_service "${RESOLVED_API_KEY_NAME}" "youtube.googleapis.com"; }; then
          YOUTUBE_API_KEY="${RESOLVED_API_KEY_STRING}"
        fi
      fi
      RESOLVED_API_KEY_STRING=""

      # If YOUTUBE_API_KEY is still unset, check if another existing key explicitly authorizes youtube.googleapis.com
      if [[ -z "${YOUTUBE_API_KEY:-}" ]]; then
        YT_EXISTING_KEY_NAME="$(find_existing_scoped_key "karnataka-aq-backend-key" "youtube.googleapis.com")"
        if [[ -n "${YT_EXISTING_KEY_NAME}" ]]; then
          YOUTUBE_API_KEY="$(gcloud services api-keys get-key-string "${YT_EXISTING_KEY_NAME}" \
            --project="${GCP_PROJECT_ID}" \
            --format='value(keyString)' \
            --quiet 2>/dev/null || true)"
        fi
      fi
    fi
  fi

  if is_truthy "${AUTO_PROVISION_KEYS}" || [[ -z "${GOOGLE_MAPS_API_KEY:-}" ]]; then
    ensure_scoped_api_key "karnataka-aq-maps-js-key" "maps-backend.googleapis.com" \
      "--api-target=service=maps-backend.googleapis.com"
    if [[ -n "${RESOLVED_API_KEY_NAME}" ]]; then
      MANAGED_MAPS_KEY_NAME="${RESOLVED_API_KEY_NAME}"
    fi
    if [[ -n "${RESOLVED_API_KEY_STRING}" && -z "${GOOGLE_MAPS_API_KEY:-}" ]]; then
      GOOGLE_MAPS_API_KEY="${RESOLVED_API_KEY_STRING}"
    fi
    RESOLVED_API_KEY_STRING=""
  fi
fi

if [[ -z "${GEMINI_API_KEY:-}" ]]; then
  echo "ERROR: GEMINI_API_KEY is unset and no accessible GCP Gemini API key was found. Provide GEMINI_API_KEY in .env or grant apiKeysAdmin for --auto-provision-keys." >&2
  exit 1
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

# Zero build-args or substitutions: frontend hydrates Maps key at runtime via GET /api/public-config
cat > "${TMP_CLOUDBUILD}" <<EOF
steps:
  - name: 'gcr.io/cloud-builders/docker'
    args:
      - 'build'
      - '-f'
      - 'deploy/Dockerfile'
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
  "--quiet"
)
if [[ -n "${CLOUD_BUILD_REGION:-}" ]]; then
  BUILD_ARGS+=("--region=${CLOUD_BUILD_REGION}")
fi

echo "==> Building zero-secret container image via Cloud Build..."
gcloud builds submit "${BUILD_ARGS[@]}"

# Resolve Cloud Run runtime service account when granting Secret Manager IAM bindings
RUNTIME_SERVICE_ACCOUNT="${CLOUD_RUN_SERVICE_ACCOUNT}"
if is_truthy "${GRANT_SECRET_IAM}" && [[ -z "${RUNTIME_SERVICE_ACCOUNT}" ]]; then
  PROJECT_NUMBER="$(gcloud projects describe "${GCP_PROJECT_ID}" \
    --format='value(projectNumber)' \
    --quiet)"
  if [[ -z "${PROJECT_NUMBER}" ]]; then
    echo "ERROR: Could not determine projectNumber for ${GCP_PROJECT_ID} to grant Secret Manager IAM." >&2
    exit 1
  fi
  RUNTIME_SERVICE_ACCOUNT="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
fi

if ! is_truthy "${GRANT_SECRET_IAM}"; then
  echo "==> Skipping Secret Manager IAM policy bindings (pass --grant-secret-iam to grant roles/secretmanager.secretAccessor to the runtime service account)."
fi

SECRET_BINDINGS=()
upsert_secret() {
  { set +x; } 2>/dev/null
  local env_var_name="$1"
  local secret_name="$2"
  local secret_val="${!env_var_name:-}"
  if [[ -z "${secret_val}" ]]; then
    return 0
  fi

  echo "==> Storing ${env_var_name} in Secret Manager secret '${secret_name}'..."
  if ! gcloud secrets describe "${secret_name}" \
    --project="${GCP_PROJECT_ID}" \
    --quiet >/dev/null 2>&1; then
    gcloud secrets create "${secret_name}" \
      --replication-policy=automatic \
      --project="${GCP_PROJECT_ID}" \
      --quiet >/dev/null
  fi

  printf '%s' "${secret_val}" | gcloud secrets versions add "${secret_name}" \
    --data-file=- \
    --project="${GCP_PROJECT_ID}" \
    --quiet >/dev/null

  if is_truthy "${GRANT_SECRET_IAM}"; then
    gcloud secrets add-iam-policy-binding "${secret_name}" \
      --member="serviceAccount:${RUNTIME_SERVICE_ACCOUNT}" \
      --role="roles/secretmanager.secretAccessor" \
      --project="${GCP_PROJECT_ID}" \
      --quiet >/dev/null
  fi

  SECRET_BINDINGS+=("${env_var_name}=${secret_name}:latest")
}

upsert_secret "GEMINI_API_KEY" "karnataka-aq-gemini-key"
upsert_secret "GOOGLE_MAPS_API_KEY" "karnataka-aq-maps-js-key"
upsert_secret "YOUTUBE_API_KEY" "karnataka-aq-youtube-key"
upsert_secret "GOOGLE_CSE_API_KEY" "karnataka-aq-cse-key"
upsert_secret "OPENAQ_API_KEY" "karnataka-aq-openaq-key"
upsert_secret "DATA_GOV_IN_API_KEY" "karnataka-aq-datagovin-key"

# Non-secret configuration ONLY in --set-env-vars
ENV_VARS=(
  "DEFAULT_REGION_ID=${DEFAULT_REGION_ID:-karnataka}"
  "GEMINI_LEAD_MODEL=${GEMINI_LEAD_MODEL:-gemini-4-neon}"
  "GEMINI_FALLBACK_MODEL=${GEMINI_FALLBACK_MODEL:-gemini-4-hydrogen}"
  "GEMINI_SUBAGENT_MODEL=${GEMINI_SUBAGENT_MODEL:-gemini-4-hydrogen}"
  "GEMINI_DECISION_MODEL=${GEMINI_DECISION_MODEL:-gemini-decision-1}"
)
[[ -n "${GOOGLE_CSE_CX:-}" ]] && ENV_VARS+=("GOOGLE_CSE_CX=${GOOGLE_CSE_CX}")

IFS=, eval 'ENV_VARS_CSV="${ENV_VARS[*]}"'

DEPLOY_ARGS=(
  "${SERVICE_NAME}"
  "--project=${GCP_PROJECT_ID}"
  "--region=${GCP_REGION}"
  "--image=${IMAGE_URI}"
  "--platform=managed"
  "${AUTH_FLAG}"
  "--min-instances=0"
  "--max-instances=3"
  "--cpu=2"
  "--memory=2Gi"
  "--timeout=300"
  "--port=8080"
  "--set-env-vars=${ENV_VARS_CSV}"
  "--quiet"
)

if [[ -n "${CLOUD_RUN_SERVICE_ACCOUNT}" ]]; then
  DEPLOY_ARGS+=("--service-account=${CLOUD_RUN_SERVICE_ACCOUNT}")
fi

if [[ "${#SECRET_BINDINGS[@]}" -gt 0 ]]; then
  IFS=, eval 'SECRET_BINDINGS_CSV="${SECRET_BINDINGS[*]}"'
  DEPLOY_ARGS+=("--set-secrets=${SECRET_BINDINGS_CSV}")
else
  DEPLOY_ARGS+=("--clear-secrets")
fi

echo "==> Deploying scale-to-zero Cloud Run service (${SERVICE_NAME}, ${AUTH_FLAG})..."
gcloud run deploy "${DEPLOY_ARGS[@]}"

SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project="${GCP_PROJECT_ID}" \
  --region="${GCP_REGION}" \
  --format='value(status.url)' \
  --quiet)"

if [[ -n "${MANAGED_MAPS_KEY_NAME}" && -n "${SERVICE_URL}" ]]; then
  NORMALIZED_SERVICE_URL="${SERVICE_URL%/}"
  echo "==> Locking '${MANAGED_MAPS_KEY_NAME}' HTTP referrers to ${NORMALIZED_SERVICE_URL}/* and localhost..."
  if ! gcloud services api-keys update "${MANAGED_MAPS_KEY_NAME}" \
    --project="${GCP_PROJECT_ID}" \
    --allowed-referrers="${NORMALIZED_SERVICE_URL}/*,http://localhost:*,http://127.0.0.1:*" \
    --api-target=service=maps-backend.googleapis.com \
    --no-check-existing-usage \
    --quiet >/dev/null 2>"${TMP_GCLOUD_ERR}"; then
    if grep -Eiq "PERMISSION_DENIED|403" "${TMP_GCLOUD_ERR}"; then
      echo "WARNING: Could not update HTTP referrers on '${MANAGED_MAPS_KEY_NAME}' (403 PERMISSION_DENIED — active account lacks roles/serviceusage.apiKeysAdmin; existing API target restriction remains active)." >&2
    else
      cat "${TMP_GCLOUD_ERR}" >&2 || true
      echo "ERROR: Failed to lock HTTP referrers on '${MANAGED_MAPS_KEY_NAME}'." >&2
      exit 1
    fi
  fi
  : > "${TMP_GCLOUD_ERR}"
fi

echo "==> Deployed successfully (min-instances=0, ${AUTH_FLAG}): ${SERVICE_URL}"
