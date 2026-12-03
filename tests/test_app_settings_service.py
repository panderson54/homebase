from app import app_settings_service, db


class TestAppSettingsService:
    def test_get_returns_default_when_absent(self, app, household):
        assert app_settings_service.get(household.id, 'missing') is None
        assert app_settings_service.get(household.id, 'missing', 'fallback') == 'fallback'

    def test_set_then_get_roundtrips(self, app, household):
        app_settings_service.set(household.id, 'k', 'v1')
        db.session.commit()
        assert app_settings_service.get(household.id, 'k') == 'v1'

    def test_set_is_an_upsert(self, app, household):
        app_settings_service.set(household.id, 'k', 'v1')
        app_settings_service.set(household.id, 'k', 'v2')
        db.session.commit()
        from app.models import AppSetting
        assert AppSetting.query.filter_by(household_id=household.id, key='k').count() == 1
        assert app_settings_service.get(household.id, 'k') == 'v2'

    def test_delete_removes_setting(self, app, household):
        app_settings_service.set(household.id, 'k', 'v')
        db.session.commit()
        app_settings_service.delete(household.id, 'k')
        db.session.commit()
        assert app_settings_service.get(household.id, 'k') is None

    def test_settings_are_household_scoped(self, app, db, household):
        from app.models import Household
        other = Household(name='Other')
        db.session.add(other)
        db.session.commit()
        app_settings_service.set(household.id, 'k', 'mine')
        db.session.commit()
        assert app_settings_service.get(other.id, 'k') is None
