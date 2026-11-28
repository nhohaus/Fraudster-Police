#!/usr/bin/env bash
# Build from source with Cloud Build and deploy to Cloud Run.
# Usage: GCP_PROJECT=my-project [GCP_REGION=europe-west4] [DATASET=practice] [UNIT_BUDGET_FINAL=1000]
#        [FINAL_FREEZE_AT=13:00] mise run deploy
# NOTE: --set-env-vars REPLACES all variables, so every setting the app needs is passed here.
# A deploy restarts the server and interrupts a running investigation: deploy before starting one.
set -euo pipefail
: "${GCP_PROJECT:?set GCP_PROJECT}"
REGION="${GCP_REGION:-europe-west4}"
DATASET="${DATASET:-practice}"
UNIT_BUDGET_FINAL="${UNIT_BUDGET_FINAL:-1000}"
UNIT_BUDGET_PRACTICE="${UNIT_BUDGET_PRACTICE:-2000}"
FINAL_FREEZE_AT="${FINAL_FREEZE_AT:-}"
# Hackathon accounts cannot edit project IAM, so we run as the default Compute SA (has Editor,
# which covers Vertex AI) and grant it access to our secrets only.
PROJECT_NUMBER="$(gcloud projects describe "$GCP_PROJECT" --format='value(projectNumber)')"
SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"

secrets="AUDIT_CLUE_TOKEN=fraudster-audit-token:latest,CLICKHOUSE_URL=fraudster-clickhouse-url:latest,CLICKHOUSE_PASSWORD=fraudster-clickhouse-password:latest,APP_PASSWORD=fraudster-app-password:latest"
for opt in "GEMINI_API_KEY=fraudster-gemini-key" "GRADIUM_API_KEY=fraudster-gradium-key"; do
  gcloud secrets describe "${opt##*=}" --project "$GCP_PROJECT" >/dev/null 2>&1 && secrets+=",${opt}:latest"
done

gcloud run deploy fraudster-police \
  --project "$GCP_PROJECT" --region "$REGION" --source . \
  --service-account "$SA" \
  --set-secrets "$secrets" \
  --set-env-vars "DATASET=${DATASET},DATA_DIR_OVERRIDE=/tmp/data,CACHE_DIR_OVERRIDE=/tmp/cache,PBC_CACHE_CLICKHOUSE=true,GOOGLE_CLOUD_PROJECT=${GCP_PROJECT},GCP_PROJECT=${GCP_PROJECT},COMMIT_SHA=$(git rev-parse --short=12 HEAD),UNIT_BUDGET_FINAL=${UNIT_BUDGET_FINAL},UNIT_BUDGET_PRACTICE=${UNIT_BUDGET_PRACTICE}${FINAL_FREEZE_AT:+,FINAL_FREEZE_AT=${FINAL_FREEZE_AT}}" \
  --allow-unauthenticated \
  --min-instances 1 --max-instances 2 --cpu 2 --memory 2Gi --timeout 900 --no-cpu-throttling

gcloud run services describe fraudster-police --project "$GCP_PROJECT" --region "$REGION" --format 'value(status.url)'
