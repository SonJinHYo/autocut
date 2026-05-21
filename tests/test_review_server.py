"""Smoke tests for review_server route registration."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import review_server


def test_split_segment_route_registered():
    rules = {r.rule for r in review_server.app.url_map.iter_rules()}
    assert "/api/split-segment" in rules
