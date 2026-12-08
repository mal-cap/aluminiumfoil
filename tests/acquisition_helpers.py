"""Shared setup for the acquisition tests: an isolated app, a small titledb, users.

Placeholder ids and names only. The catalogue below is one game with two updates and
two DLC, plus a second game with no updates at all.
"""
import base64
import json
import types

import db as db_mod
import settings as settings_mod
import titledb
from app import create_app
from constants import APP_TYPE_BASE, APP_TYPE_DLC, APP_TYPE_UPD
from db import Apps, Titles, db, init_db
from gql import graphql_dispatch

GAME = '0100000000010000'
GAME_UPDATE = '0100000000010800'
GAME_DLC_A = '0100000000011001'
GAME_DLC_B = '0100000000011002'
OTHER = '0100000000020000'
OTHER_UPDATE = '0100000000020800'
UNKNOWN = '0100000000990000'

V1 = 65536
V2 = 131072

TITLES_JSON = {
    GAME: {'id': GAME, 'name': 'Example Game', 'releaseDate': 20200101},
    GAME_DLC_A: {'id': GAME_DLC_A, 'name': 'Example Extra A'},
    GAME_DLC_B: {'id': GAME_DLC_B, 'name': 'Example Extra B'},
    OTHER: {'id': OTHER, 'name': 'Other Game', 'releaseDate': 20210101},
}
VERSIONS_JSON = {GAME: {str(V1): '2020-02-01', str(V2): '2020-03-01'}}
CNMTS_JSON = {
    dlc.lower(): {'0': {'titleId': dlc.lower(), 'titleType': 130, 'version': 0,
                        'otherApplicationId': GAME.lower()}}
    for dlc in (GAME_DLC_A, GAME_DLC_B)
}

PASSWORD = 'example-pass1'


def build(tmp_path, monkeypatch, titledb_loaded=True):
    """A fresh app on its own database and settings, with the catalogue imported."""
    config = tmp_path / 'config'
    config.mkdir()
    titledb_dir = tmp_path / 'titledb'
    titledb_dir.mkdir()
    monkeypatch.setattr(db_mod, 'DB_FILE', str(config / 'ownfoil.db'))
    monkeypatch.setattr(db_mod, 'TITLES_DB_FILE', str(config / 'titles.db'))
    monkeypatch.setattr(titledb.store, 'TITLES_DB_FILE', str(config / 'titles.db'))
    monkeypatch.setattr(titledb.store, 'DB_FILE', str(config / 'ownfoil.db'))
    monkeypatch.setattr(settings_mod, 'CONFIG_FILE', str(config / 'settings.yaml'))
    monkeypatch.setattr(settings_mod, 'KEYS_FILE', str(config / 'keys.txt'))
    monkeypatch.setattr(settings_mod, '_cached_settings', None)

    app = create_app(f"sqlite:///{config / 'ownfoil.db'}")
    app.add_url_rule('/api/graphql', view_func=graphql_dispatch, methods=['GET', 'POST'])
    init_db(app)

    if titledb_loaded:
        region_file = titledb_dir / 'titles.US.en.json'
        region_file.write_text(json.dumps(TITLES_JSON))
        (titledb_dir / 'cnmts.json').write_text(json.dumps(CNMTS_JSON))
        (titledb_dir / 'versions.json').write_text(json.dumps(VERSIONS_JSON))
        with app.app_context():
            titledb.store.import_from_json(str(region_file), 'US.en')

    return types.SimpleNamespace(app=app, client=app.test_client(), tmp_path=tmp_path)


def add_user(app, name, admin=False, shop=True):
    from auth import create_or_update_user
    with app.app_context():
        create_or_update_user(name, PASSWORD, admin_access=admin, shop_access=shop,
                              backup_access=False)
        return db_mod.User.query.filter_by(user=name).one().id


def basic(name, password=PASSWORD):
    token = base64.b64encode(f'{name}:{password}'.encode()).decode()
    return {'Authorization': f'Basic {token}'}


def own(app, app_id, version=0, owned=True):
    """Put an app row in the library, creating its title as the pipeline would."""
    from acquisition.ids import app_kind, base_id
    app_type = {'base': APP_TYPE_BASE, 'update': APP_TYPE_UPD, 'dlc': APP_TYPE_DLC}[
        app_kind(app_id)]
    with app.app_context():
        base = base_id(app_id)
        title = Titles.query.filter_by(title_id=base).first()
        if title is None:
            title = Titles(title_id=base, have_base=False)
            db.session.add(title)
            db.session.flush()
        db.session.add(Apps(title_id=title.id, app_id=app_id, app_version=str(version),
                            app_type=app_type, owned=owned))
        db.session.commit()
