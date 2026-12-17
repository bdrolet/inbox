# ---------------------------------------------------------------------------
# Inbox Mac agent — reads and sends messages on the owner's Mac and talks to
# inbox-api. The key file is created by hand (see the runbook), never here.
# ---------------------------------------------------------------------------
resource "google_service_account" "inbox_agent" {
  account_id   = "inbox-agent"
  display_name = "Inbox Mac agent"
}

resource "google_cloud_run_v2_service_iam_member" "api_invoker_agent" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.inbox_agent.email}"
}
