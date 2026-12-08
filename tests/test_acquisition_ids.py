"""Content id arithmetic: every id names its kind and its base game."""
import pytest

from acquisition.ids import (
    InvalidAppId, app_kind, base_id, normalize_app_id, parse_app_id, update_id,
)


@pytest.mark.parametrize('app_id, kind, base', [
    ('0100E65002BB8000', 'base', '0100E65002BB8000'),
    ('0100E65002BB8800', 'update', '0100E65002BB8000'),
    # A DLC takes the block of 0x1000 above its game, numbered in the last digits.
    ('0100AD9012511019', 'dlc', '0100AD9012510000'),
    ('0100AD9012511001', 'dlc', '0100AD9012510000'),
    ('0100AD9012511FFF', 'dlc', '0100AD9012510000'),
    # Carries out of the fourth-to-last digit.
    ('010000000000B001', 'dlc', '010000000000A000'),
])
def test_kind_and_base_follow_the_suffix(app_id, kind, base):
    assert app_kind(app_id) == kind
    assert base_id(app_id) == base
    assert parse_app_id(app_id) == (app_id, kind, base)


def test_ids_are_normalised_to_uppercase():
    assert normalize_app_id(' 0100e65002bb8800 ') == '0100E65002BB8800'
    assert parse_app_id('0100ad9012511019')[2] == '0100AD9012510000'


def test_update_id_of_any_app_of_a_game():
    assert update_id('0100E65002BB8000') == '0100E65002BB8800'
    assert update_id('0100E65002BB8800') == '0100E65002BB8800'
    assert update_id('0100AD9012511019') == '0100AD9012510800'


@pytest.mark.parametrize('value', [
    None, 42, '', '0100E65002BB800', '0100E65002BB80000', '0100E65002BB800G',
    '0x00E65002BB8000',
])
def test_malformed_ids_are_rejected(value):
    with pytest.raises(InvalidAppId):
        parse_app_id(value)


def test_a_dlc_id_with_no_game_below_it_is_rejected():
    with pytest.raises(InvalidAppId):
        base_id('0000000000000001')
