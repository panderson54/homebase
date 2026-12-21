import io
from decimal import Decimal

import pytest
from PIL import Image

from app import plan_service, vendor_quote_service
from app.markdown_render import render_markdown
from app.models import (
    Appliance, Document, Household, OptionStatus, Plan, PlanDecision, PlanOption,
    PlanPriority, PlanRequirement, PlanStatus, RequirementImportance, Room,
)


def _png(name='door.png'):
    buf = io.BytesIO()
    Image.new('RGB', (8, 6), color='navy').save(buf, format='PNG')
    buf.seek(0)
    return buf, name


@pytest.fixture
def kitchen(db, household):
    room = Room(household_id=household.id, name='Kitchen', floor='Main')
    db.session.add(room)
    db.session.commit()
    return room


@pytest.fixture
def stove(db, household, kitchen):
    appliance = Appliance(household_id=household.id, name='Range', category='range', room_id=kitchen.id,
                          dimensions='30" W', electrical_specs='240V / 40A')
    db.session.add(appliance)
    db.session.commit()
    return appliance


@pytest.fixture
def plan(db, household):
    return plan_service.create_plan(household.id, 'Replace front door', summary='Old one leaks')


@pytest.fixture
def foreign_plan(db):
    other = Household(name='Other Home')
    db.session.add(other)
    db.session.commit()
    foreign = plan_service.create_plan(other.id, 'Their plan')
    plan_service.add_requirement(foreign, 'Theirs')
    plan_service.add_option(foreign, 'Their option')
    plan_service.add_decision(foreign, 'Their decision', 'Them')
    return foreign


@pytest.fixture
def full_plan(db, household, plan, stove, kitchen, paint_color, vendor):
    """A plan using every section of the detail page."""
    plan_service.update_plan(plan, body='## Why\n\n- Drafty\n- **Ugly**', budget='2500', target_date='2027-05-01',
                             links={'appliance': [stove.id], 'room': [kitchen.id], 'paint_color': [paint_color.id],
                                    'vendor': [vendor.id]})
    plan_service.add_requirement(plan, 'Fiberglass', category='aesthetic', notes='Paintable')
    option = plan_service.add_option(plan, 'Door A', price='1899', product_url='https://example.com/a',
                                     description='*Craftsman* style', status='chosen')
    plan_service.add_option(plan, 'Door B', status='rejected')
    plan_service.add_attachment_file(option, 'door-a.png', _png()[0].getvalue(), 'Door A in navy')
    plan_service.add_attachment_file(plan, 'inspo.png', _png()[0].getvalue(), 'Inspiration')
    plan_service.add_attachment_link(plan, 'https://example.com/guide', 'Buying guide', 'other')
    plan_service.add_decision(plan, 'Fiberglass over steel', 'Homeowner', rationale='No rust', option_id=option.id)
    quote = vendor_quote_service.create(vendor, quote_number='Q-1', amount=Decimal('2400'), status='accepted')
    plan_service.link(plan, 'quote', quote.id)
    plan_service.create_plan(household.id, 'Pick lockset', parent_id=plan.id)
    return plan


class TestMarkdownFilter:
    def test_renders_markdown_and_strips_unsafe_html(self):
        html = str(render_markdown(
            '**bold** [ok](https://example.com) [bad](javascript:alert(1))\n\n'
            '<script>alert(1)</script><img src=x onerror=alert(1)>'
        ))
        assert '<strong>bold</strong>' in html
        assert 'href="https://example.com"' in html and 'rel="noopener noreferrer nofollow"' in html
        assert 'javascript' not in html and '<script' not in html and '<img' not in html and 'alert' not in html

    def test_empty(self):
        assert render_markdown(None) == ''


class TestPlanList:
    def test_requires_login(self, client):
        assert client.get('/plans').status_code == 302

    def test_groups_and_filters(self, logged_in_client, db, household, kitchen, plan):
        urgent = plan_service.create_plan(household.id, 'Fix roof leak', priority='urgent', status='scoping',
                                          links={'room': [kitchen.id]})
        plan_service.create_plan(household.id, 'Old idea', status='shelved')
        html = logged_in_client.get('/plans').get_data(as_text=True)
        assert 'Replace front door' in html and 'Fix roof leak' in html and 'Old idea' in html
        assert html.index('Scoping') < html.index('Fix roof leak') < html.index('Shelved') < html.index('Old idea')
        filtered = logged_in_client.get(f'/plans?priority=urgent&room_id={kitchen.id}').get_data(as_text=True)
        assert urgent.title in filtered and plan.title not in filtered

    def test_bad_filter_is_ignored(self, logged_in_client, plan):
        assert plan.title in logged_in_client.get('/plans?priority=asap&room_id=x').get_data(as_text=True)

    def test_only_own_household(self, logged_in_client, foreign_plan):
        assert 'Their plan' not in logged_in_client.get('/plans').get_data(as_text=True)

    def test_empty_state(self, logged_in_client, household):
        assert 'No plans yet' in logged_in_client.get('/plans').get_data(as_text=True)


class TestCreateAndEdit:
    def test_new_form_prefills_parent(self, logged_in_client, plan):
        html = logged_in_client.get(f'/plans/new?parent_id={plan.id}').get_data(as_text=True)
        assert f'<option value="{plan.id}" selected>' in html

    def test_create(self, logged_in_client, db, household, kitchen, stove):
        resp = logged_in_client.post('/plans/new', data={
            'title': 'Replace the stove', 'summary': 'Gas to induction', 'status': 'scoping', 'priority': 'high',
            'target_date': '2027-03-01', 'budget': '3,000', 'room_ids': [str(kitchen.id)],
            'appliance_ids': [str(stove.id)], 'body': 'Notes',
        })
        plan = Plan.query.one()
        assert resp.status_code == 302 and resp.location.endswith(f'/plans/{plan.id}')
        assert plan.priority == PlanPriority.high and plan.budget == Decimal('3000.00')
        assert plan.rooms == [kitchen] and plan.appliances == [stove]

    def test_create_invalid_rerenders_with_values(self, logged_in_client, db, household):
        resp = logged_in_client.post('/plans/new', data={'title': 'Stove', 'budget': 'lots', 'summary': 'Keep me'})
        html = resp.get_data(as_text=True)
        assert resp.status_code == 400
        assert 'Budget must be a number' in html and 'Keep me' in html
        assert Plan.query.count() == 0

    def test_create_with_foreign_room_is_rejected(self, logged_in_client, db, household):
        other = Household(name='Other')
        db.session.add(other)
        db.session.commit()
        theirs = Room(household_id=other.id, name='Theirs')
        db.session.add(theirs)
        db.session.commit()
        resp = logged_in_client.post('/plans/new', data={'title': 'Sneaky', 'room_ids': [str(theirs.id)]})
        assert resp.status_code == 400 and Plan.query.count() == 0

    def test_edit_form_and_update_replaces_links(self, logged_in_client, db, household, plan, kitchen, stove):
        plan_service.link(plan, 'room', kitchen.id)
        html = logged_in_client.get(f'/plans/{plan.id}/edit').get_data(as_text=True)
        assert 'Replace front door' in html and f'<option value="{kitchen.id}" selected>' in html
        resp = logged_in_client.post(f'/plans/{plan.id}/edit', data={
            'title': 'Replace front door', 'summary': '', 'status': 'quoting', 'priority': 'low',
            'appliance_ids': [str(stove.id)],
        })
        assert resp.status_code == 302
        assert plan.status == PlanStatus.quoting and plan.summary is None
        assert plan.rooms == [] and plan.appliances == [stove]

    def test_edit_rejects_cycle(self, logged_in_client, db, household, plan):
        child = plan_service.create_plan(household.id, 'Child', parent_id=plan.id)
        resp = logged_in_client.post(f'/plans/{plan.id}/edit', data={'title': plan.title, 'parent_id': str(child.id)})
        assert resp.status_code == 400 and 'cannot be nested' in resp.get_data(as_text=True)
        assert plan.parent is None

    def test_edit_and_delete_other_households_plan_404(self, logged_in_client, foreign_plan):
        assert logged_in_client.get(f'/plans/{foreign_plan.id}/edit').status_code == 404
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/edit', data={'title': 'x'}).status_code == 404
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/delete').status_code == 404

    def test_delete(self, logged_in_client, db, plan):
        resp = logged_in_client.post(f'/plans/{plan.id}/delete')
        assert resp.status_code == 302 and Plan.query.count() == 0


class TestDetail:
    def test_renders_every_section(self, logged_in_client, full_plan):
        html = logged_in_client.get(f'/plans/{full_plan.id}').get_data(as_text=True)
        for expected in [
            'Replace front door', 'Old one leaks', '$2,500.00', 'Accepted quotes: <strong class="text-body">$2,400.00',
            'Electrical: 240V / 40A', '<h2>Why</h2>', '<strong>Ugly</strong>', 'Fiberglass', 'Paintable',
            'Door A', '<em>Craftsman</em>', 'Door A in navy', 'Inspiration', 'Buying guide',
            'Fiberglass over steel', 'No rust', 'ACME HVAC', 'Pick lockset', '# Plan #',
        ]:
            assert expected in html, expected

    def test_option_gallery_delete_links_point_at_that_option(self, logged_in_client, full_plan):
        option = full_plan.options[0]
        html = logged_in_client.get(f'/plans/{full_plan.id}').get_data(as_text=True)
        assert f'/plans/{full_plan.id}/options/{option.id}/attachments/' in html

    def test_agent_written_body_is_sanitized(self, logged_in_client, plan):
        plan_service.update_plan(plan, body='<script>alert("x")</script>[click](javascript:alert(1))')
        html = logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)
        overview = html[html.index('id="overview"'):html.index('id="requirements"')]
        assert '<script' not in overview and 'javascript:' not in overview

    def test_other_households_plan_404(self, logged_in_client, foreign_plan):
        assert logged_in_client.get(f'/plans/{foreign_plan.id}').status_code == 404
        assert logged_in_client.get('/plans/999').status_code == 404


class TestRequirementRoutes:
    def test_add_update_delete(self, logged_in_client, db, plan):
        resp = logged_in_client.post(f'/plans/{plan.id}/requirements',
                                     data={'text': '3 hinges', 'category': 'technical', 'importance': 'must'})
        assert resp.status_code == 302 and resp.location.endswith('#requirements')
        req = PlanRequirement.query.one()
        logged_in_client.post(f'/plans/{plan.id}/requirements/{req.id}',
                              data={'text': '3 ball-bearing hinges', 'category': 'technical',
                                    'importance': 'nice', 'notes': ''})
        assert req.text == '3 ball-bearing hinges' and req.importance == RequirementImportance.nice
        logged_in_client.post(f'/plans/{plan.id}/requirements/{req.id}/delete')
        assert PlanRequirement.query.count() == 0

    def test_invalid_is_flashed_not_saved(self, logged_in_client, db, plan):
        logged_in_client.post(f'/plans/{plan.id}/requirements', data={'text': ' ', 'category': 'technical'})
        assert PlanRequirement.query.count() == 0
        assert 'Requirement is required' in logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)

    def test_other_households_requirement_404(self, logged_in_client, plan, foreign_plan):
        theirs = foreign_plan.requirements[0]
        assert logged_in_client.post(f'/plans/{plan.id}/requirements/{theirs.id}', data={'text': 'x'}).status_code == 404
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/requirements', data={'text': 'x'}).status_code == 404
        assert logged_in_client.post(f'/plans/{plan.id}/requirements/{theirs.id}/delete').status_code == 404


class TestOptionRoutes:
    def test_add_update_choose_delete(self, logged_in_client, db, plan):
        resp = logged_in_client.post(f'/plans/{plan.id}/options',
                                     data={'name': 'Door A', 'price': '1,899', 'product_url': 'https://example.com'})
        option = PlanOption.query.one()
        assert resp.location.endswith(f'#option-{option.id}') and option.price == Decimal('1899.00')
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}',
                              data={'name': 'Door A2', 'price': '', 'product_url': '', 'description': 'd', 'notes': ''})
        assert option.name == 'Door A2' and option.price is None and option.description == 'd'
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}/status', data={'status': 'chosen'})
        assert option.status == OptionStatus.chosen
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}/delete')
        assert PlanOption.query.count() == 0

    def test_invalid_input(self, logged_in_client, db, plan):
        logged_in_client.post(f'/plans/{plan.id}/options', data={'name': 'Door', 'product_url': 'javascript:x'})
        assert PlanOption.query.count() == 0
        option = plan_service.add_option(plan, 'Door')
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}/status', data={'status': 'maybe'})
        assert option.status == OptionStatus.considering

    def test_other_households_option_404(self, logged_in_client, plan, foreign_plan):
        theirs = foreign_plan.options[0]
        for path in ['', '/status', '/delete', '/attachments']:
            assert logged_in_client.post(f'/plans/{plan.id}/options/{theirs.id}{path}',
                                         data={'name': 'x', 'status': 'chosen'}).status_code == 404
        assert theirs.status == OptionStatus.considering


class TestDecisionRoutes:
    def test_add_defaults_to_current_user_and_delete(self, logged_in_client, db, plan):
        option = plan_service.add_option(plan, 'Door A')
        logged_in_client.post(f'/plans/{plan.id}/decisions',
                              data={'summary': 'Going with A', 'rationale': 'Cheapest', 'option_id': str(option.id)})
        decision = PlanDecision.query.one()
        assert decision.decided_by == 'Homeowner' and decision.option is option
        logged_in_client.post(f'/plans/{plan.id}/decisions/{decision.id}/delete')
        assert PlanDecision.query.count() == 0

    def test_invalid_input(self, logged_in_client, db, plan):
        logged_in_client.post(f'/plans/{plan.id}/decisions', data={'summary': 'X', 'decided_on': 'tomorrow'})
        assert PlanDecision.query.count() == 0

    def test_other_households_decision_404(self, logged_in_client, plan, foreign_plan):
        theirs = foreign_plan.decisions[0]
        assert logged_in_client.post(f'/plans/{plan.id}/decisions/{theirs.id}/delete').status_code == 404
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/decisions', data={'summary': 'x'}).status_code == 404


class TestAttachmentRoutes:
    def test_upload_image_and_add_link_then_remove(self, logged_in_client, db, plan):
        stream, name = _png()
        resp = logged_in_client.post(f'/plans/{plan.id}/attachments',
                                     data={'file': (stream, name), 'caption': 'Door idea', 'doc_type': 'concept'},
                                     content_type='multipart/form-data')
        assert resp.location.endswith('#attachments')
        logged_in_client.post(f'/plans/{plan.id}/attachments',
                              data={'external_url': 'https://example.com/door', 'caption': 'Store page'})
        docs = plan_service.attachments_of(plan)
        assert {d.caption for d in docs} == {'Door idea', 'Store page'}
        image = next(d for d in docs if d.file_path)
        assert image.content_type == 'image/png'
        logged_in_client.post(f'/plans/{plan.id}/attachments/{image.id}/delete')
        assert [d.caption for d in plan_service.attachments_of(plan)] == ['Store page']

    def test_option_attachment(self, logged_in_client, db, plan):
        option = plan_service.add_option(plan, 'Door A')
        stream, name = _png()
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}/attachments',
                              data={'file': (stream, name), 'caption': 'A'}, content_type='multipart/form-data')
        [doc] = plan_service.attachments_of(option)
        logged_in_client.post(f'/plans/{plan.id}/options/{option.id}/attachments/{doc.id}/delete')
        assert plan_service.attachments_of(option) == []

    @pytest.mark.parametrize('data, message', [
        ({}, 'Choose a file'),
        ({'external_url': 'ftp://example.com/x'}, 'http'),
        ({'file': (io.BytesIO(b'not an image'), 'door.png')}, 'not a readable image'),
        ({'file': (io.BytesIO(b'MZ'), 'door.exe')}, 'files are allowed'),
    ])
    def test_rejects_bad_input(self, logged_in_client, db, plan, data, message):
        logged_in_client.post(f'/plans/{plan.id}/attachments', data=data, content_type='multipart/form-data')
        assert Document.query.count() == 0
        assert message in logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)

    def test_cannot_remove_document_attached_elsewhere(self, logged_in_client, db, household, plan, paint_color):
        other_plan = plan_service.create_plan(household.id, 'Other')
        doc = plan_service.add_attachment_link(other_plan, 'https://example.com', 'Elsewhere')
        logged_in_client.post(f'/plans/{plan.id}/attachments/{doc.id}/delete')
        assert plan_service.attachments_of(other_plan) == [doc]

    def test_other_households_plan_404(self, logged_in_client, foreign_plan):
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/attachments',
                                     data={'external_url': 'https://example.com'}).status_code == 404


def test_nav_has_plans_link(logged_in_client, household):
    assert 'href="/plans">Plans</a>' in logged_in_client.get('/plans').get_data(as_text=True)
