import logging

from fastapi import FastAPI

import clients.otel as otel
from api import caller
from api.routers import agent, conversations, emails, handles, messages, search, senders

# force=True installs a fresh stderr handler even though the Cloud Run/uvicorn
# runtime configures the root logger first (otherwise basicConfig no-ops and the
# app's own logger.* output never reaches Cloud Logging — only uvicorn's own logs
# do). uvicorn's log config (disable_existing_loggers=False) leaves this handler in
# place, so app-code logs propagate to root -> stderr. See
# docs/otel-metrics-in-cloud-functions.md.
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s", force=True)

otel.setup_telemetry("inbox-api")

app = FastAPI(title="inbox-api")
caller.install(app)
app.include_router(search.router)
app.include_router(emails.router)
app.include_router(agent.router)
app.include_router(messages.router)
app.include_router(conversations.router)
app.include_router(handles.router)
app.include_router(senders.router)
