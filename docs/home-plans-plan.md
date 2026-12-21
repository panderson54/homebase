# Home Plans (proposed projects) — Architecture & Build Plan

## Context

Homebase tracks what the house *has* (appliances, zones, rooms, paint) and
what's been *done* to it (maintenance, service visits, accepted-quote
projects). It has nowhere to track what we *want to do* to it: ideas that are
still being scoped, compared and decided.

A **Plan** is that missing record: one proposed change to the house, and the
central place for every decision and piece of data about it. Plans range from
simple to large:

- **Replace the stove**: tied to one appliance (the current range). Its
  dimensions and electrical specs are the constraints for the new one.
  Candidate ranges are compared as options.
- **Replace the front door**: one or more vendor quotes, concept images of
  candidate doors, and requirements (material, hinge count, lockset).
- **Home theater build-out**: tied to a room, several appliances and paint
  colors, with many aesthetic and technical requirements. It's large enough
  to split into sub-plans (projector, screen, audio, lighting, paint).

Plans must be fully usable over MCP so AI agents can stub, research and
refine them, including attaching images such as concept renders.

### Decisions made with the user

| Question | Decision |
|---|---|
| Statuses | Idea → Scoping → Quoting → Ready → In progress → Done, plus Shelved |
| Options (candidates to compare) | Yes: a first-class part of a plan |
| Retiring the old appliance or creating the new one when a plan finishes | No dedicated feature. The user or an agent does it with existing tools. |
| Budget | A single number |
| Agent access over MCP | Full read/write, including image uploads |
| Priority | Low / Medium / High / Urgent (same scale as feature requests) |

### Naming: "Plan", not "Project"

"Project" already means the **execution lifecycle of an accepted quote**
(`app/project_service.py`: Accepted → Deposit paid → Scheduled → In progress →
Done). A plan comes before that and is wider than it: a plan can have
several quotes (or none), and once one is accepted, that quote's existing
project tracker covers execution. Calling the new entity a Plan avoids
two "projects" that mean different things. The UI calls them "Plans" (the
list page can be subtitled "proposed projects & ideas").

---

## Data model (`app/models.py`)

### New enums

```python
class PlanStatus(str, enum.Enum):
    idea = 'idea'
    scoping = 'scoping'
    quoting = 'quoting'
    ready = 'ready'
    in_progress = 'in_progress'
    done = 'done'
    shelved = 'shelved'

class PlanPriority(str, enum.Enum):
    low = 'low'; medium = 'medium'; high = 'high'; urgent = 'urgent'

class RequirementCategory(str, enum.Enum):
    aesthetic = 'aesthetic'; technical = 'technical'
    functional = 'functional'; other = 'other'

class RequirementImportance(str, enum.Enum):
    must = 'must'; nice = 'nice'

class OptionStatus(str, enum.Enum):
    considering = 'considering'; chosen = 'chosen'; rejected = 'rejected'
```

`DocumentEntityType` gains `plan` and `plan_option`. `DocumentType` gains
`concept` (concept image or render) and `spec_sheet`.

### `Plan` (table `plans`)

| Column | Type | Notes |
|---|---|---|
| id | int PK | |
| household_id | FK households, not null | household scoping |
| parent_id | FK plans, nullable | sub-plans (e.g. theater → audio) |
| title | String(200), not null | |
| summary | String(300) | one-line pitch shown in lists |
| body | Text | free Markdown: background, research notes, open questions |
| status | Enum PlanStatus, default idea | |
| priority | Enum PlanPriority, default medium | |
| target_date | Date, nullable | |
| budget | Numeric(10,2), nullable | |
| created_at / updated_at | DateTime | `updated_at` shows when an agent last touched it |

Relationships: `children` (sub-plans), `requirements`, `options`,
`decisions`, `quotes` (via `VendorQuote.plan_id`), and the many-to-many links
below. Deleting a plan cascades to its requirements, options and decisions,
and unlinks its quotes and documents. Sub-plans are kept but detached
(`parent_id` becomes NULL). Nothing a plan *links to* is ever deleted with it.

### Links to existing entities (many-to-many)

One small association table per type, so foreign keys and `ON DELETE
CASCADE` keep links consistent when an appliance or room is deleted:

- `plan_rooms (plan_id, room_id)`
- `plan_zones (plan_id, zone_id)`
- `plan_appliances (plan_id, appliance_id)`
- `plan_paint_colors (plan_id, paint_color_id)`
- `plan_vendors (plan_id, vendor_id)`: for vendors you're considering who
  haven't quoted yet

Each existing model gets a `plans` backref, so appliance, room and zone pages
can show "Plans involving this".

**Quotes** are different: in practice a quote prices one job, so
`vendor_quotes` gets a nullable `plan_id` FK rather than a link table. This
matches how a quote already points at one appliance or zone.

### `PlanRequirement` (table `plan_requirements`)

`id, plan_id (FK, not null), text String(300), category RequirementCategory,
importance RequirementImportance (default must), notes Text, sort_order int`

Examples: "Fiberglass, not steel" (aesthetic, must) · "3 ball-bearing hinges"
(technical, must) · "Smart lock compatible" (functional, nice).

### `PlanOption` (table `plan_options`)

`id, plan_id (FK, not null), name String(200), description Text,
price Numeric(10,2), product_url String(1000), status OptionStatus (default
considering), notes Text, sort_order int, created_at`

Images and links attach to an option through `DocumentLink(entity_type=
plan_option)`, so each candidate door carries its own concept images.
**Choosing** an option puts any previously chosen option back to
*considering*. It does not reject the others, so nothing is lost. A plan
with several independent choices (theater: projector *and* screen) uses
sub-plans, each with its own options.

### `PlanDecision` (table `plan_decisions`)

`id, plan_id (FK, not null), decided_on Date (default today),
summary String(300), rationale Text, option_id (FK plan_options, nullable,
SET NULL), decided_by String(120), created_at`

An append-only log: "2027-01-04: Chose fiberglass over steel: no rust
near the coast, paintable." `decided_by` is the user's name from the web UI
or the agent's self-reported name over MCP (same idea as
`FeatureRequest.submitted_by`).

### `Document.caption` (new nullable column, String(300))

Plans are image- and link-heavy, and a gallery of uncaptioned files or bare
URLs is hard to read. A caption ("Door A, Therma-Tru Classic Craft, black")
is useful everywhere documents appear, so it goes on `Document` itself.

### Migration

One Alembic migration: new tables, `vendor_quotes.plan_id`, and
`documents.caption`. Enum columns use `native_enum=False` like the rest of
the schema, so adding values to `DocumentEntityType`/`DocumentType` needs no
DDL beyond widening the string length if a new value is longer. Check
`test_migrations.py` patterns.

---

## Services

### `app/plan_service.py` (new)

The only module that creates or changes plans, requirements, options and
decisions. Shared by the web routes and the MCP tools, the same way
`feature_request_service.py` is. Raises `PlanError(ValueError)` for bad
input. Every function takes `household_id` and validates that every linked id
(room, zone, appliance, paint color, vendor, quote, parent) belongs to that
household.

- `create_plan(household_id, title, **fields)`, `update_plan(plan, **fields)`,
  `delete_plan(plan)`
- `set_parent(plan, parent)`: rejects cycles (a plan can't become its own
  ancestor)
- `link(plan, entity_type, entity_id)` / `unlink(...)` for rooms, zones,
  appliances, paint colors and vendors; `attach_quote` / `detach_quote`
- `add_requirement`, `update_requirement`, `delete_requirement`, `reorder`
- `add_option`, `update_option`, `choose_option`, `delete_option`
- `add_decision`
- `sync_status_from_quote(quote)`: see *Status sync* below
- `to_dict(plan, detail=False)` and `to_markdown(plan)`: one serialization
  used by MCP `get_plan`, the context export, and a "Copy as Markdown" button
  on the plan page (handy for pasting into any AI tool)

### Status sync with quotes (assumption; easy to drop)

When a quote attached to a plan is **accepted**, the plan moves to *Ready*.
When the quote's project is **started**, the plan moves to *In progress*.
When the project is **done**, the plan moves to *Done*. Status only ever moves
**forward** automatically and never overrides *Shelved*. It's called from
`vendor_quote_service.accept()` and `project_service.advance()`/`set_dates()`.
This keeps a plan's status honest without manual updates, and its quote's
detailed stage still lives in the existing project tracker.

### `app/document_service.py` (extend)

- Accept a `caption` in `save_and_link` and `set_primary_photo*`.
- Add `save_bytes_and_link(household_id, entity_type, entity_id, doc_type,
  filename, data: bytes, caption=None)` for MCP uploads. It wraps the bytes in
  a Werkzeug `FileStorage` and goes through the existing `_save_upload`, so
  agent images get the same extension allowlist and Pillow re-encode
  (which strips anything that isn't a valid image).
- `update_caption(document, caption)`.

### `app/context_export_service.py`

Add a "Plans" section (non-Done, non-Shelved plans, highest priority first),
using `plan_service.to_markdown`.

---

## MCP tools (`app/mcp_server.py`)

All tools are plain functions in `TOOLS`, wrapped by the existing
`_in_app_context`. Bad input raises `ValueError` and reaches the agent as a
`ToolError`. Update the module docstring: agents may now create and edit
plans. They still may **not** create appliances, zones or rooms, which stay
manual; a plan for a new range links to the existing range and describes the
new one as an option.

**Guide**
- `plan_instructions()`: conventions for agents. Use requirements for
  constraints, options for candidates, decisions for anything settled, and
  the body for narrative and research. Sign `decided_by`. Check
  `list_plans` before creating a duplicate. Don't change *status* to
  Done/Shelved unless asked.

**Discover what to link**
- existing: `list_appliances`, `list_zones`, `list_vendors`
- new: `list_rooms`, `list_paint_colors`, `list_quotes(vendor_id=None,
  without_plan=False)`
- new: `get_appliance(appliance_id)`: make, model, dimensions, electrical
  specs, capacity and install date. This is what "reference the existing
  range" needs.

**Plans**
- `list_plans(status=None, priority=None, room_id=None, appliance_id=None,
  zone_id=None, parent_id=None)`: compact rows
- `get_plan(plan_id)`: everything: fields, body, links (with key appliance
  specs inline), requirements, options (each with its documents), decisions,
  quotes (amount, vendor, status, project stage), documents, sub-plans, plus a
  `markdown` rendering
- `create_plan(title, summary=None, body=None, status='idea',
  priority='medium', target_date=None, budget=None, parent_id=None,
  room_ids=[], zone_ids=[], appliance_ids=[], paint_color_ids=[],
  vendor_ids=[])`
- `update_plan(plan_id, ..., body_append=None, clear=None)`: `body_append`
  adds a section without the agent re-sending (and risking clobbering) the
  whole body. Omitted arguments mean "unchanged", so fields to empty are named
  in `clear` (the same pattern on `update_requirement` and `update_option`)
- `link_to_plan(plan_id, entity_type, entity_id)` /
  `unlink_from_plan(...)`; entity_type is one of room, zone, appliance,
  paint_color, vendor, quote

**Requirements, options, decisions**
- `add_requirement`, `update_requirement`, `delete_requirement`
- `add_option`, `update_option`, `choose_option`, `delete_option`
- `add_decision(plan_id, summary, decided_by, rationale=None,
  option_id=None, decided_on=None)`, `delete_decision`

**Attachments**
- `add_plan_link(plan_id | option_id, url, caption=None,
  doc_type='other')`: stores the URL only. The server never fetches it, so
  there's no server-side request forgery (SSRF) risk.
- `upload_plan_image(plan_id | option_id, filename, image_base64,
  caption=None, doc_type='concept')`: PNG/JPG/WebP/PDF; decoded size capped
  at 10 MB (under the app's 16 MB request limit); re-encoded via
  `save_bytes_and_link`
- `get_attachment_image(document_id)`: returns the image, scaled to fit
  1568 px, as MCP image content, so an agent can *see* earlier concept images
  and screenshots (any of the household's uploaded images, e.g. an appliance's
  rating-plate photo). Agents can't fetch them over HTTP because the site is
  behind Google sign-in.
- `update_attachment_caption(document_id, caption)`,
  `remove_plan_attachment(document_id, plan_id | option_id)`

**Deliberately not exposed:** `delete_plan`. Agents can set status
*Shelved*, but permanently deleting a plan stays a human action in the web
UI, the same as approving feature requests.

---

## Web UI

New route module `app/routes/plans.py` (registered in
`routes/__init__.py`), templates in `app/templates/plans/`, and a **Plans**
nav item. Every route uses `@login_required` and a new
`get_household_plan_or_404()` in `routes/helpers.py`. Child items
(requirement, option, decision) are fetched through their plan:
`get_plan_child_or_404(plan, Model, id)`.

- **`/plans`**: list grouped by status (Idea, Scoping, Quoting, Ready, In
  progress; Done/Shelved collapsed), sorted by priority then target date.
  Each row shows priority badge, target date, budget, room/appliance chips,
  option count and a thumbnail (first concept image). Filters: status,
  priority, room.
- **`/plans/new`**, **`/plans/<id>/edit`**: title, summary, status, priority,
  target date, budget, parent, multi-selects for rooms, zones, appliances,
  paint colors and vendors, and the Markdown body.
- **`/plans/<id>`**: detail page with these sections:
  1. Header: status and priority badges, target date, budget (with the
     accepted quote amount beside it, if any), parent breadcrumb.
  2. **Involves**: linked rooms, zones, appliances and paint colors as cards.
     Appliance cards show dimensions and electrical specs (the stove case);
     paint cards show the color swatch.
  3. **Overview**: the rendered Markdown body.
  4. **Requirements**: grouped by category, must/nice badges, inline
     add/edit/delete.
  5. **Options**: cards side by side with image gallery, price, product
     link, notes, and Choose/Reject buttons.
  6. **Quotes**: attached quotes with their project stage, links to the
     existing quote pages, and attach/detach controls.
  7. **Decisions**: a timeline, with an add form.
  8. **Attachments**: images and links with captions, upload/add-link
     forms (reusing the documents partials).
  9. **Sub-plans**: list, plus "Add sub-plan".
  - "Copy as Markdown" button (uses `plan_service.to_markdown`).
- **Cross-links**: a "Plans" panel on appliance, room and zone detail pages,
  and a plan picker on the quote form.

### Markdown rendering: security note

The plan body, option descriptions and decision rationale are written by
agents as well as by the user, so rendered Markdown must be **sanitized**.
Add `markdown` + `nh3` to `requirements.txt` and expose one Jinja filter
(`|markdown`) that renders, then cleans to an allowlist of tags and attributes
(links get `rel="noopener noreferrer"`; no raw HTML, scripts or event
handlers). Never use `|safe` on these fields directly.

---

## Tests

Following the CLAUDE.md rules:

- `tests/test_plan_service.py`: create/update/delete, household validation
  of every linked id, parent-cycle rejection, choose-option semantics,
  status sync (only forward, never from Shelved), Markdown serialization.
- `tests/test_plans.py` (routes): for each route, a 404 for another
  household's plan or child item, invalid input, and success.
  Also a Markdown sanitization case (a `<script>` in the body is stripped).
- `tests/test_mcp_server.py`: each new tool's happy path and main error.
  For `upload_plan_image`: bad base64, a disallowed extension, an oversize
  file, and a non-image payload with an image extension (Pillow rejects it).
  Also a `get_plan_image` round trip.
- `tests/test_document_service.py`: `save_bytes_and_link`, caption.
- `tests/test_export.py`: plans section.
- `tests/test_migrations.py`: the new migration upgrades/downgrades cleanly.

---

## Build order

Each phase is one pull request that leaves the app working. All four are
built (branch `claude/optimistic-planck-a00ym1`).

1. **Model + service.** Models, migration, `plan_service`, document
   caption and `save_bytes_and_link`, with tests. There's no UI yet.
2. **MCP tools.** Every tool above, with tests. After this phase, agents can
   stub and flesh out plans (front door, stove, theater) right away, before
   any UI exists.
3. **Web UI, core.** Plans list, create/edit, and the detail page with
   overview, requirements, options, decisions and attachments, plus the
   sanitized Markdown filter and nav item.
4. **Integration.** Quote ↔ plan attach and status sync, "Plans" panels on
   appliance/room/zone pages, sub-plans UI, context export section, and
   "Copy as Markdown".

## Open items (defaults assumed above; say if any are wrong)

- **Status sync from quotes** is on, forward-only.
- **Sub-plans** allow any depth in the data model, but the UI shows only one
  level of nesting on the detail page.
- **Agents can't hard-delete plans**; they can delete requirements, options,
  decisions and attachments.
- **One plan per quote** (FK on the quote), not many-to-many.
