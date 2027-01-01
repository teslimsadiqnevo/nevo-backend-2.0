"""S221: the server says where each key word is, so nobody has to search for it."""

from nevo.api.lesson_contracts import TextVariant, depth_payloads, text_with_places
from nevo.content_parsing.term_places import placed


def _said(body, *terms):
    """Cut out as JavaScript would, in UTF-16 units."""
    raw = body.encode("utf-16-le")
    return {
        item["term"]: [
            raw[place["start"] * 2 : place["end"] * 2].decode("utf-16-le")
            for place in item["places"]
        ]
        for item in placed(body, [{"term": term, "definition": "d"} for term in terms])
    }


def test_whole_words_only_in_any_case_with_plurals():
    body = "Ions react. An ion in a reaction is an ION."
    assert _said(body, "ion") == {"ion": ["Ions", "ion", "ION"]}


def test_a_longer_term_keeps_its_words_and_line_breaks_do_not_hide_it():
    body = "Molar\nmass is the mass of one mole."
    assert _said(body, "mass", "molar mass", "mole") == {
        "mass": ["mass"],
        "molar mass": ["Molar\nmass"],
        "mole": ["mole"],
    }


def test_characters_that_count_twice_in_javascript():
    assert _said("\U0001d465 is \U0001f95a then force, **force**", "force") == {
        "force": ["force", "force"]
    }


def test_a_term_with_signs_and_one_the_text_never_uses():
    assert _said("Use C++ or H2O (water).", "C++", "H2O", "vapour") == {
        "C++": ["C++"],
        "H2O": ["H2O"],
        "vapour": [],
    }


def test_every_reading_finds_them_in_its_own_text_never_in_what_was_stored():
    stored = {
        "body": "A force acts.",
        "keyTerms": [
            {"term": "force", "definition": "A push.", "places": [{"start": 9, "end": 12}]}
        ],
    }
    assert text_with_places(stored)["keyTerms"][0]["places"] == [{"start": 2, "end": 7}]
    sent = TextVariant.model_validate(stored).model_dump(by_alias=True, mode="json")
    assert sent["keyTerms"][0]["places"] == [{"start": 2, "end": 7}]
    simpler = depth_payloads({"simplified": {"body": "Push: a force."}}, stored)
    assert simpler["simplified"]["keyTerms"][0]["places"] == [{"start": 8, "end": 13}]
    assert text_with_places(None) is None
