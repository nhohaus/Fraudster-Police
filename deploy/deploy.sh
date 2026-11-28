#!/usr/bin/env bash
# Build from source with Cloud Build and deploy to Cloud Run.
# Usage: GCP_PROJECT=my-project [GCP_REGION=europe-west3] [DATASET=practice] mise run deploy
set -euo pipefail
: "${GCP_PROJECT:?set GCP_PROJECT}"
REGION="${GCP_REGION:-europe-west3}"
DATASET="${DATASET:-practice}"
SA="fraudster-run@${GCP_PROJECT}.iam.gserviceaccount.com"

secrets="AUDIT_CLUE_TOKEN=fraudster-audit-token:latest,CLICKHOUSE_URL=fraudster-clickhouse-url:latest,APP_PASSWORD=fraudster-app-password:latest"
for opt in "GEMINI_API_KEY=fraudster-gemini-key" "GRADIUM_API_KEY=fraudster-gradium-key"; do
  gcloud secrets describe "${opt##*=}" --project "$GCP_PROJECT" >/dev/null 2>&1 && secrets+=",${opt}:latest"
done

gcloud run deploy fraudster-police \
  --project "$GCP_PROJECT" --region "$REGION" --source . \
  --service-account "$SA" \
  --set-secrets "$secrets" \
  --set-env-vars "DATASET=${DATASET},DATA_DIR_OVERRIDE=/tmp/data,CACHE_DIR_OVERRIDE=/tmp/cache,PBC_CACHE_CLICKHOUSE=true,GOOGLE_CLOUD_PROJECT=${GCP_PROJECT},GCP_PROJECT=${GCP_PROJECT}" \
  --allow-unauthenticated \
  --min-instances 1 --max-instances 2 --cpu 1 --memory 1Gi --timeout 300

gcloud run services describe fraudster-police --project "$GCP_PROJECT" --region "$REGION" --format 'value(status.url)'
