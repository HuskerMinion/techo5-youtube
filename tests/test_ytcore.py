"""Tests for the resolver's pure parts and the configure tool. No network, no Docker.

    python3 -m unittest discover -s tests -v        (or: python3 -m pytest tests)
"""
import datetime
import ipaddress
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "resolver"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import configure  # noqa: E402
import ytcore  # noqa: E402


def fmt(fid, vcodec, acodec, height, **kw):
    return {"format_id": fid, "vcodec": vcodec, "acodec": acodec, "height": height,
            "protocol": kw.pop("protocol", "https"), **kw}


# A typical YouTube format list today: one muxed 360p, DASH video and audio, storyboards, HLS.
YOUTUBE = [
    fmt("sb0", "none", "none", 45, protocol="mhtml"),
    fmt("139", "none", "mp4a.40.5", None, abr=48),
    fmt("140", "none", "mp4a.40.2", None, abr=129),
    fmt("251", "none", "opus", None, abr=135),
    fmt("18", "avc1.42001E", "mp4a.40.2", 360, tbr=500),
    fmt("134", "avc1.4d401e", "none", 360),
    fmt("136", "avc1.4d401f", "none", 720, fps=30),
    fmt("298", "avc1.4d4020", "none", 720, fps=60),
    fmt("247", "vp9", "none", 720),
    fmt("137", "avc1.640028", "none", 1080),
    fmt("95", "avc1.4d401f", "mp4a.40.2", 720, protocol="m3u8_native"),
]


class FormatChoice(unittest.TestCase):
    def test_muxed_360_by_default(self):
        self.assertEqual(ytcore.choose_format(YOUTUBE), "18")

    def test_taller_muxed_h264_wins(self):
        fs = YOUTUBE + [fmt("22", "avc1.64001F", "mp4a.40.2", 720)]
        self.assertEqual(ytcore.choose_format(fs), "22")

    def test_never_above_max_height(self):
        fs = YOUTUBE + [fmt("37", "avc1.64001F", "mp4a.40.2", 1080)]
        self.assertEqual(ytcore.choose_format(fs, 720), "18")
        self.assertIsNone(ytcore.choose_format(YOUTUBE, 240))

    def test_hls_and_vp9_are_not_taken(self):
        fs = [fmt("95", "avc1", "mp4a", 720, protocol="m3u8_native"), fmt("43", "vp8", "vorbis", 360)]
        self.assertIsNone(ytcore.choose_format(fs))

    def test_merge_takes_720_h264_with_aac(self):
        self.assertEqual(ytcore.choose_format(YOUTUBE, 720, allow_merge=True), "298+140")
        self.assertEqual(ytcore.choose_format(YOUTUBE, 480, allow_merge=True), "18")  # 134 is no taller than 18

    def test_merge_keeps_muxed_when_no_taller(self):
        fs = [f for f in YOUTUBE if f["format_id"] not in ("136", "298", "137")]
        self.assertEqual(ytcore.choose_format(fs, 720, allow_merge=True), "18")

    def test_merge_takes_opus_when_no_aac(self):
        fs = [f for f in YOUTUBE if not f["format_id"].startswith(("139", "140"))]
        self.assertEqual(ytcore.choose_format(fs, 720, allow_merge=True), "298+251")

    def test_drm_is_skipped(self):
        self.assertIsNone(ytcore.choose_format([fmt("18", "avc1", "mp4a", 360, has_drm=True)]))

    def test_fallback_string(self):
        self.assertEqual(ytcore.fallback_format(720), "18/best[vcodec^=avc1][acodec^=mp4a][height<=720]")


class Urls(unittest.TestCase):
    def test_search_target(self):
        self.assertEqual(ytcore.search_target("  nasa   launch ", 6), "ytsearch6:nasa launch")
        self.assertEqual(ytcore.search_target("x", 500), "ytsearch50:x")
        self.assertEqual(ytcore.search_target("https://youtu.be/dQw4w9WgXcQ", 6), "https://youtu.be/dQw4w9WgXcQ")

    def test_query_cannot_be_an_option(self):
        self.assertEqual(ytcore.clean_query("--exec rm"), "exec rm")
        self.assertEqual(len(ytcore.clean_query("a" * 1000)), ytcore.MAX_QUERY)
        with self.assertRaises(ValueError):
            ytcore.search_target(" -- ", 6)

    def test_watch_and_thumb(self):
        self.assertEqual(ytcore.watch_url("dQw4w9WgXcQ"), "https://www.youtube.com/watch?v=dQw4w9WgXcQ")
        self.assertEqual(ytcore.thumb_source("dQw4w9WgXcQ"), "https://i.ytimg.com/vi/dQw4w9WgXcQ/mqdefault.jpg")
        for bad in ("", "short", "dQw4w9WgXcQ/../x", "../../etc/pass"):
            with self.assertRaises(ValueError):
                ytcore.watch_url(bad)

    def test_channel_search_url(self):
        self.assertEqual(ytcore.channel_search_url("nasa space"),
                         "https://www.youtube.com/results?search_query=nasa+space&sp=EgIQAg%3D%3D")

    def test_channel_direct(self):
        self.assertEqual(ytcore.channel_videos_url("@NASA"), "https://www.youtube.com/@NASA/videos")
        self.assertEqual(ytcore.channel_videos_url("https://www.youtube.com/@NASA/shorts"),
                         "https://www.youtube.com/@NASA/videos")
        cid = "UC" + "a" * 22
        self.assertEqual(ytcore.channel_videos_url(f"https://youtube.com/channel/{cid}"),
                         f"https://www.youtube.com/channel/{cid}/videos")
        self.assertIsNone(ytcore.channel_videos_url("nasa"))

    def test_channel_alias(self):
        aliases = {"Space Videos": "@NASA", "cooking": "https://www.youtube.com/@SomeCook"}
        self.assertEqual(ytcore.channel_videos_url("space videos", aliases), "https://www.youtube.com/@NASA/videos")
        self.assertEqual(ytcore.channel_videos_url("Cooking", aliases), "https://www.youtube.com/@SomeCook/videos")

    def test_channel_search_line(self):
        cid = "UC" + "b" * 22
        line = f"{cid}\tNASA\thttps://www.youtube.com/channel/{cid}\n"
        self.assertEqual(ytcore.parse_channel_line(line), (f"https://www.youtube.com/channel/{cid}/videos", "NASA"))
        self.assertEqual(ytcore.parse_channel_line(f"{cid}\tNA\tNA"), (f"https://www.youtube.com/channel/{cid}/videos", ""))
        self.assertEqual(ytcore.parse_channel_line("garbage\n"), (None, ""))


class Listing(unittest.TestCase):
    def test_parse_list(self):
        out = "\n".join([
            "WARNING: something",
            "dQw4w9WgXcQ\tA title\tA channel\t20250102\t212.0\tnot_live\tNA",
            "aaaaaaaaaaa\tLive now\tCh\tNA\tNA\tis_live\tNA",
            "bbbbbbbbbbb\tNA\tNA\tNA\tNA\tNA\t1735800000",
            "bad\tTitle",
            "ccccccccccc\tThird\tCh\t\t60\t\t",
        ])
        res = ytcore.parse_list(out, 6)
        self.assertEqual([r["vid"] for r in res], ["dQw4w9WgXcQ", "bbbbbbbbbbb", "ccccccccccc"])
        self.assertEqual(res[0]["udate"], "20250102")
        self.assertEqual(res[0]["duration"], 212)
        self.assertEqual(res[1]["title"], "bbbbbbbbbbb")
        self.assertEqual(res[1]["channel"], "")
        self.assertEqual(res[1]["ts"], 1735800000)
        self.assertEqual(len(ytcore.parse_list(out, 1)), 1)


class Text(unittest.TestCase):
    def test_tile_title(self):
        self.assertEqual(ytcore.tile_title("  Rocket \U0001F680  launch ✨ "), "Rocket launch")

    def test_duration(self):
        self.assertEqual(ytcore.pretty_duration(0), "")
        self.assertEqual(ytcore.pretty_duration(65), "1:05")
        self.assertEqual(ytcore.pretty_duration(3725), "1:02:05")

    def test_dates(self):
        now = datetime.datetime(2026, 6, 15, 12, 0).timestamp()
        self.assertEqual(ytcore.pretty_date(now - 30, now=now), "1 min ago")
        self.assertEqual(ytcore.pretty_date(now - 5 * 3600, now=now), "5 hr ago")
        self.assertEqual(ytcore.pretty_date(now - 3 * 86400, now=now), "3 days ago")
        self.assertEqual(ytcore.pretty_date(datetime.datetime(2026, 3, 4).timestamp(), now=now), "Mar 4")
        self.assertEqual(ytcore.pretty_date(0, "20251230", now=now), "Dec 30, 2025")
        self.assertEqual(ytcore.pretty_date(0, "20260614", now=now), "Yesterday")
        self.assertEqual(ytcore.pretty_date(0, "", now=now), "")


class Clients(unittest.TestCase):
    def test_lan_only(self):
        for ok in ("127.0.0.1", "192.168.1.20", "10.1.2.3", "172.17.0.1", "::1", "fd00::5",
                   "::ffff:192.168.1.9", "fe80::1%eth0"):
            self.assertTrue(ytcore.client_allowed(ok), ok)
        for bad in ("8.8.8.8", "100.100.1.1", "2001:4860::1", "", "nonsense"):
            self.assertFalse(ytcore.client_allowed(bad), bad)

    def test_extra_networks(self):
        nets = ytcore.parse_nets("100.64.0.0/10, 203.0.113.0/24")
        self.assertEqual(nets[0], ipaddress.ip_network("100.64.0.0/10"))
        self.assertTrue(ytcore.client_allowed("100.100.1.1", nets))
        self.assertFalse(ytcore.client_allowed("1.1.1.1", nets))


class Searches(unittest.TestCase):
    def items(self, k):
        return [{"vid": "v%010d" % i, "title": f"t{i}"} for i in range(k)]

    def test_ids_are_unique_and_slots_alternate(self):
        tokens = iter(["aaaaaa", "aaaaaa", "bbbbbb", "BAD!", "cccccc"])
        st = ytcore.SearchStore(keep=4, token=lambda: next(tokens))
        s1 = st.add("q1", "search", self.items(3))
        s2 = st.add("q2", "search", self.items(3))
        s3 = st.add("q3", "channel", self.items(3))
        self.assertEqual([s1.id, s2.id, s3.id], ["aaaaaa", "bbbbbb", "cccccc"])
        self.assertEqual([s1.slot, s2.slot, s3.slot], ["a", "b", "a"])

    def test_lookup_by_id_slot_and_newest(self):
        st = ytcore.SearchStore(keep=3)
        s1 = st.add("q1", "search", self.items(2))
        s2 = st.add("q2", "search", self.items(2))
        s3 = st.add("q3", "search", self.items(2))
        self.assertIs(st.get(""), s3)
        self.assertIs(st.get("a"), s3)
        self.assertIs(st.get("B"), s2)
        self.assertIs(st.get(s1.id), s1)
        self.assertIsNone(st.get("../a"))
        self.assertIsNone(st.get("zzzzzzzz"))

    def test_old_searches_expire(self):
        st = ytcore.SearchStore(keep=2)
        s1 = st.add("q1", "search", self.items(2))
        st.add("q2", "search", self.items(2))
        st.add("q3", "search", self.items(2))
        self.assertIsNone(st.get(s1.id))

    def test_empty_store(self):
        st = ytcore.SearchStore()
        self.assertIsNone(st.get(""))
        self.assertIsNone(st.get("a"))

    def test_items_and_next(self):
        st = ytcore.SearchStore()
        s = st.add("q", "search", self.items(3))
        self.assertIsNone(s.item(0))
        self.assertEqual(s.item(3)["title"], "t2")
        self.assertIsNone(s.item(4))
        self.assertEqual(s.next_n(), 1)
        s.last = 3
        self.assertIsNone(s.next_n())
        self.assertEqual(s.thumb_path(2), f"/thumb/{s.id}/2.jpg")


class KidsAndMore(unittest.TestCase):
    def test_list_carries_channel_and_place(self):
        line = "abcdefghijk\tA title\tNASA\t20261101\t60\tnot_live\t1761955200\tUCLA_DiR1FfKNvjuUpBHmylQ\t7"
        it = ytcore.parse_list(line, 6)[0]
        self.assertEqual((it["cid"], it["idx"]), ("UCLA_DiR1FfKNvjuUpBHmylQ", 7))
        old = "abcdefghijk\tA title\tNASA\t\t\t\t"   # fewer fields: still read
        self.assertEqual((ytcore.parse_list(old, 6)[0]["cid"], ytcore.parse_list(old, 6)[0]["idx"]), ("", 0))

    def test_channel_search_target(self):
        self.assertEqual(ytcore.channel_search_target("https://www.youtube.com/@NASA/videos", "moon  landing"),
                         "https://www.youtube.com/@NASA/search?query=moon%20landing")

    def test_merge_round(self):
        a = [{"vid": v} for v in ("a1", "a2", "a3")]
        b = [{"vid": v} for v in ("b1", "a2", "b3")]
        got = [x["vid"] for x in ytcore.merge_round([a, b], 0, 10)]
        self.assertEqual(got, ["a1", "b1", "a2", "a3", "b3"])  # one from each in turn, no repeats
        self.assertEqual([x["vid"] for x in ytcore.merge_round([a, b], 2, 2)], ["a2", "a3"])
        self.assertEqual(ytcore.merge_round([[], []], 0, 6), [])

    def test_seen_carries_over(self):
        store = ytcore.SearchStore()
        first = store.add("q", "search", [{"vid": "a"}, {"vid": "b"}])
        more = store.add("q", "search", [{"vid": "c"}], seen=first.seen)
        self.assertEqual(more.seen, {"a", "b", "c"})

    def test_search_offset(self):
        store = ytcore.SearchStore()
        s = store.add("q", "search", [{"vid": "x"}], offset=6)
        self.assertEqual(s.offset, 6)
        self.assertEqual(store.add("q", "search", [{"vid": "x"}]).offset, 0)


class Configure(unittest.TestCase):
    def test_dashboard(self):
        y = configure.dashboard_yaml("http://192.168.0.2:8099", 6)
        self.assertEqual(y.count("type: picture"), 12)
        self.assertEqual(y.count("type: grid"), 6)
        self.assertIn("image: http://192.168.0.2:8099/thumb/b/6.jpg", y)
        self.assertIn("data: { n: 5, slot: a }", y)
        self.assertIn("perform_action: script.techo5_yt_close", y)

    def test_fill(self):
        text = "u: http://RESOLVER_HOST:8099/x\nn: yt_node('my_show')\nd: yt-picker\npicker_timeout: 60\nkeep: my_show_x yt-picker-2\n"
        out = configure.fill(text, "http://10.0.0.5:9000", "kitchen_show", "yt-tiles", 90)
        self.assertIn("u: http://10.0.0.5:9000/x", out)
        self.assertIn("yt_node('kitchen_show')", out)
        self.assertIn("d: yt-tiles", out)
        self.assertIn("picker_timeout: 90", out)
        self.assertIn("keep: my_show_x yt-picker-2", out)

    def test_args(self):
        configure.check_args("http://192.168.0.2:8099", "kitchen_show", "yt-picker", 6, 60)
        for bad in (("ftp://x", "a", "yt-picker", 6, 60), ("http://x/y", "a", "yt-picker", 6, 60),
                    ("http://x", "Kitchen Show", "yt-picker", 6, 60), ("http://x", "a", "picker", 6, 60),
                    ("http://x", "a", "yt-picker", 0, 60), ("http://x", "a", "yt-picker", 6, 5)):
            with self.assertRaises(ValueError):
                configure.check_args(*bad)

    def test_shipped_dashboard_is_current(self):
        with open(os.path.join(configure.SRC, "dashboard", "yt-picker.yaml"), encoding="utf-8") as f:
            self.assertEqual(f.read(), configure.dashboard_yaml(configure.DEFAULT_RESOLVER, 6))


if __name__ == "__main__":
    unittest.main()
