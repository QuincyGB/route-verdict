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

## Staging and production releases

Azure triggers on `dawn/task-1-staging` only. Render watches the same branch
with Auto-Deploy Off. A green Azure run calls the deploy hook, and Render
builds its own image from the Git branch. Compare the live Render commit
with the Azure run's source SHA before verifying behavior.

Release to Railway by deliberately merging into its configured production
branch after verification. Confirm the branch in Railway's service source
settings before merging.

## Configuration and secrets

The app reads its configuration from process environment variables only
(see `.env.example` for the full list of names: the X402 payment settings,
the CDP API key pair, `PORT`, `ROUTE_VERDICT_DB`, and
`ROUTE_VERDICT_FETCH_TIMEOUT_S`). Values are never committed to the repo.
They are set in the pipeline settings for CI and in the hosting
dashboard (Render for staging; Railway for the current hand-run service).
The Render deploy hook URL is also a secret: it lives only in the pipeline
settings as the secret variable `RENDER_DEPLOY_HOOK_URL`, never in the repo.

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

- **Deploy hook fails** — check the Azure step's error and Render Events
  before retrying. Verify the secret variable is configured in Azure.
  If the hook step passed but the deployment failed, inspect the Render
  build or startup log and confirm the health check is `/health`.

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

- **Render staging:** open the service's Events list. Locate the previous
  successful deployment by commit and timestamp and select **Rollback**,
  then **Rollback to this deploy**. Confirm the target SHA is Live and
  re-run `GET /health` against staging.
- **Pipeline:** a bad commit is reverted with `git revert` and pushed to
  `dawn/task-1-staging`; the pipeline rebuilds and the green build
  redeploys staging. Never edit a deployed image by hand.
- Confirm the `storage` section of `/health` after rollback. A code
  rollback does not restore SQLite contents. On persistent storage, check
  a known record and its schema separately. Ephemeral staging storage
  does not provide evidence that records survive a redeploy.
- A later green push can deploy again, including a runbook-only commit.

## Recorded verification

- Azure run [20261206.1](https://dev.azure.com/quincyGB/RouteVerdict/_build/results?buildId=1)
  passed in 1m 32s and automatically deployed `a02f7a1`.
- The comment-only change passed 179 local tests. Azure run
  [20261206.2](https://dev.azure.com/quincyGB/RouteVerdict/_build/results?buildId=2)
  passed in 1m 37s and automatically deployed `ed06ccf`.
- The Railway baseline and Render staging each returned 200, 200, 200,
  and 402 for the four verification requests. The JSON comparison found
  stable differences in storage mode and path, payment recipients
  (`payTo`), and service URLs. Exact field-for-field parity was not
  established. No payment was sent.
- Render rolled back from `ed06ccf` to `a02f7a1`. The live staging health
  endpoint returned HTTP 200 and reported ephemeral storage. This
  verified code recovery and service health, with persistent record
  survival unverified.

## Live retake verification

- Azure job 20261207.1 passed in 1m 31s. Render deployed commit
  4173022 from the green run. The YAML edit clarified staging scope.
- Azure job 20261207.2 passed in 1m 31s. Render deployed commit
  69d0e48 from the green run. The Dockerfile change clarified the
  port fallback comment. Both local pytest runs passed 179 tests.
- Bruno returned 200, 200, 200, and 402 in both environments.
  The JSON comparison found differences in storage mode and path,
  payment recipients, service URLs, and the challenge fleet-pass
  extension. Exact field parity remains unverified.
- Render Events restored 4173022 from 69d0e48. Bruno Health returned
  200 after the rollback and reported ephemeral SQLite storage.
  Persistent record survival remains unverified.

## Latest recorded staging drill

- Azure run [20261207.6](https://dev.azure.com/quincyGB/RouteVerdict/_build/results?buildId=9) passed in 1m 30s. Its deploy hook made commit 4eb8439 Live on Render staging.
- Azure run [20261207.7](https://dev.azure.com/quincyGB/RouteVerdict/_build/results?buildId=10) passed in 1m 42s. Render automatically deployed commit 60be279. Both edits were comments, and the local test suite passed 179 tests before and after the edits.
- Bruno recorded 200 for Health, Quote, and x402 discovery and 402 for the unpaid check. A recursive JSON comparison found stable differences in SQLite storage, payment recipients, environment URLs, and the fleet-pass challenge extension. Treat these as documented environment differences and investigate any further changes. No payment was sent.
- In Render Events, rollback restored commit 4eb8439 from 60be279. The rollback deploy showed Live, and Bruno Health returned 200 with ephemeral SQLite storage. A health check verifies service recovery. Persistent record survival requires separate verification on persistent storage.

## Full recorded staging drill

- Azure run 20261207.10 passed in 1m 23s. Render Events shows that the green job deployed commit 8679c43 through the staging hook.
- Azure run 20261207.11 passed in 1m 25s and automatically deployed commit ce516ff. Both changes were comment-only, and both local test passes reported 179 tests passing.
- Saved production and staging Bruno responses returned 200 for Health, Quote, and x402 discovery and 402 for the unpaid check. Compare the saved responses side by side. The JSON differences were the SQLite storage mode and path, payment recipients, service URLs, and the challenge fleet-pass extension. These results establish status parity and identify the fields that differ by environment.
- In Render Events, rollback restored 8679c43 from ce516ff. The rollback deployment reached Live. Bruno Health returned 200 and reported ephemeral SQLite storage. Persistent record survival was not verified.

### Staging delivery drill — 2026-12-07

- Baseline / rerun: 179 passed in 3.34s / 179 passed in 4.31s. Each run reported one warning.
- Pipeline comment: `97307d5`. Azure run `20261207.20` passed in 1m 10s. Render recorded a deploy-hook event and showed the matching commit Live at 3:46 p.m. PT.
- Dockerfile comment: `90f221d`. Azure run `20261207.21` passed in 1m 33s. Render recorded a deploy-hook event and showed the matching commit Live at 3:51 p.m. PT.
- Production vs staging (Health / Quote / Discovery / unpaid check): `200 / 200 / 200 / 402` in both. Both quotes were $0.03 USDC on Base. Production reported persistent storage and staging reported ephemeral storage. The response bodies had different storage paths, payment destinations and environment URLs. The production unpaid challenge advertised `fleet-pass`. The staging challenge omitted it.
- Rollback: Render restored `97307d5` at 3:57 p.m. PT. Browser Health returned `ok: true` and Bruno Health returned `200`. Both reported ephemeral storage.
- Scope: staging delivery and rollback verification with comment-only pipeline and Dockerfile changes. Persistent record survival remains unverified.

### Staging delivery drill — 2026-12-08

- The local baseline passed 179 tests in 3.29s. The Dockerfile rerun passed the same 179 tests
  in 3.95s. Each run reported one warning.
- `72a955f` — Clarify the syntax check step in the staging pipeline. Azure run `20261208.3`
  succeeded in 1m 17s. Render reported a deploy-hook event and showed the matching build Live at
  10:57 a.m. PT.
- `404a225` — Clarify the source copy step. Azure run `20261208.4` succeeded in 1m 15s. Render
  reported a deploy-hook event and showed the matching build Live at 11:04 a.m. PT.
- Production and staging both returned `200 / 200 / 200 / 402` for Health, Price Quote, x402
  Discovery, and the unpaid Check. Both quotes were $0.03 USDC on Base. Production used
  persistent storage and staging used ephemeral storage. The responses differed in storage mode
  and path, payment destinations, environment-specific discovery details, and the Fleet Pass
  challenge extension. No payment was sent.
- Render rollback restored `72a955f` from `404a225` at 11:10 a.m. PT. Browser Health and Bruno
  staging Health both returned 200 with ephemeral storage.
- The two changes were comment-only. The drill verified staging delivery and rollback.
  Persistent record survival was outside the drill scope.

### Staging delivery drill — 2026-12-08 (final take)

- The local baseline passed 179 tests in 3.38s. The Dockerfile rerun passed the same 179 tests
  in 2.35s.
- `cbad4dd` — Clarify the syntax check step in the staging pipeline. Azure run `20261208.6`
  succeeded in 1m 18s. Render reported a deploy-hook event and showed the matching build Live at
  12:16 p.m. PT.
- `2015af3` — Clarify the source copy step. Azure run `20261208.7` succeeded in 1m 12s. Render
  reported a deploy-hook event and showed the matching build Live at 12:23 p.m. PT.
- Production and staging both returned `200 / 200 / 200 / 402` for Health, Price Quote, x402
  Discovery, and the unpaid Check. Both quotes were $0.03 USDC on Base. Production used
  persistent storage and staging used ephemeral storage. The responses differed in storage mode
  and path, payment destinations, environment-specific discovery details, and the Fleet Pass
  challenge extension. No payment was sent.
- Render rollback restored `cbad4dd` from `2015af3` at 12:31 p.m. PT. Browser Health and Bruno
  staging Health both returned 200 with ephemeral storage.
- The two changes were comment-only. The drill verified staging delivery and rollback.
  Persistent record survival was outside the drill scope.

### Staging delivery drill - 2026-12-09 (next demo)

- Local tests: 179 passed in 3.52s. Rerun: 179 passed in 3.74s.
- `e30501f` - Clarify the syntax check step in the staging pipeline. Azure `20261209.5`
  succeeded in 1m 18s. Render deploy hook: Live at 12:51 p.m. local time.
- `757f1ba` - Clarify the source copy step. Azure `20261209.6` succeeded in 1m 28s. Render
  deploy hook: Live at 12:58 p.m. local time.
- Health / Quote / Discovery / unpaid Check: 200 / 200 / 200 / 402 in both environments. Both
  quoted $0.03 USDC on Base. Production was persistent and staging was ephemeral. Other
  observed differences: payment destinations, environment-specific discovery details, the
  Fleet Pass challenge extension.
- Rollback: Render restored `e30501f` at 1:05 p.m. local time. Safari and Bruno both returned
  200. Verification of persistent record survival requires a separate test.

### Staging delivery drill - 2026-12-09

- Pipeline stages. Install dependencies, check syntax, run tests, build Docker, then deploy to staging on success.
- Bruno comparison. Health, Quote, Discovery, and unpaid Check returned 200/200/200/402 in both environments. Staging storage was ephemeral.
- Rollback. In Render Events, choose the first live deploy, confirm Rollback, wait for Live, then recheck Health. Safari and Bruno both returned 200.
- Data check. After rollback, the staging history lookup for example.com returned HTTP 200 and zero records. Persistence was unverified.

## Staging delivery drill - 2026-12-10

- Stages: install, syntax check, tests, Docker build, deploy on green only. Local tests passed 179 in 5.89s and 179 in 3.30s. Azure 20261211.1 and 20261211.2 succeeded. Render staging went Live and Health returned 200.
- Bruno: both returned 200, 200, 200, 402. Three cents USDC on Base matched. Storage and payment address differed by environment. Discovery and production-only Fleet Pass differed because staging is on an older branch.
- Rollback: in Render Events, select the first verified deploy 8781dc6, choose Rollback, confirm, and wait for Live. Safari and Bruno Health both returned 200.
- Data check: staging History returned 200 with zero records. The lookup worked. Persistence remains unverified on ephemeral storage.
