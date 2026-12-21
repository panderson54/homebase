import io
from decimal import Decimal

from PIL import Image

from app import document_service, plan_serializer, plan_service, vendor_quote_service
from app.models import Appliance, Room


def _png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (4, 4), color='red').save(buf, format='PNG')
    return buf.getvalue()


def _stove_plan(db, household, vendor):
    appliance = Appliance(household_id=household.id, name='Range', category='range',
                          dimensions='30" W x 36" H', electrical_specs='240V / 40A')
    room = Room(household_id=household.id, name='Kitchen')
    db.session.add_all([appliance, room])
    db.session.commit()
    quote = vendor_quote_service.create(vendor, quote_number='Q-7', description='Install induction range',
                                        amount=Decimal('350'), status='accepted')
    plan = plan_service.create_plan(
        household.id, 'Replace the stove', summary='Gas to induction', priority='high', budget='3000',
        body='Old range is 15 years old.',
        links={'appliance': [appliance.id], 'room': [room.id], 'quote': [quote.id]},
    )
    plan_service.add_requirement(plan, 'Fits a 30" opening', category='technical')
    option = plan_service.add_option(plan, 'Bosch 800', price='2799', product_url='https://example.com/bosch',
                                     status='chosen')
    document_service.save_and_link(household.id, 'plan_option', option.id, 'other',
                                   external_url='https://example.com/spec.pdf', caption='Spec sheet')
    plan_service.add_decision(plan, 'Induction, not gas', 'Claude', rationale='Cleaner air', option_id=option.id)
    plan_service.create_plan(household.id, 'Pick cookware', parent_id=plan.id)
    return plan


class TestToDict:
    def test_includes_linked_specs_options_and_quote_stage(self, db, household, vendor):
        data = plan_serializer.to_dict(_stove_plan(db, household, vendor))
        assert data['status'] == 'ready'  # synced from the accepted quote
        assert data['budget'] == 3000.0
        assert data['appliances'][0]['specs'] == {'Dimensions (H x W x D)': '30" W x 36" H', 'Electrical': '240V / 40A'}
        assert data['quotes'][0]['project_stage'] == 'Accepted'
        assert data['options'][0]['status'] == 'chosen'
        assert data['options'][0]['attachments'][0]['caption'] == 'Spec sheet'
        assert data['decisions'][0]['option_id'] == data['options'][0]['id']
        assert [p['title'] for p in data['sub_plans']] == ['Pick cookware']
        assert data['attachments'] == []

    def test_plan_attachment_is_listed(self, db, household):
        plan = plan_service.create_plan(household.id, 'Front door')
        document_service.save_bytes_and_link(household.id, 'plan', plan.id, 'concept', 'door.png', _png_bytes(),
                                             caption='Black craftsman door')
        [attachment] = plan_serializer.to_dict(plan)['attachments']
        assert attachment['doc_type'] == 'concept'
        assert attachment['caption'] == 'Black craftsman door'


class TestToMarkdown:
    def test_renders_every_section(self, db, household, vendor):
        markdown = plan_serializer.to_markdown(_stove_plan(db, household, vendor))
        assert markdown.startswith('# Plan #')
        for expected in [
            '**Priority:** High', '**Budget:** $3,000.00', 'Gas to induction',
            '- Appliance: Range (', 'Electrical: 240V / 40A', '## Overview',
            "- [Must have] (Technical) Fits a 30\" opening", '### Bosch 800 (Chosen)', 'Price: $2,799.00',
            '- Spec sheet — https://example.com/spec.pdf (other)',
            '(project: Accepted)', ': Induction, not gas — Cleaner air (Claude)', 'Pick cookware',
        ]:
            assert expected in markdown

    def test_minimal_plan_and_heading_level(self, db, household):
        plan = plan_service.create_plan(household.id, 'Paint the hall')
        markdown = plan_serializer.to_markdown(plan, heading_level=3)
        assert markdown.startswith('### Plan #')
        assert '## Requirements' not in markdown
