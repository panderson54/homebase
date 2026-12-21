"""Display labels for Plan enums (proposed projects: see docs/home-plans-plan.md)."""

STATUS_LABELS = {
    'idea': 'Idea',
    'scoping': 'Scoping',
    'quoting': 'Quoting',
    'ready': 'Ready',
    'in_progress': 'In progress',
    'done': 'Done',
    'shelved': 'Shelved',
}

PRIORITY_LABELS = {
    'low': 'Low',
    'medium': 'Medium',
    'high': 'High',
    'urgent': 'Urgent',
}

REQUIREMENT_CATEGORY_LABELS = {
    'aesthetic': 'Aesthetic',
    'technical': 'Technical',
    'functional': 'Functional',
    'other': 'Other',
}

REQUIREMENT_IMPORTANCE_LABELS = {
    'must': 'Must have',
    'nice': 'Nice to have',
}

OPTION_STATUS_LABELS = {
    'considering': 'Considering',
    'chosen': 'Chosen',
    'rejected': 'Rejected',
}


def agent_instructions_text():
    """Conventions for AI agents working on plans over MCP (the plan_instructions tool)."""
    def values(labels):
        return ', '.join(labels)

    return f"""\
Plans are proposed changes to the house (ideas, remodels, replacements) and the one place
for every decision and piece of data about them. Keep each kind of information in its place:

- body: narrative Markdown: background, research findings, open questions. Prefer
  update_plan(body_append=...) to add a section rather than resending the whole body.
- requirements: constraints the result must meet, one per item ("3 ball-bearing hinges",
  "fits a 30-inch opening"). category: {values(REQUIREMENT_CATEGORY_LABELS)};
  importance: {values(REQUIREMENT_IMPORTANCE_LABELS)}.
- options: candidates being compared (a door style, a range model), each with its own price,
  product_url, notes, images and links. Status: {values(OPTION_STATUS_LABELS)}. Choosing one
  puts any previous choice back to considering. When a plan has several independent choices
  (a theater's projector AND screen), make sub-plans (parent_id) with their own options.
- decisions: anything settled, with the rationale, signed with decided_by (your name).
- links: rooms, zones, appliances, paint colors, vendors and quotes the plan involves. Find ids
  with list_rooms / list_zones / list_appliances / list_paint_colors / list_vendors /
  list_quotes. Link an existing appliance being replaced and read its specs with
  get_appliance. Appliances, rooms and zones can't be created here: describe a new appliance
  as an option.
- attachments: web links (add_plan_link) and images or PDFs (upload_plan_image), on the plan
  or on one option. Always give a caption. View an uploaded image with get_attachment_image.

Plan status: {values(STATUS_LABELS)}. Priority: {values(PRIORITY_LABELS)}.
Accepting a linked quote moves a plan forward automatically. Don't set a plan to done or
shelved unless the user asked; plans can't be deleted over MCP.

Before creating a plan, check list_plans for an existing one. Dates are YYYY-MM-DD; money is
a plain number.
"""
