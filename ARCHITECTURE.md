# Architecture

Technical architecture documentation for Nova Core.

---

## System Overview

```
                    ┌──────────────────────────────────┐
                    │           User Browser            │
                    └──────────────┬───────────────────┘
                                   │
                    ┌──────────────▼───────────────────┐
                    │         Vercel (Frontend)         │
                    │                                   │
                    │  React 19 + Vite 8 + TypeScript   │
                    │  Tailwind CSS 4 + TanStack Query  │
                    │  Recharts + Lucide React          │
                    │                                   │
                    │  /api/* → rewrite to Railway      │
                    └──────────────┬───────────────────┘
                                   │ HTTPS
                    ┌──────────────▼───────────────────┐
                    │        Railway (Backend)          │
                    │                                   │
                    │  FastAPI + Uvicorn + Python 3.11  │
                    │  SQLAlchemy 2 + Pydantic 2        │
                    │  scikit-learn + SHAP              │
                    │                                   │
                    │  Docker container                 │
                    └──────────────┬───────────────────┘
                                   │
                    ┌──────────────▼───────────────────┐
                    │    Railway Persistent Volume      │
                    │                                   │
                    │  /app/data/workspaces.db          │
                    │  /app/data/workspaces/{id}.db     │
                    │                                   │
                    │  SQLite (file-per-workspace)      │
                    └──────────────────────────────────┘
```

Vercel serves the static React frontend and proxies all `/api/*` requests to the Railway backend via rewrites. The backend runs in a Docker container on Railway with a persistent volume mounted at `/app/data` for SQLite database storage.

---

## Request Lifecycle

Dashboard API requests send `X-Workspace-ID` plus either that workspace's `X-Workspace-Token` or the owner's `X-Admin-Token`; the owner can read every workspace, so opening one never rotates its token. Workspace management requests include `X-Admin-Token`, which can be either a deployment-level `ADMIN_API_TOKEN` or a first-run owner passcode stored as a protected hash in the metadata database. The public demo workspace starter uses a dedicated bounded route and can be disabled with `PUBLIC_SYNTHETIC_ACCESS=false`. The backend validates tokens before routing protected requests to the correct per-workspace SQLite database.

```
Frontend                        Backend                          Database
   │                               │                                │
   │  GET /api/overview            │                                │
   │  X-Workspace-ID: abc123def456 │                                │
   │  X-Workspace-Token: ...       │                                │
   │──────────────────────────────▶│                                │
   │                               │  get_db() dependency           │
   │                               │  ─ validates workspace token   │
   │                               │  ─ reads X-Workspace-ID        │
   │                               │  ─ resolves db path            │
   │                               │    data/workspaces/{id}.db     │
   │                               │  ─ checks file exists          │
   │                               │──────────────────────────────▶│
   │                               │                                │
   │                               │  SQLAlchemy ORM query          │
   │                               │◀──────────────────────────────│
   │                               │                                │
   │                               │  Pydantic schema validation    │
   │  JSON response                │                                │
   │◀──────────────────────────────│                                │
```

If the workspace record or database file does not exist, the backend returns a 404. The frontend API client clears the active workspace from `localStorage` and returns the user to `/workspaces`.

---

## Database Architecture

### Dual-Tier SQLite Design

Two independent database layers serve different purposes:

**1. Metadata Database** (`data/workspaces.db`)
- Stores workspace records: id, name, source, status, config, timestamps, error messages, workspace token hash
- Single table, managed by `WorkspaceBase` declarative base
- Shared across all workspaces
- Created on application startup via lifespan handler
- Owner Mode lists only records marked with the owner source. Public demo workspaces remain accessible by their one-time workspace token but do not appear in the owner workspace list.

**2. Per-Workspace Databases** (`data/workspaces/{id}.db`)
- One SQLite file per workspace, created during generation
- Contains 16 tables: 7 source data + 9 agent output tables
- Fully isolated: each workspace is a self-contained dataset
- Managed by the `Base` declarative base (distinct from the metadata DB's `WorkspaceBase`)

**3. Global Schema Database** (`data/nexus.db`)
- The default SQLAlchemy engine used to create the shared ORM schema at startup
- Dashboard routes require workspace credentials and never silently fall back to it
- Shares the `Base` schema with per-workspace DBs but is not populated by the workspace pipeline

### Schema Overview

**Source Tables** (generated by `backend/app/services/data_generation/`, with a CLI in `scripts/generate_data.py`):

| Table | Rows (5K workspace) | Description |
|-------|---------------------|-------------|
| `customers` | 5,000 | Customer profiles with demographics and account info |
| `subscriptions` | 5,000 | Subscription plans, MRR, billing cycles |
| `orders` | ~90,000 | Transaction history with amounts and dates |
| `behavioral_events` | ~750,000 | Login, feature usage, page view events |
| `support_tickets` | ~15,000 | Support interactions with categories and resolution |
| `feedback` | ~3,700 | NPS scores and free-text feedback |
| `campaigns` | ~45,000 | Email/push campaign engagement records |

**Agent Output Tables**:

| Table | Rows | Producing Agent |
|-------|------|-----------------|
| `customer_features` | 5,000 | BehaviorAgent |
| `customer_segments` | 5,000 | SegmentationAgent |
| `sentiment_results` | ~18,700 | SentimentAgent |
| `churn_predictions` | ~4,250 (active customers) | ChurnAgent |
| `recommendations` | ~4,250 (active customers) | RecommendationAgent |
| `executive_summaries` | 7 | NarrativeAgent |
| `audit_results` | 44 | AuditAgent |
| `query_results` | on demand | QueryAgent |
| `agent_runs` | 8 | All agents (execution logs) |

### Database Routing

The `get_db()` dependency in `backend/app/db/database.py` implements workspace-aware routing:

```python
def get_db(request: Request):
    workspace_id = request.headers.get("x-workspace-id")
    workspace_token = request.headers.get("x-workspace-token")
    if not workspace_id:
        raise HTTPException(401, "Workspace ID required")
    if not workspace_token:
        raise HTTPException(401, "Workspace token required")
    if not validate_workspace_access_token(workspace_id, workspace_token):
        raise HTTPException(403, "Invalid workspace token")
    db_path = get_workspace_db_path(workspace_id)
    if not db_path.exists():
        raise HTTPException(404, "Workspace database not found")
    ws_engine = get_workspace_engine(workspace_id)
    db = sessionmaker(bind=ws_engine)()
    yield db
```

---

## Agent Pipeline

### BaseAgent Abstract Base Class

All 8 agents inherit from `BaseAgent` and implement a uniform interface:

```
BaseAgent (ABC)
├── run(db)            → orchestrates the full execution
├── validate_output()  → checks output quality/completeness
├── execute(db)        → public entry point (run + validate + save)
└── save_run(db)       → logs execution to agent_runs table
```

Each agent replaces its output tables on every run, deleting and inserting in one transaction, so running it again gives the same result with no duplicates.

### Pipeline Execution Order

Agents run sequentially with explicit dependencies. Each agent reads from tables written by earlier agents:

```
Stage 8:  BehaviorAgent
          ├── Reads: customers, orders, behavioral_events, support_tickets, feedback
          └── Writes: customer_features (17 computed features per customer)
                │
Stage 9:  SegmentationAgent
          ├── Reads: customer_features
          └── Writes: customer_segments (RFM-based segment labels + reasons)
                │
Stage 10: SentimentAgent
          ├── Reads: feedback, support_tickets
          └── Writes: sentiment_results (per-text sentiment labels + scores)
                │
Stage 11: ChurnAgent
          ├── Reads: behavior_events, orders, support_tickets, feedback, sentiment_results, subscriptions
          └── Writes: churn_predictions (30-day probability + SHAP explanations, active customers)
                │
Stage 12: RecommendationAgent
          ├── Reads: customer_features, customer_segments, churn_predictions
          └── Writes: recommendations (next-best-action per active customer)
                │
Stage 13: NarrativeAgent
          ├── Reads: all agent output tables
          └── Writes: executive_summaries (7 sections)
                │
Stage 14: AuditAgent + QueryAgent
          ├── AuditAgent reads: all tables → writes: audit_results
          └── QueryAgent: on-demand NL query processing
```

### Reliability & Degraded Completion

The pipeline is a declarative spec in `services/pipeline.py` (`PIPELINE`), where each agent is an `AgentSpec` carrying a `critical` flag. Both the workspace generator and CLI use `execute_pipeline()`, which inspects each agent's `_status`:

Behavior, Segmentation, Sentiment, Churn, and Recommendation are critical: if one fails, the run stops and the workspace is marked `failed` with a message naming the agent. Narrative, Audit, and Query are not. If one of them fails or only partly succeeds, the run still finishes as `ready`, the problem goes into `pipeline_warnings`, and the computed `health` field reads `degraded` so the dashboard can show which sections may be incomplete.

All agents in an invocation share one `run_id`. Each stage replaces its output and writes its audit record in the same transaction; execution failures roll back output changes before recording failure. Partial validation results remain available with warnings. Source generation also commits all seven tables atomically and releases each generated frame before creating the next.

Missing or unreadable audit inputs produce failed findings. The Agent Audit endpoint selects the latest run per agent in SQL, including failures, instead of loading all successful history and hiding recent failures.

A workspace cannot get stuck in `generating`. The time budget from `generation_timeout_seconds(customer_count)` grows with workspace size and is checked by the worker at every checkpoint, including between batches of the events table, and by each status poll. A poll that finds the budget spent marks the workspace failed and tells the worker to stop. The owner, or anyone with the workspace's token, can also cancel a setup from the progress screen (`POST /api/workspaces/{id}/cancel`). Worker threads do not survive a restart, so on startup `reconcile_orphaned_workspaces()` marks any workspace still `generating` as failed with a retry message.

Each agent run's status, duration, token count, and summary (for the churn agent, its model metrics) go into `agent_runs`. The Agent Audit page shows them, and the churn page's model card reads the latest churn run.

### Optional Provider Architecture

The `LLMClient` service supports three modes, selected automatically by environment:

1. Mock (the default): no provider calls, no cost, works offline
2. Anthropic, when `ANTHROPIC_API_KEY` is set
3. OpenAI, when `OPENAI_API_KEY` is set

A provider is used for one thing: choosing a query template for an Ask Anything question the keyword matcher cannot place. It can only pick from the approved templates and never writes SQL. Narratives are built from templates, and all scoring, segmentation, and prediction uses rules and scikit-learn models, so results are deterministic and reproducible.

### ML Components

**ChurnAgent** trains a `GradientBoostingClassifier` to predict churn within the next 30 days:
- Training rows: monthly snapshots of every customer still active at each cutoff, labelled by whether they churned in the following 30 days. Features are measured as of the cutoff through the same `feature_engine` queries the BehaviorAgent uses, so nothing recorded after a customer left can reach the model.
- Features: 15 point-in-time metrics (logins, feature breadth, sessions, orders, support volume, sentiment, NPS, tenure, MRR, payment failures, auto-renewal). Subscription attributes have no history in the source data, so they are treated as fixed.
- Sampling: every churn snapshot is kept and retained snapshots are sampled to bound training time; scores are corrected for the sampling rate, so a probability reads as the 30-day chance of churning.
- Validation: out-of-fold ROC-AUC with each customer's snapshots kept in one fold.
- Scoring: active customers only, as of the end of the data window. Customers who already churned get no score and no recommendation.
- Explainability: SHAP `TreeExplainer` computes per-customer feature attributions
- Risk tiers: each score is compared with the workspace's usual 30-day churn rate, the share of past monthly snapshots followed by churn. Critical is 4× that rate or more, High 2–4×, Medium 1–2×, and Low below it. A healthy base is therefore mostly Low, and tier counts move when risk does. The rate and the cutoffs are recorded on the model card.

**SegmentationAgent** uses an RFM (Recency, Frequency, Monetary) waterfall classification:
- 5 segments: Champions, Loyal, At Risk, Needs Attention, New
- Each assignment includes a human-readable reason string
- Deterministic rules rather than clustering, so every assignment can be explained

---

## Synthetic Data Generation

The generation pipeline produces correlated, realistic data across 7 source tables. It runs as a background thread, reporting progress through 14 stages.

### Generation Flow

```
POST /api/workspaces/{id}/generate
  │
  ├── Mark workspace status → "generating"
  ├── Spawn background thread
  │
  │   Stages 1-7: Data Generation (services/data_generation/)
  │   ├── Stage 1: Customer profiles (Faker demographics + account dates)
  │   ├── Stage 2: Subscriptions (plan tiers, MRR, billing)
  │   ├── Stage 3: Orders (correlated with engagement patterns)
  │   ├── Stage 4: Behavioral events (login, feature, page view sequences)
  │   ├── Stage 5: Support tickets (category distribution, resolution times)
  │   ├── Stage 6: Feedback (NPS scores correlated with engagement)
  │   └── Stage 7: Campaigns (email/push with open/click rates)
  │
  │   Stages 8-14: Agent Pipeline
  │   ├── Stages 8-13: Individual agents (Behavior → Narrative)
  │   └── Stage 14: Finalization (Audit + Query)
  │
  └── Mark workspace status → "ready"
```

Data generation is seeded for reproducibility. The same seed + configuration always produces identical data. The tables are correlated: highly engaged customers place more orders, give better NPS scores, and churn less.

Churn can happen at any tenure past two months, with a long tail past the first year. Exactly `churn_rate` of customers churn inside the data window. Customers whose churn date falls after the window stay active but are already on their way out: their activity fades and their support and feedback sour toward that date, which is what the churn model learns to catch. That date is generator state and is never stored.

### CSV Import

An owner can build a workspace from uploaded CSV files instead (`POST /api/workspaces/import`, implemented in `services/data_import.py`). Each file maps to one source table; only `customers.csv` is required, and `GET /api/workspaces/import/spec` lists the accepted columns. Values are parsed and rewritten into the generator's formats (ISO dates and zone-free timestamps) because the feature queries compare dates as text. Every problem in every file is collected and returned at once as a `422`, and nothing is written unless the whole upload is valid. The upload's size is checked from `Content-Length` before the body is parsed.

An imported workspace records `reference_date` in `workspace_context`: the day after the latest date in the upload. The feature engine and churn model measure recency from it rather than from the synthetic window's end. Regenerating an imported workspace reruns the agents without touching the source tables, and a `.imported` marker file beside its database keeps storage pruning away from data that has no seed to rebuild it from.

### Configuration Controls

Each workspace supports these generation parameters:

| Parameter | Default | Description |
|-----------|---------|-------------|
| `customer_count` | 5,000 | Number of customer profiles to generate |
| `churn_rate` | 0.15 | Proportion of customers who churn inside the data window |
| `industry` | varies | Industry vertical (affects company naming and patterns) |
| `seed` | 42 | Random seed for reproducibility |
| `include_outage` | true | Whether to simulate a service outage event |

---

## Frontend Architecture

### Component Hierarchy

```
App (BrowserRouter)
├── WorkspaceHub              — workspace selection and creation
└── Layout                    — app shell (sidebar + content area)
    ├── Sidebar               — navigation + workspace indicator
    ├── GenerationView        — SVG progress ring + timeline (during generation)
    └── Page Routes
        ├── Overview          — hero KPIs + narrative + pipeline health
        ├── Customers         — paginated cross-agent customer table
        ├── Segments          — segment distribution + per-segment cards
        ├── ChurnRetention    — risk tiers + feature importance
        ├── Sentiment         — sentiment distribution + topic table
        ├── Recommendations   — action distribution + priority table
        ├── Agents            — audit results + agent run history
        └── AskAnything       — conversational NL query interface
```

### State Management

- **Server state**: TanStack Query manages fetching and cancellation. `useWorkspaceQuery` scopes dashboard keys to workspace ID and completion time; cache clearing cancels matching requests. Request credentials are captured so retries and delayed errors cannot affect another active workspace.
- **Workspace state**: React Context (`WorkspaceContext`) holds the active workspace ID, synced to `localStorage`
- **No client-side state library**: Component-local state via `useState` for UI interactions

### Design System

The UI follows a cinematic glassmorphism direction:

- **5-tier glass panel system**: `.glass`, `.glass-surface`, `.glass-elevated`, `.glass-strong`, `.glass-hero`
- **Gradient borders**: `background-clip: padding-box, border-box` with gradient border-box
- **SVG noise texture**: Inline SVG `feTurbulence` at 3% opacity on all glass surfaces
- **6 ambient orbs**: Floating radial gradients with drift animations for atmospheric depth
- **Typography**: Geist Sans (UI text) + Geist Mono (numbers and data)

Shared components in `components/shared/` (`Card`, `ChartCard`, `StatCard`, `Badge`, `Skeleton`, `ExportButton`, and others) carry the glass styling and entrance animations.

---

## Security & Validation

### Query Safety

The `QueryAgent` uses strict intent classification + whitelisted SQL patterns. No user-supplied text is interpolated into SQL queries. The agent:

1. Classifies the user's natural language query into a fixed set of intents
2. Maps the intent to a pre-defined, parameterized SQL template
3. Executes the template with safe parameter binding
4. Returns structured results

### Input Validation

- All API request/response data is validated through Pydantic schemas
- Route endpoints use the `@handle_errors` decorator for consistent error handling
- Workspace IDs are validated against the generated 12-character hexadecimal format before database path resolution
- Dashboard routes require a valid per-workspace token before opening a workspace database
- Workspace management routes require owner access, either a deployment-level `ADMIN_API_TOKEN` or a first-run owner passcode
- Database file existence is checked before opening connections

### Resource Controls

- `MAX_WORKSPACES` limits the number of retained owner workspaces
- `MAX_DEMO_WORKSPACES` independently caps retained public demos (default `25`); owner and legacy records do not consume demo slots
- When the demo pool fills, admission deletes failed demos first, then the oldest completed demos, including their SQLite files and sidecars; quota cleanup never deletes owner/legacy records or live generation workers
- Demo admission, quota cleanup, and generation start share a process lock so concurrent requests cannot overfill the pool or reclaim a demo being regenerated
- `MAX_CONCURRENT_GENERATIONS` limits simultaneous background generation jobs
- Generation start requests return `429` when capacity is reached, and `507` when the setup would not fit on the data volume: about 80 KB per generated customer at peak, while the data is written in one transaction and the write-ahead log holds a second copy, plus the free-space reserve afterwards
- A finished setup truncates its write-ahead log, which SQLite otherwise keeps at its largest size; a failed setup deletes its partial database
- Startup reconciliation marks interrupted `generating` workspaces as failed with a retryable message
- `MAX_DEMO_STARTS_PER_HOUR` caps public demo starts across all visitors, and demos younger than `DEMO_MIN_AGE_MINUTES` are never reclaimed
- Wrong owner passcodes and setup codes are throttled after `OWNER_AUTH_MAX_GUESSES` distinct guesses per `OWNER_AUTH_WINDOW_SECONDS`; these limits are global because proxies hide client addresses
- CSV imports are limited to 10,000 customers and `MAX_IMPORT_MEGABYTES` in total

### Error Handling

A standardized `@handle_errors("endpoint_name")` decorator wraps all route handlers:
- Catches exceptions and logs structured context via `structlog`
- Returns consistent `{"detail": "...", "user_message": "..."}` error responses
- Prevents stack traces from leaking to the client

### CORS

CORS origins are configurable via the `CORS_ORIGINS` environment variable (comma-separated). In development, defaults to `http://localhost:5173`. In production, set to the Vercel frontend URL.

---

## Deployment

### Railway (Backend)

- **Container**: Python 3.11-slim Docker image
- **Entry point**: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- **Persistent volume**: Mounted at `/app/data` for SQLite databases
- **Health check**: `GET /api/health` returns `{"status": "healthy"}`
- **Auto-deploy**: GitHub integration deploys on push to `main`

### Vercel (Frontend)

- **Framework**: Vite (auto-detected)
- **Root directory**: `frontend/`
- **Build**: `npm run build` → `dist/`
- **API proxy**: Vercel rewrites route `/api/*` to the Railway backend
- **Auto-deploy**: GitHub integration deploys on push to `main`

### Environment Variables

| Variable | Where | Required | Default |
|----------|-------|----------|---------|
| `PORT` | Railway | Auto-injected | — |
| `CORS_ORIGINS` | Railway | No | `http://localhost:5173` |
| `APP_ENV` | Railway | No | `development` |
| `LOG_LEVEL` | Railway | No | `INFO` |
| `ADMIN_API_TOKEN` | Railway | No | `""` |
| `MAX_WORKSPACES` | Railway | No | `25` |
| `MAX_DEMO_WORKSPACES` | Railway | No | `25` |
| `MAX_CONCURRENT_GENERATIONS` | Railway | No | `1` |
| `PUBLIC_SYNTHETIC_ACCESS` | Railway | No | `true` |
| `ANTHROPIC_API_KEY` | Railway | No | `""` (mock mode) |
| `OPENAI_API_KEY` | Railway | No | `""` (mock mode) |
