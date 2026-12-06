import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

import app as appmod                                                  # noqa: E402


def test_nan_and_infinity_become_null():
    with appmod.app.app_context():
        body = appmod.jsonify({"a": float("nan"), "b": [1.5, float("inf")], "c": {"d": -float("inf")}}).get_data(as_text=True)
    assert json.loads(body) == {"a": None, "b": [1.5, None], "c": {"d": None}}
    assert "NaN" not in body and "Infinity" not in body


def test_normal_json_unchanged():
    with appmod.app.app_context():
        body = appmod.jsonify({"x": 1, "y": "z", "f": 0.25}).get_data(as_text=True)
    assert json.loads(body) == {"x": 1, "y": "z", "f": 0.25}
