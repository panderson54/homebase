import io
from datetime import date, datetime
from decimal import Decimal

import pytest
from PIL import Image

from app import document_service, plan_service, project_service, vendor_quote_service
from app.models import (
    Appliance, Document, Household, OptionStatus, Plan, PlanDecision, PlanOption,
    PlanPriority, PlanRequirement, PlanStatus, RequirementCategory, RequirementImportance, Room,
    Vendor, VendorQuote, Zone,
)
from app.plan_service import PlanError


def _png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), color='blue').save(buf, format='PNG')
    return buf.getvalue()


@pytest.fixture
def room(db, household):
    r = Room(household_id=household.id, name='Living room')
    db.session.add(r)
    db.session.commit()
    return r


@pytest.fixture
def range_appliance(db, household):
    a = Appliance(household_id=household.id, name='Range', category='range', make='GE',
                  dimensions='30" W', electrical_specs='240V / 40A')
    db.session.add(a)
    db.session.commit()
    return a


@pytest.fixture
def other_household(db):
    h = Household(name='Other Home')
    db.session.add(h)
    db.session.commit()
    return h


@pytest.fixture
def plan(db, household):
    return plan_service.create_plan(household.id, 'Replace front door')


@pytest.fixture
def quote(db, vendor):
    return vendor_quote_service.create(vendor, quote_number='Q-1', amount=Decimal('2400'))


class TestCreatePlan:
    def test_defaults(self, plan):
        assert plan.status == PlanStatus.idea
        assert plan.priority == PlanPriority.medium
        assert plan.parent is None

    def test_accepts_form_strings_and_links(self, db, household, room, range_appliance, paint_color, vendor, quote):
        plan = plan_service.create_plan(
            household.id, '  New range  ', summary='Gas to induction', status='scoping', priority='urgent',
            target_date='2027-03-01', budget='$2,500.50',
            links={'room': [room.id], 'appliance': [range_appliance.id], 'paint_color': [paint_color.id],
                   'vendor': [vendor.id], 'quote': [quote.id]},
        )
        assert plan.title == 'New range'
        assert plan.status == PlanStatus.scoping
        assert plan.priority == PlanPriority.urgent
        assert plan.target_date == date(2027, 3, 1)
        assert plan.budget == Decimal('2500.50')
        assert plan.rooms == [room] and plan.appliances == [range_appliance]
        assert plan.paint_colors == [paint_color] and plan.vendors == [vendor]
        assert plan.quotes == [quote]
        assert range_appliance.plans == [plan]

    @pytest.mark.parametrize('fields, message', [
        ({'title': ' '}, 'Title is required'),
        ({'title': 'x' * 201}, 'Title must be 200'),
        ({'status': 'someday'}, 'Status must be one of'),
        ({'priority': 'critical'}, 'Priority must be one of'),
        ({'target_date': '03/01/2027'}, 'YYYY-MM-DD'),
        ({'budget': 'lots'}, 'Budget must be a number'),
        ({'budget': '-5'}, 'Budget must be between'),
        ({'colour': 'red'}, 'Unknown field'),
    ])
    def test_rejects_bad_fields(self, db, household, fields, message):
        with pytest.raises(PlanError, match=message):
            plan_service.create_plan(household.id, **{'title': 'Plan', **fields})
        assert Plan.query.count() == 0

    def test_rejects_link_from_another_household_and_saves_nothing(self, db, household, other_household):
        foreign_room = Room(household_id=other_household.id, name='Their room')
        db.session.add(foreign_room)
        db.session.commit()
        with pytest.raises(PlanError, match=f'No room {foreign_room.id} in this household'):
            plan_service.create_plan(household.id, 'Plan', links={'room': [foreign_room.id]})
        db.session.commit()
        assert Plan.query.count() == 0

    def test_rejects_unknown_link_type(self, db, household):
        with pytest.raises(PlanError, match='Link type must be one of'):
            plan_service.create_plan(household.id, 'Plan', links={'garage': [1]})

    def test_bad_parent_saves_nothing(self, db, household, plan, other_household):
        foreign = plan_service.create_plan(other_household.id, 'Theirs')
        with pytest.raises(PlanError, match=f'No plan {foreign.id} in this household'):
            plan_service.create_plan(household.id, 'Sub', parent_id=foreign.id)
        db.session.commit()
        assert Plan.query.filter_by(household_id=household.id).count() == 1


class TestUpdatePlan:
    def test_sets_only_given_fields(self, plan):
        plan_service.update_plan(plan, priority='high', budget=None)
        assert plan.priority == PlanPriority.high
        assert plan.title == 'Replace front door'

    def test_body_append(self, plan):
        plan_service.update_plan(plan, body_append='First note.')
        plan_service.update_plan(plan, body_append='  Second note.  ')
        assert plan.body == 'First note.\n\nSecond note.'

    def test_bad_field_changes_nothing(self, plan):
        with pytest.raises(PlanError):
            plan_service.update_plan(plan, priority='high', status='bogus')
        assert plan.priority == PlanPriority.medium

    def test_parent_and_detach(self, db, household, plan):
        child = plan_service.create_plan(household.id, 'Pick lockset', parent_id=plan.id)
        assert plan.children == [child]
        plan_service.update_plan(child, parent_id=None)
        assert child.parent is None

    def test_rejects_cycles(self, db, household, plan):
        child = plan_service.create_plan(household.id, 'Child', parent_id=plan.id)
        grandchild = plan_service.create_plan(household.id, 'Grandchild', parent_id=child.id)
        with pytest.raises(PlanError, match='cannot be nested'):
            plan_service.update_plan(plan, parent_id=grandchild.id)
        with pytest.raises(PlanError, match='cannot be nested'):
            plan_service.update_plan(plan, parent_id=plan.id)
        assert plan.parent is None


class TestListPlans:
    def test_orders_by_priority_then_target_date(self, db, household):
        low = plan_service.create_plan(household.id, 'Low', priority='low')
        later = plan_service.create_plan(household.id, 'Later', priority='high', target_date='2027-09-01')
        sooner = plan_service.create_plan(household.id, 'Sooner', priority='high', target_date='2027-02-01')
        undated = plan_service.create_plan(household.id, 'Undated', priority='high')
        urgent = plan_service.create_plan(household.id, 'Urgent', priority='urgent')
        assert plan_service.list_plans(household.id) == [urgent, sooner, later, undated, low]

    def test_filters_and_household_scope(self, db, household, other_household, room, range_appliance):
        in_room = plan_service.create_plan(household.id, 'Theater', status='scoping', links={'room': [room.id]})
        stove = plan_service.create_plan(household.id, 'Stove', links={'appliance': [range_appliance.id]})
        plan_service.create_plan(other_household.id, 'Not ours')
        assert plan_service.list_plans(household.id, room_id=room.id) == [in_room]
        assert plan_service.list_plans(household.id, appliance_id=range_appliance.id) == [stove]
        assert plan_service.list_plans(household.id, status='scoping') == [in_room]
        assert len(plan_service.list_plans(household.id)) == 2


class TestLinks:
    def test_link_is_idempotent_and_unlink_removes(self, plan, room):
        plan_service.link(plan, 'room', room.id)
        plan_service.link(plan, 'room', room.id)
        assert plan.rooms == [room]
        plan_service.unlink(plan, 'room', room.id)
        assert plan.rooms == []

    def test_link_rejects_foreign_zone(self, db, plan, other_household):
        zone = Zone(household_id=other_household.id, name='Their roof')
        db.session.add(zone)
        db.session.commit()
        with pytest.raises(PlanError, match='No zone'):
            plan_service.link(plan, 'zone', zone.id)

    def test_quote_belongs_to_one_plan(self, db, household, plan, quote):
        plan_service.link(plan, 'quote', quote.id)
        other = plan_service.create_plan(household.id, 'Other')
        with pytest.raises(PlanError, match='already belongs to plan'):
            plan_service.link(other, 'quote', quote.id)
        plan_service.unlink(plan, 'quote', quote.id)
        assert quote.plan is None

    def test_quote_from_another_household_is_rejected(self, db, plan, other_household):
        foreign_vendor = Vendor(household_id=other_household.id, name='Theirs', vendor_type='other')
        db.session.add(foreign_vendor)
        db.session.commit()
        foreign_quote = vendor_quote_service.create(foreign_vendor, quote_number='F-1')
        with pytest.raises(PlanError, match='No quote'):
            plan_service.link(plan, 'quote', foreign_quote.id)

    def test_deleting_a_linked_appliance_drops_only_the_link(self, db, plan, range_appliance):
        plan_service.link(plan, 'appliance', range_appliance.id)
        db.session.delete(range_appliance)
        db.session.commit()
        assert plan.appliances == []


class TestStatusSyncFromQuote:
    def test_accepting_moves_plan_to_ready_then_project_moves_it_on(self, plan, quote):
        plan_service.link(plan, 'quote', quote.id)
        vendor_quote_service.accept(quote)
        assert plan.status == PlanStatus.ready
        project_service.set_dates(quote, {'accepted_on': date(2027, 1, 2), 'started_on': date(2027, 1, 9)})
        assert plan.status == PlanStatus.in_progress
        project_service.advance(quote)  # In progress -> Done
        assert plan.status == PlanStatus.done

    def test_linking_an_already_accepted_quote_syncs(self, db, vendor, plan):
        accepted = vendor_quote_service.create(vendor, quote_number='A-1', status='accepted')
        plan_service.link(plan, 'quote', accepted.id)
        assert plan.status == PlanStatus.ready

    def test_never_moves_backward_or_out_of_shelved(self, db, household, quote):
        done = plan_service.create_plan(household.id, 'Done already', status='done', links={'quote': [quote.id]})
        vendor_quote_service.accept(quote)
        assert done.status == PlanStatus.done

        shelved = plan_service.create_plan(household.id, 'Shelved', status='shelved')
        second = vendor_quote_service.create(quote.vendor, quote_number='Q-2', status='accepted')
        plan_service.link(shelved, 'quote', second.id)
        assert shelved.status == PlanStatus.shelved


class TestRequirements:
    def test_add_update_delete(self, db, plan):
        first = plan_service.add_requirement(plan, 'Fiberglass, not steel', category='aesthetic')
        second = plan_service.add_requirement(plan, 'Smart lock compatible', category='functional',
                                              importance='nice')
        assert (first.sort_order, second.sort_order) == (0, 1)
        assert first.importance == RequirementImportance.must
        plan_service.update_requirement(first, text='3 ball-bearing hinges', category='technical')
        assert first.category == RequirementCategory.technical
        plan_service.delete_requirement(second)
        assert plan.requirements == [first]

    def test_invalid_requirement_is_not_saved(self, db, plan):
        with pytest.raises(PlanError, match='Category must be one of'):
            plan_service.add_requirement(plan, 'Thing', category='vibes')
        db.session.commit()
        assert PlanRequirement.query.count() == 0


class TestOptions:
    def test_choosing_one_returns_previous_choice_to_considering(self, plan):
        a = plan_service.add_option(plan, 'Door A', price='1899.00', product_url='https://example.com/a')
        b = plan_service.add_option(plan, 'Door B', status='chosen')
        c = plan_service.add_option(plan, 'Door C', status='rejected')
        plan_service.choose_option(a)
        assert (a.status, b.status, c.status) == (OptionStatus.chosen, OptionStatus.considering, OptionStatus.rejected)
        assert plan.chosen_option is a

    @pytest.mark.parametrize('url', ['javascript:alert(1)', 'data:text/html,hi', 'example.com/door', 'https://'])
    def test_rejects_non_web_links(self, db, plan, url):
        with pytest.raises(PlanError, match='http'):
            plan_service.add_option(plan, 'Door', product_url=url)
        db.session.commit()
        assert PlanOption.query.count() == 0

    def test_bad_status_changes_nothing(self, plan):
        option = plan_service.add_option(plan, 'Door A')
        with pytest.raises(PlanError, match='Option status'):
            plan_service.update_option(option, name='Renamed', status='maybe')
        assert option.name == 'Door A'

    def test_delete_keeps_decisions_and_removes_attachments(self, app, db, household, plan):
        option = plan_service.add_option(plan, 'Door A')
        decision = plan_service.add_decision(plan, 'Going with A', 'Homeowner', option_id=option.id)
        document = document_service.save_bytes_and_link(
            household.id, 'plan_option', option.id, 'concept', 'door-a.png', _png_bytes(),
        )
        plan_service.delete_option(option)
        assert decision.option is None
        assert db.session.get(PlanDecision, decision.id) is not None
        assert db.session.get(Document, document.id) is None


class TestDecisions:
    def test_defaults_to_today(self, plan):
        decision = plan_service.add_decision(plan, 'Fiberglass over steel', 'Claude', rationale='No rust')
        assert decision.decided_on == date.today()
        assert plan.decisions == [decision]

    def test_rejects_option_from_another_plan(self, db, household, plan):
        other = plan_service.create_plan(household.id, 'Other')
        foreign_option = plan_service.add_option(other, 'Elsewhere')
        with pytest.raises(PlanError, match='not part of this plan'):
            plan_service.add_decision(plan, 'Pick it', 'Claude', option_id=foreign_option.id)
        db.session.commit()
        assert PlanDecision.query.count() == 0

    def test_requires_who_decided(self, plan):
        with pytest.raises(PlanError, match='Decided by is required'):
            plan_service.add_decision(plan, 'Pick it', '')


class TestDeletePlan:
    def test_cascades_children_rows_but_keeps_links_quotes_and_sub_plans(
        self, db, household, plan, quote, room,
    ):
        plan_service.link(plan, 'quote', quote.id)
        plan_service.link(plan, 'room', room.id)
        plan_service.add_requirement(plan, 'Req')
        option = plan_service.add_option(plan, 'Opt')
        plan_service.add_decision(plan, 'Dec', 'Me', option_id=option.id)
        sub = plan_service.create_plan(household.id, 'Sub', parent_id=plan.id)
        document = document_service.save_bytes_and_link(
            household.id, 'plan', plan.id, 'concept', 'door.png', _png_bytes(),
        )

        plan_service.delete_plan(plan)

        assert Plan.query.all() == [sub] and sub.parent is None
        assert db.session.get(VendorQuote, quote.id).plan is None
        assert db.session.get(Room, room.id) is not None
        assert PlanRequirement.query.count() == PlanOption.query.count() == PlanDecision.query.count() == 0
        assert db.session.get(Document, document.id) is None


class TestUpdatedAt:
    def test_child_changes_count_as_activity_but_failed_ones_do_not(self, db, plan):
        stale = datetime(2020, 1, 1)
        plan.updated_at = stale
        db.session.commit()
        with pytest.raises(ValueError):
            plan_service.add_attachment_file(plan, 'door.png', b'not an image')
        db.session.commit()
        assert plan.updated_at == stale
        plan_service.add_requirement(plan, 'Fiberglass')
        assert plan.updated_at > stale


class TestBulkLinkReplacement:
    def test_replaces_given_types_only(self, db, plan, room, range_appliance):
        plan_service.link(plan, 'room', room.id)
        plan_service.update_plan(plan, links={'appliance': [range_appliance.id]})
        assert plan.rooms == [room] and plan.appliances == [range_appliance]
        plan_service.update_plan(plan, links={'room': []})
        assert plan.rooms == []

    def test_quotes_cannot_be_bulk_replaced(self, plan):
        with pytest.raises(PlanError, match='replaced in bulk'):
            plan_service.update_plan(plan, links={'quote': []})
