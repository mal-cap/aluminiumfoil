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
    # DLC indexes of 0x800 and above end in 800 or more, like an update would.
    ('0100000000011800', 'dlc', '0100000000010000'),
    ('0100000000011801', 'dlc', '0100000000010000'),
    ('010000000000B800', 'dlc', '010000000000A000'),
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


def test_update_of_a_high_numbered_dlc():
    assert update_id('0100000000011800') == '0100000000010800'


@pytest.mark.parametrize('value', [
    '0100000000011000',   # bit 12 set but no DLC index: neither a game nor a DLC
    '0100000000010001',   # bit 12 clear, not the update slot
    '0100000000010801',
    '0000000000000001',
])
def test_ids_that_are_no_kind_are_rejected(value):
    with pytest.raises(InvalidAppId):
        app_kind(value)
    with pytest.raises(InvalidAppId):
        base_id(value)


# --- The JS copies agree with app_kind ---

JS_SAMPLES = ['0100E65002BB8000', '0100E65002BB8800', '0100AD9012511019',
              '0100000000011800', '0100000000011FFF', '010000000000B001',
              '0100000000011000', '0100000000010001', '0100000000010801', 'nonsense']


def python_kind(app_id):
    try:
        return app_kind(app_id)
    except InvalidAppId:
        return None


def js_kind_of(source, start):
    """The kindOf function out of a JS source, as a standalone function expression."""
    import re
    body = source[source.index(start):]
    match = re.match(r'(?:const kindOf = id => |function kindOf\(appId\) )(\{.*?\n\s*\})',
                     body, re.S)
    assert match, start
    param = 'id' if start.startswith('const') else 'appId'
    return f'(({param}) => {match.group(1)})'


@pytest.mark.parametrize('path, start', [
    ('app/static/js/title_requests.js', 'const kindOf = id =>'),
    ('app/templates/acquisition/requests.html', 'function kindOf(appId)'),
])
def test_the_js_copies_classify_like_python(path, start):
    import json
    import os
    import shutil
    import subprocess
    node = shutil.which('node')
    if node is None:
        pytest.skip('node is not installed')
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(root, path), encoding='utf-8') as f:
        kind_of = js_kind_of(f.read(), start)
    script = (f'const kindOf = {kind_of};'
              f'console.log(JSON.stringify({json.dumps(JS_SAMPLES)}.map(kindOf)));')
    out = subprocess.run([node, '-e', script], capture_output=True, text=True, timeout=30,
                         check=True).stdout
    assert json.loads(out) == [python_kind(a) for a in JS_SAMPLES]
