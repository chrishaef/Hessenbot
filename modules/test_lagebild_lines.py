#!/usr/bin/env python3
# Unit tests: Lagebild line classes and hop skip.
# Run: python -m pytest modules/test_lagebild_lines.py -q

from __future__ import annotations

import unittest

from modules.lagebild_lines import hop_vertices, line_class, parse_id_list, tr_scope


class LagebildLinesTests(unittest.TestCase):
    def test_position_and_broadcast_are_heard(self) -> None:
        self.assertEqual(
            line_class(port="POSITION", from_id=1, to_id=99, directed=0, bot_ids={99}),
            "heard",
        )
        self.assertEqual(
            line_class(
                port="TEXT_MESSAGE",
                from_id=1,
                to_id=0xFFFFFFFF,
                directed=0,
                bot_ids={99},
            ),
            "heard",
        )

    def test_directed_dm_and_nodeinfo(self) -> None:
        self.assertEqual(
            line_class(
                port="TEXT_MESSAGE", from_id=1, to_id=99, directed=1, bot_ids={99}
            ),
            "directed",
        )
        self.assertEqual(
            line_class(port="NODEINFO", from_id=99, to_id=4, directed=0, bot_ids={99}),
            "directed",
        )

    def test_tr_scope_bot_vs_overheard(self) -> None:
        self.assertEqual(
            tr_scope(from_id=99, to_id=4, route=[5], bot_ids={99}), "bot"
        )
        self.assertEqual(
            tr_scope(from_id=4, to_id=5, route=[6], bot_ids={99}), "overheard"
        )

    def test_unknown_hops_skipped_zero_hops_keeps_ends(self) -> None:
        pos = {5: (50.1, 8.6), 8: (50.2, 8.7)}
        bot = {"lat": 50.0, "lon": 8.5}
        verts = hop_vertices(
            from_id=99,
            to_id=8,
            route=[777, 5],
            pos_by_id=pos,
            bot_ids={99},
            bot_center=bot,
        )
        ids = [v["id"] for v in verts]
        self.assertEqual(ids, [99, 5, 8])
        direct = hop_vertices(
            from_id=99,
            to_id=8,
            route=[],
            pos_by_id=pos,
            bot_ids={99},
            bot_center=bot,
        )
        self.assertEqual([v["id"] for v in direct], [99, 8])

    def test_parse_route_json_camel_and_list(self) -> None:
        self.assertEqual(parse_id_list("[1,2]"), [1, 2])
        self.assertEqual(parse_id_list([3, 4]), [3, 4])
        self.assertEqual(parse_id_list(None), [])


if __name__ == "__main__":
    unittest.main()
