"""Plans woven into the rest of the app: quotes, appliance/zone/room pages, the context export."""
from decimal import Decimal

import pytest

from app import context_export_service, plan_service, vendor_quote_service
from app.models import Appliance, Household, PlanStatus, Room, Vendor, Zone
from app.vendor_quote_service import QuoteValidationError


@pytest.fixture
def plan(db, household):
    return plan_service.create_plan(household.id, 'Replace front door')


@pytest.fixture
def quote(db, vendor):
    return vendor_quote_service.create(vendor, quote_number='Q-1', description='Install door', amount=Decimal('3250'))


@pytest.fixture
def foreign_plan(db):
    other = Household(name='Other Home')
    db.session.add(other)
    db.session.commit()
    return plan_service.create_plan(other.id, 'Their plan')


class TestQuoteServicePlan:
    def test_accepting_while_moving_advances_only_the_new_plan(self, db, household, quote):
        old = plan_service.create_plan(household.id, 'Old', links={'quote': [quote.id]})
        new = plan_service.create_plan(household.id, 'New')
        vendor_quote_service.update(quote, quote_number='Q-1', status='accepted', plan=new)
        assert quote.plan is new
        assert (old.status, new.status) == (PlanStatus.idea, PlanStatus.ready)

    def test_omitted_plan_is_unchanged_and_none_detaches(self, db, plan, quote):
        plan_service.link(plan, 'quote', quote.id)
        vendor_quote_service.update(quote, quote_number='Q-1')
        assert quote.plan is plan
        vendor_quote_service.update(quote, quote_number='Q-1', plan=None)
        assert quote.plan is None

    def test_rejects_plan_from_another_household(self, db, vendor, foreign_plan):
        with pytest.raises(QuoteValidationError, match='plan is not in this household'):
            vendor_quote_service.create(vendor, quote_number='Q-2', plan=foreign_plan)


class TestQuoteFormPlanPicker:
    def _edit(self, client, quote, **data):
        return client.post(f'/vendors/{quote.vendor_id}/quotes/{quote.id}/edit',
                           data={'quote_number': 'Q-1', 'status': 'pending', **data})

    def test_form_lists_plans_and_sets_plan(self, logged_in_client, plan, quote):
        html = logged_in_client.get(f'/vendors/{quote.vendor_id}/quotes/{quote.id}/edit').get_data(as_text=True)
        assert f'<option value="{plan.id}" >Replace front door</option>' in html
        assert self._edit(logged_in_client, quote, plan_id=str(plan.id)).status_code == 302
        assert quote.plan is plan
        self._edit(logged_in_client, quote, plan_id='')
        assert quote.plan is None

    def test_foreign_plan_is_rejected(self, logged_in_client, quote, foreign_plan):
        self._edit(logged_in_client, quote, plan_id=str(foreign_plan.id), quote_number='CHANGED')
        assert quote.plan is None and quote.quote_number == 'Q-1'

    def test_create_form_without_plan_field_leaves_no_plan(self, logged_in_client, vendor):
        logged_in_client.post(f'/vendors/{vendor.id}/quotes', data={'quote_number': 'Q-9'})
        assert vendor.quotes[0].plan is None


class TestPlanQuoteRoutes:
    def test_attach_offers_only_free_quotes_then_detach(self, logged_in_client, db, household, plan, quote, vendor):
        taken = vendor_quote_service.create(vendor, quote_number='TAKEN')
        plan_service.create_plan(household.id, 'Other', links={'quote': [taken.id]})
        html = logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)
        assert f'<option value="{quote.id}">' in html and f'<option value="{taken.id}">' not in html

        resp = logged_in_client.post(f'/plans/{plan.id}/quotes', data={'quote_id': str(quote.id)})
        assert resp.location.endswith('#quotes') and quote.plan is plan
        assert 'Install door' in logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)

        logged_in_client.post(f'/plans/{plan.id}/quotes/{quote.id}/detach')
        assert quote.plan is None

    def test_attach_shows_project_stage(self, logged_in_client, plan, quote):
        plan_service.link(plan, 'quote', quote.id)
        vendor_quote_service.accept(quote)
        assert 'Project: Accepted' in logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)

    @pytest.mark.parametrize('data, message', [({}, 'Choose a quote'), ({'quote_id': '999'}, 'No quote 999')])
    def test_attach_invalid(self, logged_in_client, plan, data, message):
        logged_in_client.post(f'/plans/{plan.id}/quotes', data=data)
        assert message in logged_in_client.get(f'/plans/{plan.id}').get_data(as_text=True)

    def test_attach_quote_already_on_another_plan(self, logged_in_client, db, household, plan, quote):
        other = plan_service.create_plan(household.id, 'Other', links={'quote': [quote.id]})
        logged_in_client.post(f'/plans/{plan.id}/quotes', data={'quote_id': str(quote.id)})
        assert quote.plan is other

    def test_404s(self, logged_in_client, db, household, plan, quote, foreign_plan):
        assert logged_in_client.post(f'/plans/{foreign_plan.id}/quotes', data={'quote_id': str(quote.id)}).status_code == 404
        # A quote that isn't on this plan can't be detached through it.
        other = plan_service.create_plan(household.id, 'Other', links={'quote': [quote.id]})
        assert logged_in_client.post(f'/plans/{plan.id}/quotes/{quote.id}/detach').status_code == 404
        assert quote.plan is other


class TestRelatedPlanPanels:
    def test_appliance_page_lists_its_plans_and_prefills_new_plan(self, logged_in_client, db, household, plan):
        stove = Appliance(household_id=household.id, name='Range', category='range')
        db.session.add(stove)
        db.session.commit()
        plan_service.link(plan, 'appliance', stove.id)
        html = logged_in_client.get(f'/appliances/{stove.id}').get_data(as_text=True)
        assert 'Replace front door' in html and f'/plans/new?appliance_id={stove.id}' in html
        form = logged_in_client.get(f'/plans/new?appliance_id={stove.id}').get_data(as_text=True)
        assert f'<option value="{stove.id}" selected>' in form

    def test_zone_page_empty_state(self, logged_in_client, db, household):
        zone = Zone(household_id=household.id, name='Roof')
        db.session.add(zone)
        db.session.commit()
        html = logged_in_client.get(f'/zones/{zone.id}').get_data(as_text=True)
        assert 'No plans involve this yet' in html and f'/plans/new?zone_id={zone.id}' in html

    def test_rooms_tab_links_to_filtered_plans(self, logged_in_client, db, household, plan):
        room = Room(household_id=household.id, name='Entry')
        db.session.add(room)
        db.session.commit()
        plan_service.link(plan, 'room', room.id)
        html = logged_in_client.get('/home?tab=rooms').get_data(as_text=True)
        assert f'/plans?room_id={room.id}' in html and '1 plan<' in html


class TestContextExport:
    def test_open_plans_in_full_closed_ones_listed(self, db, household, plan):
        plan_service.add_requirement(plan, 'Fiberglass')
        plan_service.create_plan(household.id, 'Heated driveway', status='shelved', summary='Too pricey')
        markdown = context_export_service.build_context_markdown(household)
        section = markdown[markdown.index('## Plans (proposed projects)'):]
        assert f'### Plan #{plan.id}: Replace front door' in section
        assert '- [Must have] (Other) Fiberglass' in section
        assert '- Heated driveway (Shelved): Too pricey' in section
        assert 'Plan #' not in section[section.index('### Done and shelved'):]

    def test_no_plans_no_section(self, db, household):
        assert '## Plans' not in context_export_service.build_context_markdown(household)
