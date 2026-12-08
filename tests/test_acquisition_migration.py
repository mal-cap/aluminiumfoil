"""The acquisition migration builds exactly the tables the models describe.

A fresh install gets its schema from create_all and an upgraded one from the migration,
so the two must agree column for column, or the same code runs against two databases.
"""
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext

import db as db_mod
from app import create_app
from db import db, get_alembic_cfg

ACQUISITION_TABLES = {'title_request', 'console_inventory', 'api_key'}
PREVIOUS_HEAD = 'a9b0c1d2e3f4'


def test_upgrade_matches_the_models(tmp_path, monkeypatch):
    db_file = tmp_path / 'ownfoil.db'
    monkeypatch.setattr(db_mod, 'DB_FILE', str(db_file))
    app = create_app(f'sqlite:///{db_file}')

    with app.app_context():
        # The schema as the previous release left it, then this migration on top.
        upstream = [t for name, t in db.metadata.tables.items()
                    if name not in ACQUISITION_TABLES]
        db.metadata.create_all(db.engine, tables=upstream)
        command.stamp(get_alembic_cfg(), PREVIOUS_HEAD)
        command.upgrade(get_alembic_cfg(), 'head')

        with db.engine.connect() as connection:
            tables = set(sa.inspect(connection).get_table_names())
            assert ACQUISITION_TABLES <= tables
            context = MigrationContext.configure(connection)
            diff = compare_metadata(context, db.metadata)

    assert diff == []


def test_downgrade_removes_the_tables(tmp_path, monkeypatch):
    db_file = tmp_path / 'ownfoil.db'
    monkeypatch.setattr(db_mod, 'DB_FILE', str(db_file))
    app = create_app(f'sqlite:///{db_file}')

    with app.app_context():
        upstream = [t for name, t in db.metadata.tables.items()
                    if name not in ACQUISITION_TABLES]
        db.metadata.create_all(db.engine, tables=upstream)
        command.stamp(get_alembic_cfg(), PREVIOUS_HEAD)
        command.upgrade(get_alembic_cfg(), 'head')
        command.downgrade(get_alembic_cfg(), PREVIOUS_HEAD)

        with db.engine.connect() as connection:
            tables = set(sa.inspect(connection).get_table_names())
    assert not tables & ACQUISITION_TABLES
