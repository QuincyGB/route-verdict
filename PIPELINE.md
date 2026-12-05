# PIPELINE.md — RouteVerdict runbook

How the delivery pipeline works, how to read a failed run, and how to roll
back. The service itself is a FastAPI app (`app/main.py`) with a pytest
suite in `tests/`, packaged by the `Dockerfile` at the repo root.

## What the pipeline does

On every push to the `dawn/task-1-staging` branch, the Azure Pipelines
run (`azure-pipelines.yml`):

1. Sets up Python 3.12 (the same version as the Docker base image,
   `python:3.12-slim`).
2. Installs dependencies from `requirements.txt`.
3. Byte-compiles the `app` package as a fast syntax check.
4. Runs the full test suite: `python -m pytest -q`.
5. Builds the Docker image from the repo `Dockerfile`.
6. Deploys to the Render staging service by calling its deploy hook.
   This step runs only when every earlier step is green — a failed run
   deploys nothing.

The whole run is expected to finish in under ten minutes.

## Why a staging branch, not main

`main` is watched by Railway and deploys the production service, with no
checks in between. Pushing demo or unverified work to `main` would ship it
live. This pipeline therefore triggers on `dawn/task-1-staging` only:
pushes there run the full checks and deploy only to Render staging.
Merging the verified branch into `main` afterwards is the deliberate
production release step, done by hand, outside this pipeline. The Render
staging service has its own auto-deploy turned OFF, so a push alone never
deploys it — only the pipeline's deploy step, after a green run, does.

## Configuration and secrets

The app reads its configuration from process environment variables only
(see `.env.example` for the full list of names: the X402 payment settings,
the CDP API key pair, `PORT`, `ROUTE_VERDICT_DB`, and
`ROUTE_VERDICT_FETCH_TIMEOUT_S`). Values are never committed to the repo.
They are set in the pipeline variable group for CI and in the hosting
dashboard (Render for staging; Railway for the current hand-run service).
The Render deploy hook URL is also a secret: it lives only in the pipeline
variable group (`RENDER_DEPLOY_HOOK_URL`), never in the repo.

## Reading a failed run

- **Install step fails** — a dependency in `requirements.txt` could not be
  resolved or built in a clean environment. Reproduce locally in a fresh
  virtual environment: `pip install -r requirements.txt`.
- **Syntax check fails** — the failing file and line are in the step log;
  the same error appears with `python -m compileall app` locally.
- **Tests fail** — the log names the failing test file and test. Run just
  that file locally (`python -m pytest tests/<file> -q`) and debug there
  before changing anything in the pipeline.
- **Docker build fails** — the step log shows which `Dockerfile` instruction
  failed. Reproduce with `docker build .` locally; a build that only works
  on one machine is exactly what this pipeline exists to catch.

## Verifying a deployment

After a deploy, run the Bruno collection in `route-verdict-verification`
against the staging base URL and compare with the pre-change baseline:

- `GET /health` returns 200 (this is also the platform healthcheck path).
- `GET /quote` returns the current price quote.
- `GET /.well-known/x402` returns the payment discovery document.
- `POST /v1/check` without payment returns the 402 payment challenge.

Status codes and JSON fields must match the baseline. Volatile fields
(timestamps, request IDs, generated IDs) are ignored; field order in JSON
objects is ignored, array order is not.

## Rolling back

Every deployment must be reversible.

- **Render staging:** in the Render dashboard, open the service's Events
  list and redeploy the previous successful deploy, then re-run the Bruno
  checks above.
- **Pipeline:** a bad commit is reverted with `git revert` and pushed to
  `dawn/task-1-staging`; the pipeline rebuilds and the green build
  redeploys staging. Never edit a deployed image by hand.
- A rollback restores code only. The SQLite database file (the path in
  `ROUTE_VERDICT_DB`) keeps whatever data and schema the newer deploy left
  behind, so check the data after rolling back.
