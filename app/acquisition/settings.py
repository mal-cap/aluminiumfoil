"""The `acquisition` settings section."""
from settings import get_settings, settings_transaction


def auto_want_updates():
    """D2: want the newest update of every installed game the library lacks."""
    return bool(get_settings()['acquisition']['auto_want_updates'])


def set_acquisition_settings(data):
    with settings_transaction() as settings:
        if 'auto_want_updates' in data:
            settings['acquisition']['auto_want_updates'] = bool(data['auto_want_updates'])
