# Nova Core

Nova Core is a customer intelligence app. You create a workspace, fill it with a generated company or your own CSV exports, and eight agents work out each customer's features, segment, sentiment, 30-day churn risk, and next best action. The dashboard shows the results and the reasoning behind each one. It started as a capstone project.

[Live Application](https://nova-core-systems.vercel.app)

---

## What It Does

1. Create a workspace from a company scenario, a custom configuration, or your own CSV files.
2. For generated workspaces, synthetic customers, subscriptions, orders, product events, support tickets, and feedback are created with realistic correlations.
3. Eight agents run over the workspace database in order.
4. Review KPIs, segments, churn risk, recommendations, audit results, and answers to plain-language questions, and export the churn and recommendation tables as CSV.
5. Rotate workspace access tokens or delete workspaces you no longer need.

Generated data lets anyone try the whole pipeline without handing over customer data. For real customers, export CSVs from your own systems and import them (see [Importing Your Own Data](#importing-your-own-data)); the agents and dashboard work the same way on both. There are no live connections to a CRM or data warehouse.

---

## Key Capabilities

| Area | Capability |
| ---- | ---------- |
| Workspaces | Isolated per-workspace SQLite databases, metadata tracking, token-gated access, regeneration, deletion |
| Data | Generated companies with correlated records, or validated CSV imports |
| Intelligence pipeline | Behavior features, segmentation, sentiment scoring, churn prediction, recommendations, narrative summaries, audit checks, query indexing |
| Dashboard | Executive overview, Customer 360, segments, churn and retention, sentiment and support, recommendations, audit, Ask Anything |
| Explainability | Per-customer churn factors, a model card with out-of-fold ROC-AUC, segmentation reasons, audit checks, run history, the query template behind each answer |
| Security | Owner access for workspace management, per-workspace access tokens for dashboard data, explicit CORS, hardened headers, safe query templates |
| Operations | Workspace quota, single-generation concurrency guard, startup reconciliation for interrupted runs, structured production logging |

---

## Architecture

```
React / TypeScript / Vite
        |
        | /api requests with owner or workspace headers
        v
FastAPI / SQLAlchemy / Pydantic
        |
        | metadata routing
        v
data/workspaces.db
        |
        | per-workspace isolation
        v
data/workspaces/{workspace_id}.db
```

The backend stores workspace metadata in `data/workspaces.db`. Each workspace gets its own SQLite database under `data/workspaces/`, which keeps generated datasets and computed pipeline outputs isolated from every other workspace.

Dashboard routes require:

- `X-Workspace-ID`
- `X-Workspace-Token`

Owner workspace management routes require:

- `X-Admin-Token`

The frontend sends these headers through the shared native-fetch client. Workspace tokens are returned once on create or rotation and then stored client-side for the active workspace.

Owner access lets one trusted person create, delete, regenerate, and manage every workspace. If no deployment token is configured, the app asks the first owner to create an owner passcode in the Workspaces screen, together with a one-time setup code the backend prints to its log at startup. Reaching a fresh deployment first is therefore not enough to claim it. The app stores a protected hash of the passcode in `data/workspaces.db`; it does not store the plaintext passcode.

Advanced deployments can set `ADMIN_API_TOKEN` instead. In that mode, the owner passcode setup screen is disabled and workspace-management requests must send the configured value in the `X-Admin-Token` header.

See [ARCHITECTURE.md](ARCHITECTURE.md) for the detailed topology, data model, pipeline order, and deployment notes.

---

## Tech Stack

| Layer | Technology |
| ----- | ---------- |
| Frontend | React 19, TypeScript 5.9, Vite 8, Tailwind CSS 4 |
| State | TanStack Query 5, React Router 7 |
| Backend | FastAPI, Uvicorn, Python 3.11 |
| ORM / Validation | SQLAlchemy 2, Pydantic 2 |
| Database | SQLite, file-per-workspace storage |
| Modeling | scikit-learn, SHAP, pandas, NumPy |
| UI | Recharts, Lucide React, local Geist font assets |
| Logging | structlog with JSON output in production |

---

## Local Development

### Prerequisites

- Python 3.11+
- Node.js 20.19+ or 22.12+ (required by Vite 8)
- npm

### Backend

```bash
cd backend
python3.11 -m venv .venv
source .venv/bin/activate
pip install --require-hashes -r requirements-dev.lock
pip install --no-deps -e .
uvicorn app.main:app --reload --port 8000
```

`requirements.lock` (runtime, used by the Docker image) and `requirements-dev.lock` (runtime plus test tools, used by CI) pin every package with hashes. After changing dependencies in `pyproject.toml`, regenerate both with [uv](https://docs.astral.sh/uv/):

```bash
uv pip compile pyproject.toml --universal --python-version 3.11 --generate-hashes -o requirements.lock
uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 --generate-hashes -o requirements-dev.lock
```

### Frontend

```bash
cd frontend
npm install
npm run dev
```

Open [http://localhost:5173](http://localhost:5173), create a workspace, generate data, and enter the dashboard.

Use **Start Demo Workspace** if you only want to explore. Use **Owner Mode** if you want to create, delete, regenerate, or manage all workspaces.

### Owner Access Setup

No configuration is required for the default owner flow, only access to the backend log.

1. Open the app.
2. Choose **Start Demo Workspace** to explore without owner access.
3. Choose **Owner Mode** when you need full workspace management.
4. If owner access has not been created yet, find the `owner_setup_code` line in the backend log (the Railway deploy logs, or the terminal running `uvicorn`) and enter that code. Then choose a passcode. It can be any exact phrase at least 8 characters long. Longer is safer, for example `correct horse battery staple`.
5. Save the passcode somewhere private. Future owner access uses the same passcode.

Demo workspaces stay separate from Owner Mode. The first owner login starts with a clean workspace list, and workspaces created from Owner Mode are saved for future owner sessions.

Public demos use a separate pool capped by `MAX_DEMO_WORKSPACES` (default `25`). When it fills, starting a new demo reclaims failed demos first, then the oldest completed demo, including its database files. Demos younger than `DEMO_MIN_AGE_MINUTES` (default `120`) are never reclaimed, so a burst of new requests cannot evict a visitor who is still exploring. Owner and legacy workspaces do not consume demo slots and are never removed by this quota cleanup. Workspaces still being generated are protected; if capacity is busy, try again after generation finishes. At most `MAX_DEMO_STARTS_PER_HOUR` (default `20`) demos start per hour across all visitors.

Wrong owner passcodes are throttled: after `OWNER_AUTH_MAX_GUESSES` (default `10`) distinct wrong passcodes within `OWNER_AUTH_WINDOW_SECONDS` (default `900`), new guesses are refused until the window frees up. Repeating the same wrong passcode does not count again, and a browser that already signed in with the correct passcode keeps access. Setup codes are throttled the same way. These limits are global, not per visitor: behind the Vercel and Railway proxies the backend cannot reliably tell visitors apart.

Use **Log out** to clear the saved owner passcode and active workspace from the current browser. Logging out does not delete workspaces; enter the owner passcode again to return to Owner Mode later.

### Importing Your Own Data

Owner Mode can build a workspace from CSV files instead of generated data: choose **Import Your Data** when creating a workspace. Upload one file per table. Only `customers.csv` is required; `subscriptions.csv`, `orders.csv`, `behavior_events.csv`, `support_tickets.csv`, and `feedback.csv` each add signals the agents use, and the import says what is missing when one is skipped. The form lists every column, and `GET /api/workspaces/import/spec` returns the same list.

- `customers.csv` needs `customer_id`, `name`, `signup_date`, and `is_churned`, plus `churned_date` for churned customers. The churn model needs at least two churned and two active customers.
- Dates can be in any common format; they are stored as ISO dates and timestamps. Other tables link to customers through `customer_id`.
- Every file is checked before anything is saved, and all problems are reported at once with their CSV line numbers.
- Imports are limited to 10,000 customers and `MAX_IMPORT_MEGABYTES` (default `50`) across all files.
- Features are measured as of the day after the latest date in the upload, not the synthetic window's end.
- Regenerating an imported workspace reruns the agents on the same data. Storage pruning never deletes imported data, because there is no seed to rebuild it from.

Imported data is stored unencrypted in the workspace's SQLite file on the server volume. The owner and anyone holding the workspace's access token can read it. If an LLM provider key is configured, Ask Anything questions the keyword matcher cannot place are sent to that provider; the question text is sent, not the data.

For advanced private deployments, a site owner can preconfigure owner access instead:

1. Generate a strong random value:

   ```bash
   openssl rand -hex 32
   ```

2. Set that value as `ADMIN_API_TOKEN` on the backend service.
3. Enter that value as the owner passcode in the Workspaces screen. It is kept only in that browser; the frontend build never contains it. Public users can still start demo workspaces when `PUBLIC_SYNTHETIC_ACCESS=true`.

---

## Environment Variables

| Variable | Service | Required | Description |
| -------- | ------- | -------- | ----------- |
| `ADMIN_API_TOKEN` | Backend | Advanced owner setup | Optional deployment-level owner secret compared against the `X-Admin-Token` header |
| `CORS_ORIGINS` | Backend | Production | Comma-separated allowed frontend origins |
| `APP_ENV` | Backend | No | Set to `production` for JSON logs and production behavior |
| `LOG_LEVEL` | Backend | No | Logging threshold, default `INFO` |
| `MAX_WORKSPACES` | Backend | No | Owner workspace quota, default `25` |
| `MAX_DEMO_WORKSPACES` | Backend | No | Retained public demo quota with automatic reclamation, default `25` |
| `MAX_CONCURRENT_GENERATIONS` | Backend | No | Generation concurrency limit, default `1` |
| `PUBLIC_SYNTHETIC_ACCESS` | Backend | No | Enables the bounded public demo workspace starter, default `true` |
| `MAX_DEMO_STARTS_PER_HOUR` | Backend | No | Public demo starts allowed per hour across all visitors, default `20`; `0` disables the cap |
| `DEMO_MIN_AGE_MINUTES` | Backend | No | Minimum age before a demo can be reclaimed for a new one, default `120` |
| `OWNER_AUTH_MAX_GUESSES` | Backend | No | Distinct wrong owner passcodes (or setup codes) allowed per window, default `10` |
| `OWNER_AUTH_WINDOW_SECONDS` | Backend | No | Window for the wrong-guess limit, default `900` |
| `MAX_IMPORT_MEGABYTES` | Backend | No | Largest CSV import accepted, all files together, default `50` |
| `ANTHROPIC_API_KEY` | Backend | No | Optional provider key for query routing |
| `OPENAI_API_KEY` | Backend | No | Optional provider key for query routing |

No external provider key is required for local operation. Narrative summaries use computed data and templates; optional providers assist query routing.

`ADMIN_TOKEN` is accepted as a compatibility alias for `ADMIN_API_TOKEN`. If no deployment owner secret is configured, the Workspaces screen lets the first owner create an owner passcode, using the setup code from the backend log, and then stores entered passcodes in that browser under `novacore_admin_token`.

---

## Verification

```bash
cd backend
.venv/bin/python -m pytest
```

```bash
cd frontend
npm run lint
npm test
npm run build
npm audit --json
```

GitHub Actions (`.github/workflows/ci.yml`) runs the backend tests on the locked dependencies, the frontend lint, build, and tests, and a Docker build on every push to `main` and every pull request.

---

## Deployment

The current deployment uses:

| Service | Platform | Role |
| ------- | -------- | ---- |
| Backend | Railway | FastAPI container with persistent volume at `/app/data`, running as an unprivileged user |
| Frontend | Vercel | Static React build with `/api/*` rewrites |

Production checklist:

- Decide whether owner access should use first-run setup (with the setup code from the deploy log) or a preconfigured `ADMIN_API_TOKEN`.
- Set `PUBLIC_SYNTHETIC_ACCESS=false` when public visitors should not be able to start demo workspaces.
- Set `CORS_ORIGINS` to the exact frontend origin.
- Keep the Railway data volume mounted and backed up. The container starts as root only long enough to give the volume to its `app` user, then runs the API as that user.
- Size the volume for the workspaces you keep. A generated workspace takes about 40 KB per customer once set up and up to 80 KB while it is being set up, so a 10,000-customer workspace needs about 800 MB free to start and about 400 MB after. A setup that would not fit is refused with the space it needs, before anything is written.
- `MIN_DATA_VOLUME_FREE_BYTES` defaults to `67108864` (64 MiB). When free space falls below it, at startup or before a setup, the oldest generated workspace databases are deleted until it is restored, and those workspaces say their data was cleared. Set it to `0` to disable this.
- Keep Vercel security headers in `frontend/vercel.json` aligned with backend API origin.
- Rotate workspace tokens when access should be revoked.

---

## Repository Structure

```
backend/
  app/
    agents/          Pipeline stages and shared BaseAgent
    db/              Database connections and workspace routing
    models/          SQLAlchemy models
    routes/          FastAPI route modules
    schemas/         Pydantic schemas
    security/        Token helpers
    services/        Workspace lifecycle, generation, feature services
    utils/           Error handling, privacy, logging
  tests/             pytest suite

frontend/
  public/fonts/      Local font assets
  src/
    api/             Fetch client and TanStack Query hooks
    components/      Layout and reusable UI
    contexts/        Workspace state
    pages/           Dashboard and workspace views
    types/           TypeScript interfaces
    utils/           Formatting and color utilities

scripts/             Data generation, validation, and pipeline utilities
data/                Runtime SQLite databases, gitignored
```

---

## License

See [LICENSE](LICENSE).
