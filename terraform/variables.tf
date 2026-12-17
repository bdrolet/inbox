variable "project_id" {
  description = "GCP project ID"
  type        = string
}

variable "region" {
  description = "GCP region for all resources"
  type        = string
  default     = "us-central1"
}

variable "client_id" {
  description = "Azure app registration CLIENT_ID"
  type        = string
  sensitive   = true
}

variable "client_secret" {
  description = "Azure app registration CLIENT_SECRET"
  type        = string
  sensitive   = true
}

variable "tenant_id" {
  description = "Azure TENANT_ID"
  type        = string
  sensitive   = true
}

variable "anthropic_api_key" {
  description = "Anthropic API key (used by inbox-process Cloud Function)"
  type        = string
  sensitive   = true
}

variable "msal_token_cache" {
  description = "Serialized MSAL token cache JSON (from seed_token_cache.py)"
  type        = string
  sensitive   = true
}

variable "graph_subscription_id" {
  description = "Graph change-notification subscription ID (set after running clients/graph_subscriptions.py register)"
  type        = string
  default     = ""
}

variable "db_user" {
  description = "Cloud SQL database username"
  type        = string
  default     = "inbox"
}

variable "db_password" {
  description = "Cloud SQL database password"
  type        = string
  sensitive   = true
}

variable "ntfy_domain" {
  description = "Domain for the self-hosted ntfy server (e.g. ntfy.drolet.ai)"
  type        = string
  default     = "ntfy.drolet.ai"
}

variable "ntfy_topic" {
  description = "ntfy topic name — treat like a password. Empty string disables notifications."
  type        = string
  default     = ""
}

variable "hf_token" {
  description = "HuggingFace API token (read scope) — prevents rate limiting on BGE model download during cold starts"
  type        = string
  sensitive   = true
  default     = ""
}

variable "asana_project_id" {
  description = "Asana project GID — kept as the documented reference value for the tasks repo (github.com/bdrolet/tasks); inbox no longer creates tasks"
  type        = string
  default     = ""
}

variable "graph_sent_subscription_id" {
  description = "Seed for the Sent Items Graph subscription id secret; the renew CF owns the live value (self-heal). Empty seed = renew CF registers on first run."
  type        = string
  default     = ""
}

variable "people_api_url" {
  description = "people-api Cloud Run URL — gcloud run services describe people-api --region us-central1 --format='value(status.url)'"
  type        = string
  default     = ""
}

variable "shared_mailboxes" {
  description = "Comma-separated shared mailbox email addresses the search CF searches by default (e.g. 'inbox@co.com,support@co.com')"
  type        = string
  default     = ""
}

variable "default_from_address" {
  description = "Address inbox-api sends from when a request omits `from` — stamped as an alias on the primary mailbox. Empty: the mailbox's primary SMTP address."
  type        = string
  default     = ""
}

variable "deployer_sa" {
  description = "Service account email used by GitHub Actions to deploy (GCP_DEPLOYER_SA secret). Granted AR writer + Cloud Run developer on inbox-api."
  type        = string
}

variable "api_invoker_users" {
  description = "Google accounts granted roles/run.invoker on inbox-api (laptop skills, scripts)"
  type        = list(string)
  default     = ["ben@drolet.cloud"]
}

variable "messages_readers" {
  description = "Identities beyond `api_invoker_users` that may read messages through inbox-api"
  type        = list(string)
  default     = []
}

variable "messages_senders" {
  description = "Identities beyond `api_invoker_users` that may send messages through inbox-api"
  type        = list(string)
  default     = []
}
