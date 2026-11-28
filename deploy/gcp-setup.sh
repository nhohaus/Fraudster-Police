#!/usr/bin/env bash
# One-time Google Cloud setup for Fraudster Police on Cloud Run.
# Usage: GCP_PROJECT=my-project [GCP_REGION=europe-west3] mise run gcp:setup
# Reads secret values from .env (AUDIT_CLUE_TOKEN, CLICKHOUSE_URL, APP_PASSWORD, GRADIUM_API_KEY;
# GEMINI_API_KEY only if not using Vertex AI).
set -euo pipefail
: "${GCP_PROJECT:?set GCP_PROJECT}"
REGION="${GCP_REGION:-europe-west3}"
SA="fraudster-run@${GCP_PROJECT}.iam.gserviceaccount.com"

gcloud config set project "$GCP_PROJECT"
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com iamcredentials.googleapis.com aiplatform.googleapis.com

gcloud iam service-accounts describe "$SA" >/dev/null 2>&1 || \
  gcloud iam service-accounts create fraudster-run --display-name "Fraudster Police (Cloud Run)"

# Gemini via Vertex AI: let the Cloud Run service account call models in this project.
gcloud projects add-iam-policy-binding "$GCP_PROJECT" --member "serviceAccount:$SA" \
  --role roles/aiplatform.user --condition=None >/dev/null
echo "granted roles/aiplatform.user to $SA"

# Secrets from .env -> Secret Manager (new version on every run).
set -a; source .env; set +a
for pair in "fraudster-audit-token:AUDIT_CLUE_TOKEN" "fraudster-clickhouse-url:CLICKHOUSE_URL" \
            "fraudster-app-password:APP_PASSWORD" "fraudster-gemini-key:GEMINI_API_KEY" \
            "fraudster-gradium-key:GRADIUM_API_KEY"; do
  name="${pair%%:*}"; var="${pair##*:}"; val="${!var:-}"
  if [ -z "$val" ]; then echo "skip $name ($var empty)"; continue; fi
  if [[ "$var" == CLICKHOUSE_URL && "$val" == *localhost* ]]; then
    echo "!! CLICKHOUSE_URL points at localhost; Cloud Run needs ClickHouse Cloud. Skipping."; continue
  fi
  gcloud secrets describe "$name" >/dev/null 2>&1 || gcloud secrets create "$name" --replication-policy automatic
  printf '%s' "$val" | gcloud secrets versions add "$name" --data-file=- >/dev/null
  gcloud secrets add-iam-policy-binding "$name" --member "serviceAccount:$SA" \
    --role roles/secretmanager.secretAccessor >/dev/null
  echo "secret $name updated"
done
echo "Done. Next: GCP_PROJECT=$GCP_PROJECT mise run deploy"
