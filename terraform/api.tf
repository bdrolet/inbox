# ---------------------------------------------------------------------------
# Artifact Registry — Docker repository for inbox container images
# ---------------------------------------------------------------------------
resource "google_artifact_registry_repository" "inbox" {
  repository_id = "inbox"
  format        = "DOCKER"
  location      = var.region

  # Cleanup policy — every Artifact Registry repo in the project carries one
  # (infra D4). Each deploy pushes a new image and retags :latest, leaving the
  # previous one untagged; without this the repo grows by an image per deploy.
  cleanup_policy_dry_run = false

  cleanup_policies {
    id     = "delete-untagged-after-7d"
    action = "DELETE"
    condition {
      tag_state  = "UNTAGGED"
      older_than = "604800s"
    }
  }

  cleanup_policies {
    id     = "keep-3-most-recent"
    action = "KEEP"
    most_recent_versions {
      keep_count = 3
    }
  }

  depends_on = [google_project_service.apis]
}

locals {
  api_image = "${var.region}-docker.pkg.dev/${var.project_id}/inbox/inbox-api:latest"
}

# ---------------------------------------------------------------------------
# inbox-api Cloud Run service — FastAPI search endpoint
# ---------------------------------------------------------------------------
resource "google_cloud_run_v2_service" "api" {
  name     = "inbox-api"
  location = var.region

  # Service-to-service callers mint ID tokens for the hostname they call.
  custom_audiences = ["https://inbox-api.drolet.cloud"]

  template {
    service_account = google_service_account.search_cf.email
    # A full live ingest batch (500 messages, each announced) needs headroom.
    timeout = "300s"

    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }

    containers {
      # Placeholder until the first real image is pushed via gcloud builds submit.
      # After initial apply, update with:
      #   gcloud builds submit --tag <api_image> --project <project_id>
      image = local.api_image

      resources {
        limits = {
          memory = "2Gi"
        }
      }

      env {
        name  = "GCP_PROJECT_ID"
        value = var.project_id
      }
      env {
        name  = "CLOUD_SQL_CONNECTION_NAME"
        value = data.google_sql_database_instance.inbox.connection_name
      }
      env {
        name  = "POSTGRES_USER"
        value = var.db_user
      }
      env {
        name  = "POSTGRES_DB"
        value = "app"
      }
      env {
        name  = "MSAL_SECRET_NAME"
        value = "msal-token-cache"
      }
      env {
        name  = "SHARED_MAILBOXES"
        value = var.shared_mailboxes
      }
      env {
        name  = "DEFAULT_FROM_ADDRESS"
        value = var.default_from_address
      }
      env {
        name  = "MESSAGES_READERS"
        value = join(",", concat(var.api_invoker_users, var.messages_readers))
      }
      env {
        name  = "MESSAGES_SENDERS"
        value = join(",", concat(var.api_invoker_users, var.messages_senders))
      }
      env {
        name  = "MESSAGES_AGENTS"
        value = google_service_account.inbox_agent.email
      }
      env {
        name = "GRAFANA_OTLP_ENDPOINT"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.shared["grafana-otlp-endpoint"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "GRAFANA_OTLP_TOKEN"
        value_source {
          secret_key_ref {
            secret  = data.google_secret_manager_secret.shared["grafana-otlp-token"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "POSTGRES_PASSWORD"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["inbox-db-password"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "CLIENT_ID"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["client-id"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "CLIENT_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["client-secret"].secret_id
            version = "latest"
          }
        }
      }
      env {
        name = "TENANT_ID"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.secrets["tenant-id"].secret_id
            version = "latest"
          }
        }
      }
    }
  }

  # Ignore image tag changes — updated outside Terraform via gcloud run deploy
  lifecycle {
    ignore_changes = [template[0].containers[0].image]
  }

  depends_on = [
    google_project_service.apis,
    data.google_sql_database_instance.inbox,
    google_artifact_registry_repository.inbox,
    # The revision reads the Grafana secrets and publishes to both topics;
    # Cloud Run checks secret access when it creates the revision.
    google_secret_manager_secret_iam_member.search_cf_grafana,
    google_pubsub_topic_iam_member.search_cf_message_events_publisher,
    google_pubsub_topic_iam_member.search_cf_inbox_messages_publisher,
  ]
}

# Callers of inbox-api. Cloud Run IAM is the only authentication: there is no
# app-level token. tasks' events and webhook CFs search and read mail for
# triage (tasks/clients/inbox_api.py); their SAs live in tasks' terraform, so
# they are resolved by account id.
data "google_service_account" "tasks_cfs" {
  for_each   = toset(["tasks-events-cf", "tasks-webhook-cf"])
  account_id = each.key
  project    = var.project_id
}

resource "google_cloud_run_v2_service_iam_member" "api_invoker_users" {
  for_each = toset(var.api_invoker_users)
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "user:${each.value}"
}

# pipelines-api (~/src/pipelines) calls this service with a Google identity token.
data "google_service_account" "pipelines_api" {
  account_id = "pipelines-api"
}

resource "google_cloud_run_v2_service_iam_member" "api_invoker_pipelines" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${data.google_service_account.pipelines_api.email}"
}

resource "google_cloud_run_v2_service_iam_member" "api_invoker_tasks" {
  for_each = data.google_service_account.tasks_cfs
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "serviceAccount:${each.value.email}"
}

# Allow the service account to pull images from Artifact Registry
resource "google_artifact_registry_repository_iam_member" "search_cf_ar_reader" {
  repository = google_artifact_registry_repository.inbox.name
  location   = var.region
  role       = "roles/artifactregistry.reader"
  member     = "serviceAccount:${google_service_account.search_cf.email}"
}

# Allow the GitHub Actions deployer SA to push images and redeploy the Cloud Run service
resource "google_artifact_registry_repository_iam_member" "deployer_ar_writer" {
  repository = google_artifact_registry_repository.inbox.name
  location   = var.region
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${var.deployer_sa}"
}

resource "google_cloud_run_v2_service_iam_member" "deployer_run_developer" {
  project  = var.project_id
  location = var.region
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.developer"
  member   = "serviceAccount:${var.deployer_sa}"
}

output "search_url" {
  description = "inbox-api Cloud Run service URL"
  value       = google_cloud_run_v2_service.api.uri
}
