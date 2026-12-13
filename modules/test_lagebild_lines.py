#!/usr/bin/env python3
# Unit tests: Lagebild line classes and hop skip.
# Run: python -m pytest modules/test_lagebild_lines.py -q

from __future__ import annotations

import unittest

from modules.lagebild_lines import (
    classify_snr_raw,
    edge_transports_for_path,
    extra_return_edges,
    hop_marker_via_mqtt,
    hop_vertices,
    line_class,
    merge_traceroute_rows,
    parse_id_list,
    traceroute_hop_ids,
    traceroute_should_display,
    undirected_hop_edges,
    tr_scope,
)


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

    def test_chris_trace_reply_edges_not_star_from_bot(self) -> None:
        """Meshtastic reply: from=RhP4, to=Bot, route=[BS1, MHR7] (towards dest).

        Naive from→route→to yields RhP4–BS1–MHR7–Bot (missing MHR7–RhP4, extra Bot–MHR7).
        DM text Hin is Bot→BS1→MHR7→RhP4 — three chain edges, Hin/Zurück same path.
        """
        bot = 0x066DB290
        bs1 = 0xA02A8BFB
        mhr7 = 0x958DD8A6
        rhp4 = 0x4E76D5EB
        bots = {bot}
        expected = {
            tuple(sorted((bot, bs1))),
            tuple(sorted((bs1, mhr7))),
            tuple(sorted((mhr7, rhp4))),
        }
        naive = undirected_hop_edges([rhp4, bs1, mhr7, bot])
        self.assertNotEqual(set(naive), expected)
        self.assertIn(tuple(sorted((bot, mhr7))), set(naive))
        self.assertIn(tuple(sorted((bs1, rhp4))), set(naive))
        self.assertNotIn(tuple(sorted((mhr7, rhp4))), set(naive))

        req_fwd, req_back = traceroute_hop_ids(
            from_id=bot,
            to_id=rhp4,
            route=[bs1, mhr7],
            route_back=[],
            bot_ids=bots,
        )
        reply_fwd, reply_back = traceroute_hop_ids(
            from_id=rhp4,
            to_id=bot,
            route=[bs1, mhr7],
            route_back=[mhr7, bs1],
            bot_ids=bots,
        )
        self.assertEqual(req_fwd, [bot, bs1, mhr7, rhp4])
        self.assertEqual(reply_fwd, [bot, bs1, mhr7, rhp4])
        self.assertEqual(req_back, [])
        self.assertEqual(reply_back, [])
        self.assertEqual(set(undirected_hop_edges(reply_fwd)), expected)
        self.assertEqual(len(undirected_hop_edges(reply_fwd)), 3)

        merged = merge_traceroute_rows(
            [
                {
                    "from_id": bot,
                    "to_id": rhp4,
                    "route_json": "[]",
                    "route_back_json": "[]",
                },
                {
                    "from_id": rhp4,
                    "to_id": bot,
                    "route_json": f"[{bs1},{mhr7}]",
                    "route_back_json": f"[{mhr7},{bs1}]",
                },
            ],
            bot_ids=bots,
        )
        self.assertEqual(len(merged), 1)
        self.assertEqual(int(merged[0]["from_id"]), rhp4)

    def test_identical_hin_rueck_is_three_edges(self) -> None:
        bot, bs1, mhr7, rhp4 = 0x066DB290, 0xA02A8BFB, 0x958DD8A6, 0x4E76D5EB
        fwd, back = traceroute_hop_ids(
            from_id=rhp4,
            to_id=bot,
            route=[bs1, mhr7],
            route_back=[mhr7, bs1],
            bot_ids={bot},
        )
        self.assertEqual(fwd, [bot, bs1, mhr7, rhp4])
        self.assertEqual(back, [])
        edges = undirected_hop_edges(fwd)
        self.assertEqual(len(edges), 3)
        self.assertEqual(extra_return_edges(fwd, [rhp4, mhr7, bs1, bot]), [])

    def test_divergent_return_adds_only_new_edges(self) -> None:
        bot, bs1, mhr7, rhp4, alt = 0x066DB290, 0xA02A8BFB, 0x958DD8A6, 0x4E76D5EB, 0x11111111
        fwd, back = traceroute_hop_ids(
            from_id=rhp4,
            to_id=bot,
            route=[bs1, mhr7],
            route_back=[alt],
            bot_ids={bot},
        )
        self.assertEqual(fwd, [bot, bs1, mhr7, rhp4])
        self.assertEqual(back, [rhp4, alt, bot])
        primary = undirected_hop_edges(fwd)
        extra = extra_return_edges(fwd, back)
        self.assertEqual(len(primary), 3)
        self.assertEqual(
            set(extra),
            {tuple(sorted((rhp4, alt))), tuple(sorted((alt, bot)))},
        )
        self.assertEqual(len(primary) + len(extra), 5)

    def test_incoming_request_to_bot_is_not_treated_as_reply(self) -> None:
        bot, origin, hop = 0x066DB290, 0x4E76D5EB, 0xA02A8BFB
        fwd, back = traceroute_hop_ids(
            from_id=origin,
            to_id=bot,
            route=[hop],
            route_back=[],
            bot_ids={bot},
        )
        self.assertEqual(fwd, [origin, hop, bot])
        self.assertEqual(back, [])

    def test_snr_classify_mqtt_heuristic_and_unknown(self) -> None:
        self.assertEqual(classify_snr_raw(0), "mqtt")
        self.assertEqual(classify_snr_raw(-128), "unknown")
        self.assertEqual(classify_snr_raw(-32), "rf")
        self.assertEqual(classify_snr_raw(40), "rf")

    def test_chris_vm01_mixed_segments(self) -> None:
        bot, vm = 0x066DB290, 0xC24C2BA4
        fsh1 = int("e1dc4ec9", 16)
        ot06 = int("a24adbbe", 16)
        mn01 = int("ede55588", 16)
        route = [fsh1, ot06, mn01]
        snr_t = [0, -32, 0, 40]
        vm02, mhr7, n3060 = 0x33C55370, 0x958DD8A6, 0x6C696C79
        back = [vm02, mhr7, n3060]
        snr_b = [48, -48, 32, 0]
        fwd, back_ids = traceroute_hop_ids(
            from_id=vm, to_id=bot, route=route, route_back=back, bot_ids={bot}
        )
        self.assertEqual(
            edge_transports_for_path(fwd, route_ids=route, snr_raw=snr_t),
            ["mqtt", "rf", "mqtt", "rf"],
        )
        self.assertEqual(
            edge_transports_for_path(back_ids, route_ids=back, snr_raw=snr_b),
            ["rf", "rf", "rf", "mqtt"],
        )
        # Checkbox an: Chris-Beispiel trotz MQTT-Rändern und last_hop_mqtt sichtbar.
        self.assertTrue(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=route,
                route_back=back,
                snr_towards=snr_t,
                snr_back=snr_b,
                bot_ids={bot},
                last_hop_mqtt=1,
                include_mqtt=True,
            )
        )
        # Checkbox aus: MQTT-Bot-Ränder → Hide.
        self.assertFalse(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=route,
                route_back=back,
                snr_towards=snr_t,
                snr_back=snr_b,
                bot_ids={bot},
                last_hop_mqtt=0,
                include_mqtt=False,
            )
        )
        self.assertFalse(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=route,
                route_back=back,
                snr_towards=snr_t,
                snr_back=snr_b,
                bot_ids={bot},
                last_hop_mqtt=1,
                include_mqtt=False,
            )
        )
        # RF Bot-Ränder, Checkbox aus → sichtbar.
        snr_t_rf = [40, -32, 8, 40]
        snr_b_rf = [48, -48, 32, 12]
        self.assertTrue(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=route,
                route_back=back,
                snr_towards=snr_t_rf,
                snr_back=snr_b_rf,
                bot_ids={bot},
                last_hop_mqtt=0,
                include_mqtt=False,
            )
        )
        self.assertFalse(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=route,
                route_back=back,
                snr_towards=[0, 0, 0, 0],
                snr_back=[0, 0, 0, 0],
                bot_ids={bot},
                last_hop_mqtt=0,
                include_mqtt=False,
            )
        )
        # Bot-TX (auch mit gefüllter route) nie zeichnen.
        self.assertFalse(
            traceroute_should_display(
                from_id=bot,
                to_id=vm,
                route=route,
                route_back=[],
                snr_towards=snr_t_rf,
                snr_back=[],
                bot_ids={bot},
                last_hop_mqtt=0,
                include_mqtt=True,
            )
        )
        self.assertFalse(
            traceroute_should_display(
                from_id=bot,
                to_id=vm,
                route=[],
                route_back=[],
                snr_towards=[],
                snr_back=[],
                bot_ids={bot},
                last_hop_mqtt=0,
            )
        )
        # Completed 0-hop reply (dest→bot) with RF SNR.
        self.assertTrue(
            traceroute_should_display(
                from_id=vm,
                to_id=bot,
                route=[],
                route_back=[],
                snr_towards=[40],
                snr_back=[],
                bot_ids={bot},
                last_hop_mqtt=0,
                include_mqtt=False,
            )
        )
        self.assertEqual(
            hop_marker_via_mqtt(
                fsh1, fwd_ids=fwd, fwd_transport=["mqtt", "rf", "mqtt", "rf"]
            ),
            1,
        )
        self.assertEqual(
            hop_marker_via_mqtt(
                mhr7,
                fwd_ids=fwd,
                fwd_transport=["mqtt", "rf", "mqtt", "rf"],
                back_ids=back_ids,
                back_transport=["rf", "rf", "rf", "mqtt"],
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main()
