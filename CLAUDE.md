# Homebase — Claude Instructions

## Architecture & Code Quality Principles

These rules apply to all new code and modifications in this codebase. Adapted
from the `ledger_finance` app's conventions.

### Module Structure

```
app/
  maintenance_calc.py     # Pure due-date math (add_interval, compute_next_due, due_bucket)
  category_templates_data.py  # Seed data: category -> default tasks/consumables/pro-service interval
  template_service.py     # Applies a category template to a newly created appliance
  maintenance_task_service.py  # Sets a task's last-completed/next-due dates; new tasks
                           #   start their schedule as of creation (start_schedule)
  document_service.py     # Document storage + entity linking (save/fetch/unlink) — the
                           #   only module that touches Document/DocumentLink directly
  vendor_service.py        # Resolves a vendor pick/quick-add for a service-record submission
  vendor_types_data.py     # Suggested vendor types for the select-with-"other" picker
  vendor_quote_service.py  # Vendor quote CRUD + linking a quote to its job (the Appliance/
                           #   Zone pro service it prices); accepting one declines that job's others;
                           #   also sets the quote's plan, so plan status sync sees the right plan
  project_service.py       # Accepted-quote lifecycle (Accepted → Deposit paid → Scheduled → In progress → Done)
  plan_data.py             # Plan (proposed project) status/priority/requirement/option labels
  plan_service.py          # Plans: CRUD, links (rooms/zones/appliances/paint/vendors/quotes),
                           #   requirements, options, decisions, quote→plan status sync;
                           #   validates every linked id against the plan's household
  plan_serializer.py       # Plan → dict (MCP) and → Markdown (export, "copy for AI")
  markdown_render.py       # The `|markdown` Jinja filter: Markdown → allowlist-sanitized HTML.
                           #   Use it for any user/agent-written Markdown; never `|safe`
  context_export_service.py  # Builds the Markdown context export
  feature_request_data.py  # Agent feature request choices, field specs, agent instructions
  feature_request_service.py  # Validate/create/update/review/render agent feature requests
                           #   (shared by routes/agent_requests.py and mcp_server.py)
  auth_service.py         # Google sign-in: allowlist matching (config-only, no DB/UI)
                           #   + first-sign-in user provisioning
  access_control.py       # Deny-by-default before_request guard: every endpoint not in
                           #   PUBLIC_ENDPOINTS needs a signed-in, still-allowlisted user
  mcp_server.py           # MCP tools as plain functions + create_mcp_server(flask_app),
                           #   which runs each call in its own app context
  mcp_http.py             # One ASGI app (asgi.py): /mcp behind a bearer token, else Flask
  mcp_token_service.py    # Remote MCP tokens: parse/verify HOMEBASE_MCP_TOKENS (hashes only)
  cli.py                  # `flask seed-templates`, `flask mcp-token`
  routes/                 # Request handlers split by domain (sub-package)
    __init__.py           # Blueprint + sub-module imports
    helpers.py            # Shared route utilities (household scoping, slugify, parse_date)
    auth.py, dashboard.py, appliances.py, documents.py,
    maintenance.py, consumables.py, service_records.py, vendors.py, vendor_quotes.py,
    paint_colors.py, home.py, export.py,
    plans.py              # Plans list/detail/form + requirement/option/decision/attachment/quote actions
    agent_requests.py     # Unlisted /agent-request page (no nav link)
  models.py                # SQLAlchemy ORM models
```

### SOLID & Modularity Rules

**Single Responsibility**: Each module has one job.
- Route handlers only handle HTTP: parse request → call service/model → return response
- `template_service.py` contains the one piece of cross-cutting business logic
  (applying a category template); anything similar belongs in its own service
  module, not inline in a route
- Models are thin: no business logic beyond simple property accessors
  (e.g. `Appliance.pro_service_next_due`)
- `maintenance_calc.py` has zero Flask/DB imports — keep all due-date math there,
  unit-testable in isolation

**DRY**: Before adding code, check for an existing utility:
- Household-scoped fetch-or-404 → `app/routes/helpers.get_household_appliance_or_404()`
- Date parsing from HTML `<input type="date">` → `app/routes/helpers.parse_date()`
- Category slug generation → `app/routes/helpers.slugify()`
- Due-date math → `app/maintenance_calc.py` (`add_interval`, `compute_next_due`, `due_bucket`)
- Creating/fetching/deleting a document (appliance- or home-attached) →
  `app/document_service.py` (`save_and_link`, `get_documents_for`,
  `unlink_and_maybe_delete`; `save_bytes_and_link` for bytes not from a web
  form) — never construct `Document`/`DocumentLink` rows directly in a route
- Creating or changing a plan, its links, requirements, options or decisions →
  `app/plan_service.py` — never set those model fields directly

**Dependency Direction**: Routes → Services → Models. Never import routes from
services or models.

**Household scoping**: Every query for an appliance-owned resource
(maintenance task, consumable) must go through `get_household_appliance_or_404()`
(directly or via the resource's own `appliance_id`) so one household can
never read or modify another's data — there is no other access-control
layer in this app. Vendors go through the equivalent
`get_household_vendor_or_404()` (vendor quotes then via
`get_vendor_quote_or_404(vendor, quote_id)`, or `get_household_quote_or_404()`
when the route has no vendor in its URL), paint colors through
`get_household_paint_color_or_404()`, plans through `plan_service` (which checks every
id it links against the plan's household), feature requests through
`get_household_feature_request_or_404()`. A `Document` isn't owned by an appliance
directly (see `DocumentLink` in `models.py`), and a `ServiceRecord` isn't
always owned by an appliance either (a vendor visit can stand alone) — both
carry their own `household_id` — check that directly when scoping access
(see `document_file` in `routes/documents.py` and
`_get_service_record_or_404` in `routes/service_records.py`).

**Authentication**: `access_control.py` already denies every request from a
signed-in-but-not-allowlisted or anonymous client, so a new route is private by
default — keep `@login_required` on it anyway, and never add to
`PUBLIC_ENDPOINTS`/`PUBLIC_STATIC_FILES` unless the login page itself needs it.
The allowlist (`HOMEBASE_ALLOWED_EMAILS`) is server config only; don't add a
UI or table for it. The same goes for remote MCP tokens (`HOMEBASE_MCP_TOKENS`),
which unlock only `/mcp` — `mcp_http.py` routes that path before Flask, so the
Flask guard never sees it; don't make a token grant website access.

**New Route Domains**: Add routes to the appropriate sub-module in
`app/routes/`. If none fits, create a new sub-module and register it in
`app/routes/__init__.py`.

### What NOT to Do
- Do not add business logic to route handlers — extract to a service or a
  model property
- Do not duplicate due-date math — import from `app/maintenance_calc.py`
- Do not add new module-level mutable globals — use class instances or app config
- Do not silently swallow exceptions in service error paths — callers should decide
- Do not skip the household-scoping helper "just this once" on a new route

---

## Pre-Commit Clean Code Pass

Before creating any commit, run a clean code pass over all changed files.

### SOLID & DRY
- Does any new function duplicate logic that already exists elsewhere? Search
  `app/routes/helpers.py`, `app/maintenance_calc.py`, and adjacent route
  modules before writing new code.
- Does any route handler contain business logic that belongs in a service or
  model property?

### Readability & Comments
- Remove any docstring or comment that describes WHAT the code does —
  well-named identifiers do that already.
- Keep only comments that explain a non-obvious WHY: a hidden constraint, a
  subtle invariant, a workaround, or a surprising omission.
- Prefer one-liner docstrings over multi-line blocks.

### Test Coverage
- Every new route needs at least: resource-not-found (404, via household
  scoping), invalid input, and success cases.
- Every new pure function in `maintenance_calc.py` needs unit tests covering
  its edge cases (boundary dates, missing/None inputs).
- Do not add tests that exercise the same code path twice under different names.

### Run the test suite
```bash
.venv/bin/python -m pytest tests/ -q
```
All tests must pass before committing.

---

## Database Migrations

Back up `data/homebase.db` before running a migration in a real deployment
(there is no automated backup script yet — copy the file manually):

```bash
cp data/homebase.db data/homebase.db.bak
flask db upgrade
```

To add a new migration after changing `app/models.py`:

```bash
FLASK_APP=run.py flask db migrate -m "describe the change"
FLASK_APP=run.py flask db upgrade
```
