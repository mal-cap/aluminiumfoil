"""Search folding: what a typed name and a stored one are compared as."""
import pytest

from utils import fold_text


@pytest.mark.parametrize("raw, folded", [
    ("Pokémon\u2122 Legends: Arceus", "pokemon legends arceus"),
    ("pokemon legends arceus", "pokemon legends arceus"),
    ("Ōkami HD", "okami hd"),
    ("Brütal  Légend", "brutal legend"),
    ("Mario Kart\u00ae 8 Deluxe", "mario kart 8 deluxe"),
    ("NieR:Automata", "nier automata"),
    ("", ""),
])
def test_names_fold_alike(raw, folded):
    assert fold_text(raw) == folded


def test_none_stays_none():
    assert fold_text(None) is None
