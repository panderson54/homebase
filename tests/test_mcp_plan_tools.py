import base64
import io
from decimal import Decimal

import pytest
from PIL import Image as PILImage

from app import mcp_server, plan_service, vendor_quote_service
from app.models import Appliance, Household, OptionStatus, Plan, Room


def _png_base64(size=(4, 4)):
    buf = io.BytesIO()
    PILImage.new('RGB', size, color='navy').save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode()


@pytest.fixture
def stove(db, household):
    a = Appliance(household_id=household.id, name='Range', category='range', make='GE',
                  dimensions='30" W', electrical_specs='240V / 40A')
    db.session.add(a)
    db.session.commit()
    return a


@pytest.fixture
def kitchen(db, household):
    r = Room(household_id=household.id, name='Kitchen', floor='Main')
    db.session.add(r)
    db.session.commit()
    return r


@pytest.fixture
def plan_id(db, household):
    return mcp_server.create_plan(title='Replace front door')['id']


@pytest.fixture
def other_household(db):
    h = Household(name='Other Home')
    db.session.add(h)
    db.session.commit()
    return h


class TestLookups:
    def test_list_rooms_and_paint_colors(self, db, household, kitchen, paint_color):
        assert mcp_server.list_rooms() == [{'id': kitchen.id, 'name': 'Kitchen', 'floor': 'Main'}]
        assert mcp_server.list_paint_colors()[0]['id'] == paint_color.id

    def test_list_quotes_filters(self, db, household, vendor, plan_id):
        on_plan = vendor_quote_service.create(vendor, quote_number='Q-1', amount=Decimal('100'))
        free = vendor_quote_service.create(vendor, quote_number='Q-2')
        mcp_server.link_to_plan(plan_id, 'quote', on_plan.id)
        assert {q['id'] for q in mcp_server.list_quotes()} == {on_plan.id, free.id}
        assert [q['id'] for q in mcp_server.list_quotes(without_plan=True)] == [free.id]
        assert mcp_server.list_quotes(vendor_id=vendor.id + 1) == []

    def test_get_appliance_specs(self, db, household, stove):
        result = mcp_server.get_appliance(stove.id)
        assert result['specs'] == {'Dimensions (H x W x D)': '30" W', 'Electrical': '240V / 40A'}
        assert result['plan_ids'] == []

    def test_get_appliance_is_household_scoped(self, db, household, other_household):
        theirs = Appliance(household_id=other_household.id, name='Their range', category='range')
        db.session.add(theirs)
        db.session.commit()
        with pytest.raises(ValueError, match=f'No appliance {theirs.id}'):
            mcp_server.get_appliance(theirs.id)

    def test_instructions_list_allowed_values(self):
        text = mcp_server.plan_instructions()
        assert 'in_progress' in text and 'urgent' in text and 'considering' in text


class TestPlans:
    def test_create_with_links_and_get_in_full(self, db, household, stove, kitchen):
        created = mcp_server.create_plan(
            title='Replace the stove', summary='Gas to induction', priority='high', budget=2500.5,
            target_date='2027-04-01', appliance_ids=[stove.id], room_ids=[kitchen.id],
        )
        plan = mcp_server.get_plan(created['id'])
        assert plan['budget'] == 2500.5
        assert plan['appliances'][0]['specs']['Electrical'] == '240V / 40A'
        assert plan['rooms'][0]['name'] == 'Kitchen'
        assert plan['markdown'].startswith(f'# Plan #{created["id"]}: Replace the stove')

    def test_create_rejects_foreign_ids_and_saves_nothing(self, db, household, other_household):
        theirs = Room(household_id=other_household.id, name='Their room')
        db.session.add(theirs)
        db.session.commit()
        with pytest.raises(ValueError, match='No room'):
            mcp_server.create_plan(title='Plan', room_ids=[theirs.id])
        assert Plan.query.count() == 0

    def test_get_unknown_plan(self, db, household, other_household):
        theirs = plan_service.create_plan(other_household.id, 'Theirs')
        with pytest.raises(ValueError, match=f'No plan {theirs.id} in this household'):
            mcp_server.get_plan(theirs.id)

    def test_list_plans_filters(self, db, household, stove, plan_id):
        stove_plan = mcp_server.create_plan(title='Stove', priority='urgent', appliance_ids=[stove.id])
        assert [p['id'] for p in mcp_server.list_plans()] == [stove_plan['id'], plan_id]
        assert [p['id'] for p in mcp_server.list_plans(appliance_id=stove.id)] == [stove_plan['id']]
        with pytest.raises(ValueError, match='Priority must be one of'):
            mcp_server.list_plans(priority='asap')

    def test_update_changes_only_given_fields_and_appends_body(self, db, plan_id):
        mcp_server.update_plan(plan_id, body='Background.', budget=1800)
        result = mcp_server.update_plan(plan_id, status='scoping', body_append='Research: fiberglass lasts.')
        plan = mcp_server.get_plan(plan_id)
        assert result['status'] == 'scoping'
        assert plan['budget'] == 1800.0
        assert plan['body'] == 'Background.\n\nResearch: fiberglass lasts.'

    def test_update_clear_and_parent(self, db, household, plan_id):
        child = mcp_server.create_plan(title='Pick lockset', parent_id=plan_id, budget=300)
        assert mcp_server.update_plan(child['id'], title='Pick smart lock')['parent_id'] == plan_id
        cleared = mcp_server.update_plan(child['id'], clear=['parent_id', 'budget'])
        assert cleared['parent_id'] is None and cleared['budget'] is None

    def test_update_rejects_uncleareable_field(self, db, plan_id):
        with pytest.raises(ValueError, match='clear can only name'):
            mcp_server.update_plan(plan_id, clear=['title'])

    def test_link_and_unlink(self, db, household, kitchen, plan_id):
        mcp_server.link_to_plan(plan_id, 'room', kitchen.id)
        assert mcp_server.get_plan(plan_id)['rooms'][0]['id'] == kitchen.id
        mcp_server.unlink_from_plan(plan_id, 'room', kitchen.id)
        assert mcp_server.get_plan(plan_id)['rooms'] == []
        with pytest.raises(ValueError, match='Link type must be one of'):
            mcp_server.link_to_plan(plan_id, 'garage', 1)

    def test_linking_accepted_quote_moves_plan_to_ready(self, db, vendor, plan_id):
        quote = vendor_quote_service.create(vendor, quote_number='Q-9', status='accepted')
        assert mcp_server.link_to_plan(plan_id, 'quote', quote.id)['status'] == 'ready'

    def test_plans_cannot_be_deleted_over_mcp(self):
        assert not hasattr(mcp_server, 'delete_plan')


class TestRequirementsOptionsDecisions:
    def test_requirement_lifecycle(self, db, plan_id):
        req = mcp_server.add_requirement(plan_id, '3 ball-bearing hinges', category='technical',
                                         notes='Heavy door')
        updated = mcp_server.update_requirement(req['id'], importance='nice', clear=['notes'])
        assert (updated['importance'], updated['notes'], updated['text']) == ('nice', None, '3 ball-bearing hinges')
        assert mcp_server.delete_requirement(req['id']) == f'Deleted requirement {req["id"]}.'
        with pytest.raises(ValueError, match=f'No requirement {req["id"]}'):
            mcp_server.update_requirement(req['id'], text='gone')

    def test_requirement_bad_category(self, db, plan_id):
        with pytest.raises(ValueError, match='Category must be one of'):
            mcp_server.add_requirement(plan_id, 'Thing', category='vibes')

    def test_option_choose_and_update(self, db, plan_id):
        a = mcp_server.add_option(plan_id, 'Door A', price=1899, product_url='https://example.com/a')
        b = mcp_server.add_option(plan_id, 'Door B', status='chosen')
        assert mcp_server.choose_option(a['id'])['status'] == 'chosen'
        assert mcp_server.get_plan(plan_id)['options'][1]['status'] == 'considering'
        updated = mcp_server.update_option(b['id'], status='rejected', notes='Too plain')
        assert (updated['status'], updated['notes']) == ('rejected', 'Too plain')
        assert mcp_server.update_option(a['id'], clear=['price'])['price'] is None

    def test_option_rejects_non_web_link(self, db, plan_id):
        with pytest.raises(ValueError, match='http'):
            mcp_server.add_option(plan_id, 'Door', product_url='javascript:alert(1)')

    def test_option_from_another_household_not_found(self, db, household, other_household):
        theirs = plan_service.add_option(plan_service.create_plan(other_household.id, 'Theirs'), 'Their door')
        with pytest.raises(ValueError, match=f'No option {theirs.id}'):
            mcp_server.choose_option(theirs.id)
        assert theirs.status == OptionStatus.considering

    def test_decisions(self, db, plan_id):
        option = mcp_server.add_option(plan_id, 'Fiberglass')
        decision = mcp_server.add_decision(plan_id, 'Fiberglass over steel', 'Claude',
                                           rationale='No rust', option_id=option['id'])
        assert decision['option_id'] == option['id']
        mcp_server.delete_option(option['id'])
        assert mcp_server.get_plan(plan_id)['decisions'][0]['option_id'] is None
        mcp_server.delete_decision(decision['id'])
        assert mcp_server.get_plan(plan_id)['decisions'] == []

    def test_decision_needs_decided_by(self, db, plan_id):
        with pytest.raises(ValueError, match='Decided by is required'):
            mcp_server.add_decision(plan_id, 'Something', ' ')


class TestAttachments:
    def test_link_on_plan_and_image_on_option(self, db, plan_id):
        link = mcp_server.add_plan_link('https://example.com/inspo', 'Inspiration board', plan_id=plan_id)
        option = mcp_server.add_option(plan_id, 'Door A')
        image = mcp_server.upload_plan_image('door-a.png', _png_base64(), 'Door A in navy', option_id=option['id'])
        plan = mcp_server.get_plan(plan_id)
        assert plan['attachments'] == [link]
        assert plan['options'][0]['attachments'] == [image]
        assert image['doc_type'] == 'concept' and image['content_type'] == 'image/png'

    def test_upload_accepts_data_url_with_line_breaks(self, db, plan_id):
        encoded = _png_base64()
        data_url = 'data:image/png;base64,' + '\n'.join(encoded[i:i + 20] for i in range(0, len(encoded), 20))
        assert mcp_server.upload_plan_image('door.png', data_url, 'Door', plan_id=plan_id)['id']

    @pytest.mark.parametrize('kwargs, message', [
        ({'image_base64': 'not base64!!'}, 'not valid base64'),
        ({'filename': 'door.gif'}, 'files are allowed'),
        ({'image_base64': base64.b64encode(b'plain text').decode()}, 'not a readable image'),
        ({'plan_id': None}, 'exactly one of plan_id or option_id'),
        ({'doc_type': 'meme'}, 'Document type must be one of'),
    ])
    def test_upload_rejects_bad_input(self, db, plan_id, kwargs, message):
        args = {'filename': 'door.png', 'image_base64': _png_base64(), 'caption': 'Door', 'plan_id': plan_id,
                **kwargs}
        with pytest.raises(ValueError, match=message):
            mcp_server.upload_plan_image(**args)

    def test_upload_rejects_oversize_before_decoding(self, db, plan_id, monkeypatch):
        monkeypatch.setattr(mcp_server.document_service, 'MAX_BYTES_UPLOAD', 10)
        with pytest.raises(ValueError, match='larger than'):
            mcp_server.upload_plan_image('door.png', _png_base64(), 'Door', plan_id=plan_id)

    def test_link_rejects_non_web_url(self, db, plan_id):
        with pytest.raises(ValueError, match='http'):
            mcp_server.add_plan_link('file:///etc/passwd', 'Nope', plan_id=plan_id)

    def test_get_attachment_image_scales_down(self, db, plan_id):
        doc = mcp_server.upload_plan_image('wide.png', _png_base64((3136, 100)), 'Wide', plan_id=plan_id)
        image = mcp_server.get_attachment_image(doc['id'])
        block = image.to_image_content()
        assert block.mime_type == 'image/png'
        assert PILImage.open(io.BytesIO(base64.b64decode(block.data))).size == (1568, 50)

    def test_get_attachment_image_rejects_links_and_foreign_documents(self, db, plan_id, other_household):
        link = mcp_server.add_plan_link('https://example.com/door', 'Door page', plan_id=plan_id)
        with pytest.raises(ValueError, match='is a link'):
            mcp_server.get_attachment_image(link['id'])
        theirs = plan_service.add_attachment_link(
            plan_service.create_plan(other_household.id, 'Theirs'), 'https://example.com', 'Theirs',
        )
        with pytest.raises(ValueError, match=f'No document {theirs.id}'):
            mcp_server.get_attachment_image(theirs.id)

    def test_caption_and_remove(self, db, plan_id):
        doc = mcp_server.add_plan_link('https://example.com/door', 'Door page', plan_id=plan_id)
        assert mcp_server.update_attachment_caption(doc['id'], 'Therma-Tru page')['caption'] == 'Therma-Tru page'
        other_plan = mcp_server.create_plan(title='Other')
        with pytest.raises(ValueError, match='not attached here'):
            mcp_server.remove_plan_attachment(doc['id'], plan_id=other_plan['id'])
        mcp_server.remove_plan_attachment(doc['id'], plan_id=plan_id)
        assert mcp_server.get_plan(plan_id)['attachments'] == []
