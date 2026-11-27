"""Kids mode and "more results" in the resolver, with yt-dlp replaced: no network."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "resolver"))
import yt_resolver as r  # noqa: E402

ALIASES = {"space": "https://www.youtube.com/@NASA", "bluey": "@BlueyOfficialChannel"}


def fake_list(target, n, start=0, timeout=45):
    """Two results per target, named after it, so a test can see which targets were asked; a
    channel's search also shows a video of another channel's (from one of its playlists)."""
    tag = target.split("/")[3] if target.startswith("https://") else target
    items = [{"vid": f"{tag}-{i}", "title": f"{tag} {i}", "channel": tag, "cid": "id" + tag, "idx": i + 1}
             for i in range(start, start + 2)]
    if "/search?query=" in target:
        items.insert(1, {"vid": "stranger", "title": "not theirs", "channel": "Other", "cid": "idOther", "idx": 9})
    return items[:n], ""


class Kids(unittest.TestCase):
    def setUp(self):
        for p in (mock.patch.object(r, "load_aliases", lambda: dict(ALIASES)),
                  mock.patch.object(r, "list_target", side_effect=fake_list),
                  mock.patch.object(r, "channel_id", lambda url: "id" + url.split("/")[3]),
                  mock.patch.object(r, "find_channel", lambda q: ("https://www.youtube.com/@Other/videos", "Other"))):
            p.start()
            self.addCleanup(p.stop)

    def kids(self, on):
        p = mock.patch.object(r, "KIDS_MODE", on)
        p.start()
        self.addCleanup(p.stop)

    def test_search_looks_only_in_the_channels(self):
        self.kids(True)
        items, err, _ = r.results("search", "moon", 0, 6)
        self.assertEqual(err, "")
        self.assertEqual({it["channel"] for it in items}, {"@NASA", "@BlueyOfficialChannel"})
        self.assertNotIn("stranger", [it["vid"] for it in items])  # another channel's video is dropped

    def test_a_channel_that_cannot_be_read_gives_nothing_of_its_own(self):
        self.kids(True)
        with mock.patch.object(r, "channel_id", lambda url: "" if "NASA" in url else "id" + url.split("/")[3]):
            items, err, _ = r.results("search", "moon", 0, 6)
        self.assertEqual({it["channel"] for it in items}, {"@BlueyOfficialChannel"})

    def test_one_slow_channel_does_not_fail_the_search(self):
        self.kids(True)
        def slow(target, n, start=0, timeout=45):
            if "NASA" in target:
                raise r.subprocess.TimeoutExpired("yt-dlp", timeout)
            return fake_list(target, n, start, timeout)
        with mock.patch.object(r, "list_target", side_effect=slow):
            items, _, _ = r.results("search", "moon", 0, 6)
        self.assertEqual({it["channel"] for it in items}, {"@BlueyOfficialChannel"})

    def test_an_address_is_refused(self):
        self.kids(True)
        items, err, _ = r.results("search", "https://www.youtube.com/watch?v=abcdefghijk", 0, 6)
        self.assertEqual(items, [])
        self.assertIn("kids mode", err)

    def test_a_channel_not_listed_is_refused(self):
        self.kids(True)
        items, err, _ = r.results("channel", "@SomethingElse", 0, 6)
        self.assertEqual(items, [])
        self.assertIn("kids mode", err)
        items, err, _ = r.results("channel", "space", 0, 6)
        self.assertTrue(items and not err)

    def test_no_channels_listed(self):
        self.kids(True)
        with mock.patch.object(r, "load_aliases", lambda: {}):
            items, err, _ = r.results("search", "moon", 0, 6)
        self.assertEqual(items, [])
        self.assertIn("no channels", err)

    def test_off_searches_everything(self):
        self.kids(False)
        items, _, _ = r.results("search", "moon", 0, 6)
        self.assertTrue(items[0]["vid"].startswith("ytsearch"))
        _, _, name = r.results("channel", "@SomethingElse", 0, 6)
        self.assertEqual(name, "Other")

    def test_more_starts_after(self):
        self.kids(False)
        items, _, _ = r.results("search", "moon", 6, 6)
        self.assertTrue(items[0]["vid"].endswith("-6"))

    def test_more_goes_on_after_what_yt_dlp_listed(self):
        # Entries 1 to 8 listed, two lives left out: six used, and more starts after entry 8.
        self.kids(False)
        used = [{"vid": f"v{i}", "idx": i} for i in (1, 2, 4, 5, 7, 8)]
        self.assertEqual(r.next_start("search", 0, used), 8)
        self.assertEqual(r.next_start("search", 8, [{"vid": "x"}]), 9)   # no numbers: counted
        self.kids(True)
        self.assertEqual(r.next_start("search", 6, used), 12)            # kids: the merged list's count


if __name__ == "__main__":
    unittest.main()
