"""The `acquisition` settings section."""
from settings import get_settings, settings_transaction


def auto_want_updates():
    """D2: want the newest update of every installed game the library lacks."""
    return bool(get_settings()['acquisition']['auto_want_updates'])


def max_open_requests():
    """The most open requests a non-admin may have waiting; 0 for no limit."""
    return int(get_settings()['acquisition']['max_open_requests'])


def set_acquisition_settings(data):
    with settings_transaction() as settings:
        if 'auto_want_updates' in data:
            settings['acquisition']['auto_want_updates'] = bool(data['auto_want_updates'])
        if 'max_open_requests' in data:
            settings['acquisition']['max_open_requests'] = int(data['max_open_requests'])
