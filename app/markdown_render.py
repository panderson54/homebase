"""Markdown → safe HTML for text written by users and by AI agents (plan bodies, option
descriptions, decision rationale). Agents' text is untrusted input to the page, so the HTML
is always cleaned against an allowlist after rendering, never marked safe as-is."""
import markdown
import nh3
from markupsafe import Markup

ALLOWED_TAGS = {
    'p', 'br', 'hr', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'strong', 'em', 'del', 'code', 'pre',
    'blockquote', 'ul', 'ol', 'li', 'a', 'table', 'thead', 'tbody', 'tr', 'th', 'td',
}
# No <img>: a remote image in text would load from a third party on every page view;
# images belong in attachments, which are stored here.
ALLOWED_ATTRIBUTES = {'a': {'href', 'title'}, 'th': {'align'}, 'td': {'align'}}
ALLOWED_URL_SCHEMES = {'http', 'https', 'mailto'}


def render_markdown(text):
    if not text:
        return Markup('')
    html = markdown.markdown(text, extensions=['extra', 'sane_lists', 'nl2br'])
    cleaned = nh3.clean(
        html, tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes=ALLOWED_URL_SCHEMES,
        link_rel='noopener noreferrer nofollow',
    )
    return Markup(cleaned)
