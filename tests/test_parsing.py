"""Tests for the pure parsing helpers in coordinator.py."""
from custom_components.makerworld.coordinator import (
    _extract_designs_from_next_data,
    _to_int,
    parse_model_ids,
)


def test_to_int_numbers():
    assert _to_int(12) == 12
    assert _to_int(3.9) == 3
    assert _to_int(True) == 1
    assert _to_int(False) == 0
    assert _to_int(None) == 0


def test_to_int_strings():
    assert _to_int("1234") == 1234
    assert _to_int(" 1,234 ") == 1234
    assert _to_int("1.2k") == 1200
    assert _to_int("1.2K") == 1200
    assert _to_int("2m") == 2_000_000
    assert _to_int("") == 0
    assert _to_int("junk") == 0


def test_parse_model_ids_ids_and_urls():
    raw = (
        "111, 222 333\n"
        "https://makerworld.com/en/models/444?from=search\n"
        "https://makerworld.com/en/models/111\n"
        "not-a-model"
    )
    assert parse_model_ids(raw) == ["111", "222", "333", "444"]


def test_parse_model_ids_empty():
    assert parse_model_ids("") == []
    assert parse_model_ids(None) == []


def test_extract_designs_from_next_data():
    payload = {
        "props": {
            "pageProps": {
                "designs": [
                    {"designId": 111, "title": "Benchy", "cover": "c.jpg", "download": 5},
                    {"id": "222", "title": "Boat", "downloadCount": 9},
                    # No stats field: treated as a print profile, not a design.
                    {"designId": 333, "title": "NoCover", "likeCount": 1},
                    # Blank title.
                    {"designId": 444, "title": "   ", "cover": "x.jpg"},
                    # Non-numeric ID.
                    {"designId": "abc", "title": "Bad", "cover": "x.jpg"},
                ],
                "nested": {"deeper": [{"designId": 555, "title": "Deep", "coverUrl": "d"}]},
            }
        }
    }

    found: dict = {}
    _extract_designs_from_next_data(payload, found)

    assert set(found) == {"111", "222", "555"}
    assert found["111"]["title"] == "Benchy"
    assert found["555"]["title"] == "Deep"
