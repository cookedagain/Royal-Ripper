"""sites tests (split out of tests/test_royalripper.py, step 13)."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

import tests.suite_tools

from tests._common import (  # noqa: F401
    LICENCE,
    MANIFEST,
    SEASON_PAGE,
    SHOW_PAGE,
    contextlib,
    json,
    mock,
    os,
    re,
    ripper,
    rr,
    tempfile,
    time,
    unittest,
    urllib,
)


def _holders(name):
    """Every loaded module (royalripper + ripper*) carrying `name` as an attribute."""
    import sys as _s
    objs = []
    for modname, m in list(_s.modules.items()):
        if modname == "royalripper" or modname == "ripper" or modname.startswith("ripper."):
            if hasattr(m, name):
                objs.append(m)
    return objs


def everywhere(name, value):
    """Bind name=value on royalripper and every ripper module that carries the
    name. The split imports helpers by value, so a fake must reach every module
    whose code reads it (what the old shared-namespace patching did for free).
    Returns the restore callable for addCleanup."""
    objs = _holders(name)
    seen, uniq = set(), []
    for o in objs:
        if id(o) not in seen:
            seen.add(id(o))
            uniq.append(o)
    saved = [(o, getattr(o, name)) for o in uniq]
    for o in uniq:
        setattr(o, name, value)

    def restore():
        for o, v in saved:
            setattr(o, name, v)
    return restore


class SbsLdJsonTests(unittest.TestCase):
    SHOW_PAGE = ('<html><script type="application/ld+json">{"mainEntity":{"@type":"TVSeries",'
                 '"name":"Alone Australia","url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia",'
                 '"containsSeason":['
                 '{"@type":"TVSeason","name":"Season 1","episode":['
                 '{"@type":"TVEpisode","name":"The Drop",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-1/'
                 'alone-australia-s1-ep1/2172633667829"},'
                 '{"@type":"TVEpisode","name":"Fired Up",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-1/'
                 'alone-australia-s1-ep2/2172633667830"}]},'
                 '{"@type":"TVSeason","name":"Season 2","episode":['
                 '{"@type":"TVEpisode","name":"Episode 1",'
                 '"url":"https://www.sbs.com.au/ondemand/tv-series/alone-australia/season-2/'
                 'alone-australia-s2-ep1/2314829379964"}]}]}}</script></html>')
    UNSEASONED = ('<html><script type="application/ld+json">{"mainEntity":{"@type":"TVSeries",'
                  '"name":"Insight","episode":['
                  '{"@type":"TVEpisode","name":"The Big Picture",'
                  '"url":"https://www.sbs.com.au/ondemand/tv-program/insight/2449014339963"},'
                  '{"@type":"TVEpisode","name":"Short one",'
                  '"url":"https://www.sbs.com.au/ondemand/tv-program/insight/2449"}]}}'
                  '</script></html>')

    def patch_open(self, fake):
        saved = ripper.sites.open_site
        self.addCleanup(setattr, ripper.sites, "open_site", saved)
        ripper.sites.open_site = fake

    def patch_api(self, fake):
        saved = ripper.sites._api_json
        self.addCleanup(setattr, ripper.sites, "_api_json", saved)
        ripper.sites._api_json = fake

    def fake_page(self, body, calls):
        def fake(req, timeout=15):
            calls.append(req)
            return contextlib.nullcontext(type("R", (), {
                "read": lambda self: body.encode("utf-8"),
                "headers": {}})())
        return fake

    def test_episodes_come_off_the_show_pages_ldjson(self):
        """SBS retired the catalogue API (404) with their React site move - the show
        page's ld+json carries the same season tree with the same mpx ids."""
        calls, api_calls = [], []
        self.patch_api(lambda *a, **k: api_calls.append(a) or (_ for _ in ()).throw(
            AssertionError("the dead catalogue API was called")))
        self.patch_open(self.fake_page(self.SHOW_PAGE, calls))
        got = ripper.sites.sbs_episodes("tv-series", "alone-australia")
        self.assertEqual(got, [
            ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829"),
            ("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830"),
            ("Episode 1", "https://www.sbs.com.au/ondemand/video/2314829379964")])
        self.assertEqual(len(calls), 1)
        self.assertEqual(api_calls, [])  # never touches the retired API

    def test_the_show_page_wants_the_full_browser_header_set(self):
        calls = []
        self.patch_api(lambda *a, **k: None)
        self.patch_open(self.fake_page(self.SHOW_PAGE, calls))
        ripper.sites.sbs_episodes("tv-series", "alone-australia")
        lower = {k.lower(): v for k, v in calls[0].headers.items()}  # urllib title-cases
        self.assertIn("user-agent", lower)
        self.assertIn("accept", lower)
        self.assertIn("accept-language", lower)
        self.assertNotIn("accept-encoding", lower)  # urllib can't decompress brotli

    def test_unseasoned_shows_list_their_episodes_too(self):
        calls = []
        self.patch_api(lambda *a, **k: None)
        self.patch_open(self.fake_page(self.UNSEASONED, calls))
        got = ripper.sites.sbs_episodes("tv-program", "insight")
        # the short id fails the 10-14 digit guard; the real one stays
        self.assertEqual(got, [("The Big Picture", "https://www.sbs.com.au/ondemand/video/2449014339963")])

    def test_the_retired_catalogue_api_still_serves_as_the_fallback(self):
        calls = []
        self.patch_open(self.fake_page("<html><no ld+json here></html>", calls))

        def fake_api(url, headers=None, timeout=20):
            if "content-search" in url:
                return {"items": [{"entityType": "TV_SERIES", "slug": "alone-australia",
                                   "id": "f14d19b4-0000", "title": "Alone Australia"}]}
            return {"seasons": [{"episodes": [
                {"title": "The Drop", "mpxMediaID": 2172633667829},
                {"title": "Fired Up", "mpxMediaID": 2172633667830}]}]}

        self.patch_api(fake_api)
        got = ripper.sites.sbs_episodes("tv-series", "alone-australia")
        self.assertEqual(got, [
            ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829"),
            ("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830")])

    def test_search_sbs_maps_the_kinds_and_flags_the_live_channel(self):
        def fake(url, headers=None, timeout=15):
            self.assertIn("content-search", url)
            return {"items": [
                {"entityType": "NEWS_SERIES", "slug": "insight", "id": "u1", "title": "Insight"},
                {"entityType": "TV_PROGRAM", "slug": "insight", "id": "u2", "title": "Insight",
                 "liveStream": True},
                {"entityType": "TV_SERIES", "slug": "alone-australia", "id": "u3",
                 "title": "Alone Australia"},
                {"entityType": "MOVIE", "slug": "coherence", "id": "u4", "title": "Coherence"}]}

        self.patch_api(fake)
        got = ripper.sites.search_sbs("insight")
        self.assertEqual(got, [
            ("Insight", "https://www.sbs.com.au/ondemand/news-series/insight"),
            ("Insight (live channel)", "https://www.sbs.com.au/ondemand/tv-program/insight"),
            ("Alone Australia", "https://www.sbs.com.au/ondemand/tv-series/alone-australia"),
            ("Coherence", "https://www.sbs.com.au/ondemand/movie/coherence")])

    def test_sbs_episodes_prefers_the_series_when_a_fast_channel_shares_the_slug(self):
        calls = []

        def fake(url, headers=None, timeout=15):
            calls.append(url)
            if "content-search" in url:
                return {"items": [
                    {"entityType": "TV_PROGRAM", "slug": "insight", "id": "chan-1", "liveStream": True},
                    {"entityType": "NEWS_SERIES", "slug": "insight", "id": "ser-1"}]}
            if "/news-series/ser-1" in url:
                return {"seasons": [{"episodes": [
                    {"title": "The Final Straw", "mpxMediaID": 2514210883666},
                    {"title": "Red Flags", "mpxMediaID": 2513440835610}]}]}
            return {"featured": {"mpxMediaID": "2449014339963", "title": "Insight"}}  # channel preview

        self.patch_api(fake)
        self.patch_open(self.fake_page("<html><no ld+json here></html>", calls))
        got = ripper.sites.sbs_episodes("tv-program", "insight", lambda t: None)
        self.assertEqual(got, [
            ("The Final Straw", "https://www.sbs.com.au/ondemand/video/2514210883666"),
            ("Red Flags", "https://www.sbs.com.au/ondemand/video/2513440835610")])
        self.assertEqual(calls[-1], "https://catalogue.pr.sbsod.com/news-series/ser-1")
        self.assertNotIn("https://catalogue.pr.sbsod.com/tv-programs/chan-1", calls)


class SbsLeavingTests(unittest.TestCase):
    """sbs_leaving: the catalogue read that gives a watch check each episode's
    availability end - the only place SBS publishes per-episode leaving dates
    (the ld+json route sbs_episodes reads doesn't carry them)."""

    def test_the_catalogue_gives_each_episode_its_leaving_date(self):
        def fake_api(url, headers=None, timeout=15):
            if "content-search" in url:
                return {"items": [{"slug": "the-dry", "id": "UUID1", "entityType": "TV_SERIES"},
                                   {"slug": "other-show", "id": "UUID9", "entityType": "TV_SERIES"}]}
            if "tv-series/UUID1" in url:
                return {"seasons": [{"episodes": [
                    {"mpxMediaID": "111222333444", "availability": {"start": "2026-01-01T00:00:00Z",
                                                                    "end": "2026-12-20T00:00:00Z"}},
                    {"mpxMediaID": "222222333444"},  # the site hasn't dated this one
                    {"title": "No id", "availability": {"end": "2026-12-19T00:00:00Z"}},
                    {"mpxMediaID": "not-an-id", "availability": {"end": "2026-12-18T00:00:00Z"}}]}]}
            return {}  # the other shapes hold nothing for this show
        saved = ripper.sites._api_json
        self.addCleanup(setattr, ripper.sites, "_api_json", saved)
        ripper.sites._api_json = fake_api
        self.assertEqual(ripper.sites.sbs_leaving("tv-series", "the-dry"),
                         {"111222333444": "2026-12-20T00:00:00Z"})
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"items": []}
        self.assertEqual(ripper.sites.sbs_leaving("tv-series", "the-dry"), {})  # the catalogue doesn't know it
        def dead(url, headers=None, timeout=15):
            raise urllib.error.URLError("no connection")
        ripper.sites._api_json = dead
        self.assertEqual(ripper.sites.sbs_leaving("tv-series", "the-dry"), {})  # a failed read: unlisted


class SevenRenditionsTests(unittest.TestCase):
    def behaviour_url(self, behaviour):
        return ("https://manifest.prod.boltdns.net/dash/live-baseurl/bccenc/x/manifest.mpd"
                "?behavior_id=" + behaviour)

    def test_passthrough_off_7plus(self):
        m = self.behaviour_url("site")
        self.assertEqual(rr.seven_renditions(m, "https://9now.com.au/x"), m)

    def test_rewrites_to_the_browser_behaviour(self):
        m = self.behaviour_url("site")
        want = m.replace("behavior_id=", "behavior_id=" + rr.SEVEN_BROWSER_BEHAVIOUR, 1)
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), want)

    def test_keeps_an_existing_browser_behaviour(self):
        m = self.behaviour_url(rr.SEVEN_BROWSER_BEHAVIOUR)
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), m)

    def test_keeps_non_enc_manifests_untouched(self):
        m = "https://manifest.prod.boltdns.net/dash/plain/x/manifest.mpd?behavior_id=site"
        self.assertEqual(rr.seven_renditions(m, "https://7plus.com.au/show"), m)

class TenSeasonTests(unittest.TestCase):
    """Opt-in: a pasted 10 episode link queues its whole season (ten_season_of)."""

    def test_canonical_episode_link(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog"),
            "https://10.com.au/wonderland/episodes/season-2")

    def test_share_link_junk_is_dropped(self):
        for url in ("https://10.com.au/wonderland/episodes/season-2/episode-6/tpv260715msfog?cmp=share",
                    "https://10.com.au/wonderland/episodes/season-2/tpv260715msfog#top",
                    "https://10.com.au/wonderland/episodes/season-2/extra/still/junk"):
            self.assertEqual(ripper.sites.ten_season_of(url),
                             "https://10.com.au/wonderland/episodes/season-2", url)

    def test_uppercase_paths_are_normalised(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://10.com.au/Wonderland/Episodes/Season-2/Episode-6/Tpv260715MsFog"),
            "https://10.com.au/wonderland/episodes/season-2")

    def test_old_10play_host_maps_to_10(self):
        self.assertEqual(
            ripper.sites.ten_season_of("https://www.10play.com.au/wonderland/episodes/season-1/episode-1/tpv111111aaaaa"),
            "https://10.com.au/wonderland/episodes/season-1")

    def test_season_pages_and_shows_are_left_alone(self):
        for url in ("https://10.com.au/wonderland/episodes/season-2",
                    "https://10.com.au/wonderland/episodes/season-2/",
                    "https://10.com.au/wonderland",
                    "https://10.com.au/wonderland/episodes",
                    "https://10.com.au/live",
                    "https://10.com.au/wonderland/episodes/2024/episode-6/tpv260715msfog",
                    "https://7plus.com.au/home-and-away/episodes/season-2/episode-6"):
            self.assertIsNone(ripper.sites.ten_season_of(url), url)

    def test_schemeless_and_www_forms(self):
        self.assertEqual(
            ripper.sites.ten_season_of("www.10.com.au/wonderland/episodes/season-3/episode-1/tpv260715kbidu"),
            "https://10.com.au/wonderland/episodes/season-3")

class ShowListingTests(unittest.TestCase):
    """The show-page readers added so search results and channel tests can list episodes."""

    def setUp(self):
        self._saved = (ripper.sites._api_json, ripper.net.fetch_text)
        for name, fn in zip(("sites._api_json", "net.fetch_text"), self._saved):
            mod, _, attr = name.rpartition(".")
            obj = getattr(ripper, mod)
            self.addCleanup(setattr, obj, attr, fn)

    # -- routing ------------------------------------------------------------
    def test_show_urls_route_to_their_reader(self):
        for rx, url in ((ripper.sites.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away"),
                        (ripper.sites.SEVENPLUS_SHOW, "http://7plus.com.au/big-brother/"),
                        (ripper.sites.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-series/alone-australia"),
                        (ripper.sites.IVIEW_SHOW, "https://iview.abc.net.au/show/gardening-australia")):
            self.assertRegex(url, rx, url)

    def test_episode_urls_do_not_route(self):
        for rx, url in ((ripper.sites.SEVENPLUS_SHOW, "https://7plus.com.au/home-and-away?episode-id=HAAW39-100"),
                        (ripper.sites.NINENOW_SHOW, "https://www.9now.com.au/a-current-affair/season-2026/episode-266"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/video/2449014339963"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand/tv-program/insight/2449014339963"),
                        (ripper.sites.IVIEW_SHOW, "https://iview.abc.net.au/video/RA2505V016S00"),
                        (ripper.sites.SBS_SHOW, "https://www.sbs.com.au/ondemand")):
            self.assertIsNone(rx.search(url), url)

    def test_index_pages_yield_empty_lists_not_crashes(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: (_ for _ in ()).throw(OSError("404"))
        self.assertEqual(ripper.sites.sevenplus_episodes("shows", lambda t: None), [])

    # -- 7plus --------------------------------------------------------------
    def test_sevenplus_episodes_from_cdn_content(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "title": "Home and Away", "items": [
                {"title": "Ep 2 - 03 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-104"}},
                {"title": "Ep 1 - 02 Dec", "contentLink": {"url": "/home-and-away?episode-id=HAAW39-103"}},
                {"title": "dup", "contentLink": "/home-and-away?episode-id=HAAW39-104"},
                {"title": "no id", "contentLink": "/home-and-away"},
            ]}
        eps = ripper.sites.sevenplus_episodes("home-and-away", lambda t: None)
        self.assertEqual([e[1] for e in eps],
                         ["https://7plus.com.au/home-and-away?episode-id=HAAW39-104",
                          "https://7plus.com.au/home-and-away?episode-id=HAAW39-103"])
        self.assertEqual(eps[0][0], "Ep 2 - 03 Dec")

    def test_sevenplus_survives_a_failed_fetch(self):
        def boom(url, headers=None, timeout=15):
            raise OSError("offline")
        ripper.sites._api_json = boom
        logs = []
        self.assertEqual(ripper.sites.sevenplus_episodes("x", logs.append), [])
        self.assertTrue(logs)

    # -- 9Now ---------------------------------------------------------------
    def test_ninenow_episodes_from_tv_series_api(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "data": {"getTvSeriesPage": {"sections": {"content": {"tabs": [{"cards": [
                {"primaryTitle": {"metadata": [{"text": "Saturday 5 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-266"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Friday 4 December"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "my-show/season-2026/episode-265"}}]}]},
                {"primaryTitle": {"metadata": [{"text": "Stray slug"}]},
                 "primaryActions": [{"onClick": [{"data": {"a": "other-show/season-1/episode-1"}}]}]},
            ]}]}}}}}
        eps = ripper.sites.ninenow_episodes("my-show", lambda t: None)
        self.assertEqual(eps, [("Saturday 5 December", "https://www.9now.com.au/my-show/season-2026/episode-266"),
                               ("Friday 4 December", "https://www.9now.com.au/my-show/season-2026/episode-265")])

    def test_ninenow_finds_slugs_outside_cards(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {
            "misc": {"latest": "my-show/season-3/episode-9"}}
        eps = ripper.sites.ninenow_episodes("my-show", lambda t: None)
        self.assertEqual(eps, [("episode-9", "https://www.9now.com.au/my-show/season-3/episode-9")])

    # -- SBS ----------------------------------------------------------------
    def test_sbs_episodes_via_search_then_catalogue(self):
        calls = []

        def fake(url, headers=None, timeout=15):
            calls.append(url)
            if "content-search" in url:
                self.assertEqual(headers.get("x-api-key"), ripper.sites.SBS_API_KEY)
                return {"items": [{"entityType": "TV_SERIES", "slug": "my-show", "id": "uuid-1"},
                                  {"entityType": "TV_SERIES", "slug": "not-it", "id": "uuid-2"}]}
            return {"seasons": [{"episodes": [{"mpxMediaID": 2172633667830, "title": "Fired Up"},
                                              {"mpxMediaID": 2172633667831, "title": "Unforced Error"}]},
                                {"episodes": [{"mpxMediaID": 2172633667829, "title": "The Drop"}]}]}

        ripper.sites._api_json = fake
        eps = ripper.sites.sbs_episodes("tv-series", "my-show", lambda t: None)
        self.assertEqual(eps, [("Fired Up", "https://www.sbs.com.au/ondemand/video/2172633667830"),
                               ("Unforced Error", "https://www.sbs.com.au/ondemand/video/2172633667831"),
                               ("The Drop", "https://www.sbs.com.au/ondemand/video/2172633667829")])
        self.assertEqual(len(calls), 2)
        self.assertIn("/tv-series/uuid-1", calls[1])

    def test_sbs_falls_back_to_tv_programs_for_programmes(self):
        def fake(url, headers=None, timeout=15):
            if "content-search" in url:
                return {"items": [{"entityType": "TV_PROGRAM", "slug": "insight", "id": "uuid-9"}]}
            if "/tv-series/uuid-9" in url:
                raise OSError("404")
            return {"featured": {"mpxMediaID": "2449014339963", "title": "Insight"}}

        ripper.sites._api_json = fake
        logs = []
        eps = ripper.sites.sbs_episodes("tv-program", "insight", logs.append)
        self.assertEqual(eps, [("Insight", "https://www.sbs.com.au/ondemand/video/2449014339963")])

    def test_sbs_returns_empty_for_an_unknown_slug(self):
        ripper.sites._api_json = lambda url, headers=None, timeout=15: {"items": []}
        self.assertEqual(ripper.sites.sbs_episodes("tv-series", "who-is-this", lambda t: None), [])

    # -- iView --------------------------------------------------------------
    def test_iview_show_episodes_scrape_video_ids_and_titles(self):
        ripper.sites.fetch_text = lambda url, headers=None, timeout=30: (
            '<html><a href="/video/RA2505V016S00">1</a><a href="/video/RA2505V015S00">2</a>'
            '<a href="/video/RA2505V014S00">3</a>'
            '<script>{\\"items\\":[{\\"id\\":\\"RA2505V016S00\\",\\"key\\":\\"item-x\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"Episode 16 Helping Hands\\"},'
            '{\\"id\\":\\"RA2505V015S00\\",\\"key\\":\\"item-y\\",'
            '\\"title\\":\\"Gardening Australia\\",\\"subtitle\\":\\"\\"},'
            '{\\"id\\":\\"RA2505V014S00\\",\\"key\\":\\"item-z\\",\\"title\\":\\"Episode 14\\"}]}</script></html>')
        eps = ripper.sites.iview_show_episodes("gardening-australia", lambda t: None)
        self.assertEqual(eps, [("Episode 16 Helping Hands", "https://iview.abc.net.au/video/RA2505V016S00"),
                               ("Gardening Australia", "https://iview.abc.net.au/video/RA2505V015S00"),
                               ("Episode 14", "https://iview.abc.net.au/video/RA2505V014S00")])

    def test_iview_show_deduplicates_video_ids(self):
        ripper.sites.fetch_text = lambda url, headers=None, timeout=30: (
            '<a href="/video/RA1">a</a><a href="/video/RA1">b</a><a href="/video/RA2">c</a>')
        eps = ripper.sites.iview_show_episodes("x", lambda t: None)
        self.assertEqual([e[1] for e in eps],
                         ["https://iview.abc.net.au/video/RA1", "https://iview.abc.net.au/video/RA2"])

class SevenListingTests(unittest.TestCase):
    def test_show_listing_asks_for_the_full_catalogue(self):
        """The CDN's api-version=4.11 payload answered with only the first season
        (Fat Pizza: Back in Business: 4 of its 11 episodes; Home and Away 225 of 453).
        The plain market-id request the engine itself uses returns every season."""
        seen = []

        def fake_api(url, headers=None, timeout=15):
            seen.append(url)
            return {"items": [{"contentLink": {"url": "/x?episode-id=ABC01-001"}, "title": "Episode 1"},
                              {"contentLink": {"url": "/x?episode-id=ABC01-002"}, "title": "Episode 2"}]}

        self.addCleanup(setattr, ripper.sites, "_api_json", ripper.sites._api_json)
        ripper.sites._api_json = fake_api
        eps = ripper.sites.sevenplus_episodes("some-show")
        self.assertEqual(eps, [("Episode 1", "https://7plus.com.au/some-show?episode-id=ABC01-001"),
                               ("Episode 2", "https://7plus.com.au/some-show?episode-id=ABC01-002")])
        q = rr.urllib.parse.unquote(seen[0].split("?", 1)[1])
        self.assertIn("market-id=4", q)
        self.assertNotIn("api-version", q)

class SevenTitleNumberingTests(unittest.TestCase):
    """7plus titles many episodes "Season 2 Episode 5" - a shape yt-dlp reads no
    season/episode from, so the file name landed as S01E00 (a Fat Pizza: Back in
    Business report). The numbers now come straight out of the title."""

    RX = None

    @classmethod
    def setUpClass(cls):
        args = ripper.jobs.build_args(
            "yt-dlp", "https://7plus.com.au/fat-pizza-back-in-business?episode-id=FATP02-005",
            dict(ripper.paths.DEFAULTS))
        cls.rx = args[args.index("--parse-metadata") + 1].split(":", 1)[1]

    def test_the_plain_season_episode_title(self):
        m = re.search(self.rx, "Season 2 Episode 5")
        self.assertEqual((m["season_number"], m["episode_number"]), ("2", "5"))
        self.assertIsNone(m["episode"])  # no name after the numbers

    def test_a_title_with_a_name_and_a_comma(self):
        m = re.search(self.rx, "Season 3, Episode 12: The Big One")
        self.assertEqual((m["season_number"], m["episode_number"], m["episode"]),
                         ("3", "12", "The Big One"))

    def test_other_titles_and_sites_are_untouched(self):
        self.assertIsNone(re.search(self.rx, "The Magic Xylophone"))
        self.assertNotIn("--parse-metadata", ripper.jobs.build_args(
            "yt-dlp", "https://www.sbs.com.au/ondemand/tv-series/some-show", dict(ripper.paths.DEFAULTS)))

    def test_the_helper_gates_on_7plus_only(self):
        # the read phases (read_the_page / _protected_resolve) ride the helper too -
        # the final saved name comes from the read phase's --print filename
        self.assertEqual(len(ripper.jobs.seven_title_args("https://7plus.com.au/x?episode-id=FATP02-005")), 2)
        self.assertEqual(ripper.jobs.seven_title_args("https://www.9now.com.au/some-show"), [])

class WebSearchTitleTests(unittest.TestCase):
    """web_search's title cleanup splits on the real dash/pipe separators."""

    def setUp(self):
        self._saved = ripper.sites.fetch_text
        ripper.sites.fetch_text = lambda url, headers=None, timeout=15: (
            "<item><title>Bluey \u2014 Watch Full Episodes</title>"
            "<link>https://iview.abc.net.au/show/bluey</link></item>"
            "<item><title>Grill&#8217;d &#8211; the story</title>"
            "<link>https://iview.abc.net.au/show/Grilld</link></item>")
        self.addCleanup(setattr, ripper.sites, "fetch_text", self._saved)

    def test_titles_split_on_real_dashes(self):
        self.assertEqual(ripper.sites.web_search("bluey", "ABC iView"), [
            ("Bluey", "https://iview.abc.net.au/show/bluey"),
            ("Grill\u2019d", "https://iview.abc.net.au/show/grilld")])

class TenNewShapeTests(unittest.TestCase):
    """10 rebuilt its episode addresses (/show/sh.../video/tpv...) and stripped the old
    episode and season links off its show and season pages (spotted 2026-12-10 by the AU
    sweep: a December 7 link died with "expired" and the old repair couldn't re-match)."""

    def _pages(self, mapping):
        def fake(url, timeout=30):
            if url not in mapping:
                raise OSError("404: " + url)
            return mapping[url]
        patcher = mock.patch.object(ripper.sites, "_http_text", fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_repair_maps_an_old_link_through_the_new_page(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertEqual(ripper.sites.ten_repair_episode(
            "https://10play.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs"),
            "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261202mopye")

    def test_repair_still_uses_an_old_shape_link_when_the_page_has_one(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026":
                     r'{\"link\":\"/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs\"}'})
        self.assertEqual(ripper.sites.ten_repair_episode(
            "https://10play.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs"),
            "https://10.com.au/big-brother/episodes/season-2026/episode-33/tpv261202kvqrs")

    def test_repair_gives_up_when_the_page_has_no_such_episode(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertIsNone(ripper.sites.ten_repair_episode(
            "https://10.com.au/big-brother/episodes/season-2026/episode-99/tpv999999zzzzz"))

    def test_show_seasons_come_from_the_season_picker_data(self):
        self._pages({"https://10.com.au/api/shows/big-brother": "",
                     "https://10.com.au/big-brother": SHOW_PAGE})
        self.assertEqual(ripper.sites.ten_show_seasons("big-brother"),
                         ["https://10.com.au/big-brother/episodes/season-2026",
                          "https://10.com.au/big-brother/episodes/season-2025"])

    def test_season_episodes_list_new_shape_addresses(self):
        self._pages({"https://10.com.au/big-brother/episodes/season-2026": SEASON_PAGE})
        self.assertEqual(ripper.sites.ten_season_episodes("https://10.com.au/big-brother/episodes/season-2026"),
                         [("Ep.37", "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261207hralg"),
                          ("Ep.33", "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261202mopye")])

    def test_season_episodes_skips_non_season_urls_without_reading(self):
        called = []

        def fake(url, timeout=30):
            called.append(url)
            return SEASON_PAGE
        with mock.patch.object(ripper.sites, "_http_text", fake):
            self.assertEqual(ripper.sites.ten_season_episodes(
                "https://10.com.au/big-brother/sh251001ntbfa/video/tpv261207hralg"), [])
            self.assertEqual(called, [])

class NZSiteTests(unittest.TestCase):
    """TVNZ+ and ThreeNow: URL routing, the NZ connection, and the play-data plumbing."""

    def setUp(self):
        ripper.nz.set_nz_proxy("")
        self.addCleanup(ripper.nz.set_nz_proxy, "")
        ripper.nz._NZ_STREAM_HOSTS.clear()
        self.addCleanup(ripper.nz._NZ_STREAM_HOSTS.clear)

    # -- the NZ connection ----------------------------------------------------
    def test_no_nz_proxy_means_direct(self):
        self.assertIsNone(ripper.nz.nz_proxy_for("https://www.tvnz.co.nz/player/tvepisode/x"))
        self.assertIsNone(rr.proxy_for("https://www.tvnz.co.nz/x"))

    def test_nz_proxy_covers_the_whole_tvnz_chain(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        for url in ("https://www.tvnz.co.nz/player/tvepisode/x",
                    "https://edge-api.tvnz.co.nz/media/content/authorize",
                    "https://rest-prod-tvnz.evergentpd.com/tvnz/getEntitlements",
                    "https://data-store-cdn.cms-api.tvnz.co.nz/content/x"):
            self.assertEqual(rr.proxy_for(url), "socks5://nz:1080", url)

    def test_nz_proxy_leaves_other_sites_alone(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        for url in ("https://www.threenow.co.nz/shows/x/mac_sh_1/mac_2",
                    "https://7plus.com.au/x", "https://evergent.example/x"):
            self.assertIsNone(rr.proxy_for(url), url)

    def test_nz_proxy_covers_stream_hosts_learned_from_authorize(self):
        ripper.nz.set_nz_proxy("socks5://nz:1080")
        ripper.nz._NZ_STREAM_HOSTS.append("vod.example-cdn.net")
        self.assertEqual(rr.proxy_for("https://vod.example-cdn.net/a/b.mpd"), "socks5://nz:1080")
        self.assertIsNone(rr.proxy_for("https://other.example-cdn.net/a.mpd"))

    def test_nz_proxy_beats_the_per_site_table(self):
        ripper.net.set_proxies("tvnz.co.nz http://table:1")
        self.addCleanup(ripper.net.set_proxies, "")
        ripper.nz.set_nz_proxy("http://nz:2")
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/x"), "http://nz:2")
        self.assertEqual(rr.proxy_for("https://threenow.co.nz/x"), None)
        ripper.nz.set_nz_proxy("")
        self.assertEqual(rr.proxy_for("https://www.tvnz.co.nz/x"), "http://table:1")

    def test_nz_proxy_validation(self):
        self.assertTrue(ripper.nz.set_nz_proxy("127.0.0.1:8080"))
        self.assertFalse(ripper.nz.set_nz_proxy("socks5://127.0.0.1:1080"))
        self.assertFalse(ripper.nz.set_nz_proxy(""))
        self.assertEqual(ripper.nz._NZ_PROXY[0], "")

    def test_nz_connection_test_words_an_unset_connection(self):
        self.assertIn("No NZ connection", ripper.nz.nz_connection_test(""))
        self.assertIn("No NZ connection", ripper.nz.nz_connection_test(None))

    # -- URL routing ----------------------------------------------------------
    def test_tvnz_urls_route(self):
        for url in ("https://www.tvnz.co.nz/player/tvepisode/colin-from-accounts-s1-e1-flash",
                    "https://www.tvnz.co.nz/player/tvepisode/shortland-street-s2026-e49-shortland-street"):
            self.assertRegex(url, ripper.nz.TVNZ_EPISODE, url)
        for url in ("https://www.tvnz.co.nz/tvseries/colin-from-accounts",
                    "https://www.tvnz.co.nz/tvseries/shortland-street/"):
            self.assertRegex(url, ripper.nz.TVNZ_SHOW, url)
        self.assertIsNone(ripper.nz.TVNZ_EPISODE.search("https://www.tvnz.co.nz/tvseries/colin-from-accounts"))

    def test_threenow_urls_route(self):
        ep = "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314"
        m = ripper.nz.THREENOW_EPISODE.search(ep)
        self.assertEqual(m.groups(), ("the-blame", "179659", "mac_11890314"))
        m = ripper.nz.THREENOW_EPISODE.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659/mac_9")
        self.assertEqual(m.groups(), ("the-blame", "179659", "mac_9"))
        # newer catalogue ids drop the mac_ prefix entirely (M<digits>-<digits>)
        m = ripper.nz.THREENOW_EPISODE.search(
            "https://www.threenow.co.nz/shows/7-days/episode-19/mac_sh_61183/M112814-671")
        self.assertEqual(m.groups(), ("7-days", "61183", "M112814-671"))
        show = ripper.nz.THREENOW_SHOW.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659")
        self.assertEqual(show.groups(), ("the-blame", "179659"))
        self.assertIsNone(ripper.nz.THREENOW_EPISODE.search("https://www.threenow.co.nz/shows/the-blame/mac_sh_179659"))

    def test_threenow_movies_say_so(self):
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/movies/a-film/mac_123")
        self.assertIn("movies aren't in yet", str(ctx.exception))
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/")
        self.assertIn("not a ThreeNow episode address", str(ctx.exception))

    # -- the device token -----------------------------------------------------
    def test_device_token_signs_the_decoded_secret(self):
        import base64
        import hmac
        secret = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8="  # a made-up register reply
        jwt = ripper.nz._tvnz_device_jwt("1a2b3c4d-5e6f-4a2b-8c9d-0e1f2a3b4c5d", secret)
        head, body, sig = jwt.split(".")
        decode = lambda s: json.loads(base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)))
        self.assertEqual(decode(head), {"alg": "HS256", "typ": "JWT"})
        claims = decode(body)
        self.assertEqual(claims["deviceId"], "1a2b3c4d-5e6f-4a2b-8c9d-0e1f2a3b4c5d")
        self.assertEqual(claims["aud"], "playback-auth-service")
        self.assertEqual(round(claims["exp"] - claims["iat"]), 30)
        msg = ("%s.%s" % (head, body)).encode()
        raw = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
        self.assertTrue(hmac.compare_digest(hmac.new(base64.b64decode(secret), msg,
                                                     ripper.tools.hashlib.sha256).digest(), raw))
        self.assertFalse(hmac.compare_digest(hmac.new(secret.encode(), msg,
                                                      ripper.tools.hashlib.sha256).digest(), raw))

    # -- caption shapes -------------------------------------------------------
    def test_text_tracks_from_every_shape(self):
        one = [{"src": "https://cdn/en.vtt", "srclang": "en", "label": "English", "kind": "captions"}]
        self.assertEqual(ripper.nz._nz_text_tracks("https://cdn/sub.vtt"),
                         [{"src": "https://cdn/sub.vtt", "srclang": "en", "label": "subtitles",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks(["https://cdn/mi.vtt"]),
                         [{"src": "https://cdn/mi.vtt", "srclang": "en", "label": "subtitles",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks({"mi": "https://cdn/mi.vtt"}),
                         [{"src": "https://cdn/mi.vtt", "srclang": "mi", "label": "mi",
                           "kind": "captions"}])
        self.assertEqual(ripper.nz._nz_text_tracks([{"url": "https://cdn/en.vtt", "language": "en-NZ",
                                              "name": "English"}]), one)
        self.assertEqual(ripper.nz._nz_text_tracks([{"src": "https://cdn/en.vtt", "srclang": "en-NZ",
                                              "label": "English"}]), one)
        self.assertEqual(ripper.nz._nz_text_tracks(None), [])
        self.assertEqual(ripper.nz._nz_text_tracks(["ftp://nope"]), [])

    # -- the sign-in state ----------------------------------------------------
    def test_signin_state_needs_an_unexpired_token(self):
        saved = ripper.paths._load_json
        self.addCleanup(setattr, ripper.paths, "_load_json", saved)
        ripper.paths._load_json = lambda path, default: {}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "no")
        ripper.paths._load_json = lambda path, default: {"accessToken": "x", "expiresAt": time.time() - 10}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "no")
        ripper.paths._load_json = lambda path, default: {"accessToken": "x", "expiresAt": time.time() + 3600}
        self.assertEqual(ripper.nz.tvnz_signin_state(), "ready")

    def test_harvest_reads_firefox_localstorage(self):
        import sqlite3
        at = ("eyJhbGciOiJSUzI1NiJ9.eyJleHAiOjE3OTcyMzI1NDh9.SIGNATURE")
        written = {}

        def fake_save(path, data):
            written[path] = data
        self.addCleanup(everywhere("_save_json", fake_save))
        self.addCleanup(everywhere("_load_json", lambda path, default: {}))

        def set_profiles(value):
            for o in _holders("firefox_profiles"):
                o.firefox_profiles = value
        self.addCleanup(set_profiles, ripper.sites.firefox_profiles)
        with tempfile.TemporaryDirectory() as prof:
            db = os.path.join(prof, "webappsstore.sqlite")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE webappsstore2 (originAttributes, originKey, scope, key, value)")
            con.execute("INSERT INTO webappsstore2 VALUES ('', '', ?, ?, ?)",
                        ("nz.co.tvnz.www.:https:443", "accessToken", at))
            con.execute("INSERT INTO webappsstore2 VALUES ('', '', ?, ?, ?)",
                        ("nz.co.tvnz.www.:https:443", "contactID", "contact-123"))
            con.commit()
            con.close()
            set_profiles(lambda root=None: [prof])
            self.assertTrue(ripper.nz.tvnz_harvest_firefox())
        path = written.get(ripper.nz.TVNZ_TOKEN_FILE) or {}
        self.assertEqual(path.get("accessToken"), at)
        self.assertEqual(path.get("contactID"), "contact-123")
        self.assertEqual(path.get("expiresAt"), 1797232548.0)
        # no tvnz rows -> nothing saved
        with tempfile.TemporaryDirectory() as prof:
            db = os.path.join(prof, "webappsstore.sqlite")
            con = sqlite3.connect(db)
            con.execute("CREATE TABLE webappsstore2 (originAttributes, originKey, scope, key, value)")
            con.commit()
            con.close()
            set_profiles(lambda root=None: [prof])
            self.assertFalse(ripper.nz.tvnz_harvest_firefox())

    # -- the ThreeNow play data ----------------------------------------------
    def fullscreen_fixture(self):
        return {"name": "The Blame", "seasons": [{"seasonNumber": 1, "episodes": [
            {"videoId": "mac_11890314", "externalMediaId": "6407856818112", "name": "Episode 1",
             "episode": 1, "showTitle": "The Blame", "expiryDate": "2029-01-01T00:00:00Z"}]}]}

    def brightcove_fixture(self):
        return {"sources": [
            {"src": "https://manifest.prod.boltdns.net/x/playlist.m3u8", "type": "application/x-mpegURL"},
            {"src": "https://manifest.prod.boltdns.net/x/manifest.mpd", "type": "application/dash+xml",
             "key_systems": {"com.widevine.alpha": {"license_url": "https://manifest.prod.boltd.net/lic"}}}],
            "text_tracks": [{"src": "https://manifest.prod.boltdns.net/en.vtt", "srclang": "en",
                             "kind": "captions"}]}

    def test_threenow_resolve_builds_the_protected_route(self):
        calls = []

        def fake_api(url, headers=None, timeout=15):
            calls.append(url)
            if "fullscreen.nz" in url:
                return self.fullscreen_fixture()
            return self.brightcove_fixture()
        self.addCleanup(everywhere("_api_json", fake_api))

        mpd = ('<MPD><ContentComponent/><ContentProtection value="cenc"/>'
               '<cenc:pssh>AAAA</cenc:pssh>'
               ' bc:licenseAcquisitionUrl="http://manifest.prod.boltdns.net/fresh?token=2&amp;x=1"/>'
               '</MPD>')

        class FakeRead:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, *a):
                return mpd.encode()
        self.addCleanup(everywhere("open_site", lambda req, timeout, *a, **kw: FakeRead()))
        out = rr.threenow_resolve(
            "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314")
        self.assertEqual(len(calls), 2)
        self.assertIn("/shows/179659", calls[0])
        self.assertIn("/videos/6407856818112", calls[1])
        self.assertEqual(out["source"]["src"], "https://manifest.prod.boltdns.net/x/manifest.mpd")
        # the manifest's fresher licence address wins over the catalogue reply's
        self.assertEqual(out["source"]["key_systems"]["com.widevine.alpha"]["license_url"],
                         "http://manifest.prod.boltdns.net/fresh?token=2&x=1")
        self.assertEqual(out["info"]["series"], "The Blame")
        self.assertEqual(out["info"]["season_number"], 1)
        self.assertEqual(out["info"]["episode_number"], 1)
        self.assertIn("S01E01 - Episode 1", out["info"]["title"])
        self.assertEqual(out["text_tracks"][0]["src"], "https://manifest.prod.boltdns.net/en.vtt")

    def test_threenow_resolve_takes_m_style_video_ids(self):
        catalogue = {"name": "7 Days", "seasons": [{"seasonNumber": 19, "episodes": [
            {"videoId": "M112814-671", "externalMediaId": "6407856819999", "name": "Episode 19",
             "episode": 19, "showTitle": "7 Days", "expiryDate": "2029-01-01T00:00:00Z"}]}]}
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15:
                                   catalogue if "/shows/" in url else self.brightcove_fixture()))

        class FakeRead:
            def __init__(self, body):
                self.body = body

            def read(self, *a):
                return self.body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        self.addCleanup(everywhere("open_site", lambda req, timeout, *a, **kw: FakeRead(b"<MPD/>")))
        out = rr.threenow_resolve(
            "https://www.threenow.co.nz/shows/7-days/episode-19/mac_sh_61183/M112814-671")
        self.assertEqual(out["info"]["id"], "M112814-671")
        self.assertIn("[M112814-671]", out["fname"])
        self.assertEqual(out["info"]["series"], "7 Days")
        self.assertEqual(out["info"]["episode_number"], 19)
        self.assertEqual(out["source"]["src"], "https://manifest.prod.boltdns.net/x/manifest.mpd")

    def test_threenow_resolve_words_a_gone_episode(self):
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15: {"seasons": []}))
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve(
                "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314")
        self.assertIn("left the service", str(ctx.exception))

    # -- the TVNZ+ play chain -------------------------------------------------
    def fake_tvnz_chain(self, authorize_body=None):
        """A fake TVNZ+ edge/evergent: entitlements, register and authorize in memory."""
        self.addCleanup(everywhere("tvnz_harvest_firefox", lambda log=None: False))
        self.addCleanup(everywhere("tvnz_harvest_chromium", lambda log=None: False))
        state = {"authorize": None, "register": None}

        def fake_post(url, body, headers=None):
            if url.endswith("/getEntitlements"):
                return {"GetEntitlementsResponseMessage": {"responseCode": "1",
                                                           "ovatToken": "JWE- ovat"}}
            if url.endswith("/oauth2/token"):
                raise AssertionError("oauth2 goes through open_site")
            if url.endswith("/device/app/register"):
                state["register"] = (body, headers)
                return {"header": {"code": 0}, "data": {"secret": "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=",
                                                        "expiry": 30, "deviceId": "reg-dev"}}
            if url.endswith("/media/content/authorize"):
                state["authorize"] = (body, headers)
                return authorize_body or {"header": {"code": 0}, "data": {
                    "contentUrl": "https://vod.tvnz-cdn.example/manifest.mpd",
                    "licenseUrl": "https://vod.tvnz-cdn.example/licence",
                    "licenseToken": "cat-token",
                    "subtitle": ["https://subs.tvnz-cdn.example/en.vtt"]}}
            raise AssertionError(url)
        self.addCleanup(everywhere("_tvnz_post", fake_post))
        self.addCleanup(everywhere("open_site", lambda req, timeout, *a, **kw: tests.suite_tools.FakeJsonRead(
            json.dumps({"access_token": "edge-token"}).encode())))
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15: {"data": {}}))
        return state

    def test_tvnz_authorize_runs_the_whole_chain(self):
        devices = {}
        self.addCleanup(everywhere("_load_json",
                                   lambda path, default: {"accessToken": "at", "contactID": "c-1"}))
        self.addCleanup(everywhere("_save_json", lambda path, data: devices.__setitem__(path, data)))
        state = self.fake_tvnz_chain()
        play = rr.tvnz_authorize("colin-from-accounts-s1-e1-flash")
        self.assertEqual(play["contentUrl"], "https://vod.tvnz-cdn.example/manifest.mpd")
        body, headers = state["authorize"]
        self.assertEqual(body["contentId"], "colin-from-accounts-s1-e1-flash")
        self.assertEqual(body["drm"], "widevine")
        self.assertEqual(headers["x-authorization"], "JWE- ovat")
        self.assertEqual(headers["x-device-id"].count("."), 2)  # the device token is a JWT
        self.assertEqual(headers["x-device-id"], body["deviceToken"])
        # the device was persisted for next time, and the stream host joined the NZ set
        self.assertEqual(devices[ripper.nz.TVNZ_DEVICE_FILE]["deviceId"], "reg-dev")
        self.assertIn("vod.tvnz-cdn.example", ripper.nz._NZ_STREAM_HOSTS)

    def test_tvnz_registers_the_signin_device_not_a_made_up_one(self):
        # TVNZ's register refuses a fresh uuid ("Invalid or missing device identifier"):
        # the device id must be the one the sign-in minted (the browser's 'deviceref').
        self.addCleanup(everywhere("_load_json", lambda path, default: (
            {"accessToken": "at", "contactID": "c-1", "deviceId": "dev-from-signin"}
            if path == ripper.nz.TVNZ_TOKEN_FILE else default)))
        self.addCleanup(everywhere("_save_json", lambda path, data: None))
        state = self.fake_tvnz_chain()
        rr.tvnz_authorize("x")
        self.assertEqual(state["register"][0]["uniqueId"], "dev-from-signin")

    def test_tvnz_geo_error_is_worded_for_people(self):
        self.addCleanup(everywhere("_load_json",
                                   lambda path, default: {"accessToken": "at", "contactID": "c-1"}))
        self.addCleanup(everywhere("_save_json", lambda path, data: None))
        self.fake_tvnz_chain(authorize_body={
            "header": {"code": -1, "errors": [{"code": "40050151", "description": "Not entitled to play"}]}})
        with self.assertRaises(ripper.nz.TVNZGeoError) as ctx:
            rr.tvnz_authorize("x")
        self.assertIn("only plays in New Zealand", str(ctx.exception))
        self.assertIn("NZ connection", str(ctx.exception))

    def test_tvnz_authorize_picks_up_a_browser_signin_when_it_has_none(self):
        # a sign-in made in Firefox/Edge/Chrome since - no dialog visit needed
        self.addCleanup(everywhere("_load_json", lambda path, default=None: {}))
        self.addCleanup(everywhere("_save_json", lambda path, data: None))
        self.fake_tvnz_chain()

        def fake_firefox_harvest(log=None):
            everywhere("_load_json", lambda path, default=None: {"accessToken": "fresh", "contactID": "c-1"})
            return True
        self.addCleanup(everywhere("tvnz_harvest_firefox", fake_firefox_harvest))
        play = rr.tvnz_authorize("x")
        self.assertEqual(play["contentUrl"], "https://vod.tvnz-cdn.example/manifest.mpd")

    def test_tvnz_signin_error_when_the_token_has_run_out(self):
        self.addCleanup(everywhere("_load_json",
                                   lambda path, default: {"accessToken": "at", "contactID": "c-1"}))
        self.addCleanup(everywhere("tvnz_harvest_firefox", lambda log=None: False))
        self.addCleanup(everywhere("tvnz_harvest_chromium", lambda log=None: False))
        self.addCleanup(everywhere("_tvnz_post", lambda url, body, headers=None: {
            "GetEntitlementsResponseMessage": {"responseCode": "0",
                                               "failureMessage": [{"errorCode": "111111111"}]}}))
        with self.assertRaises(ripper.nz.TVNZSigninError) as ctx:
            rr.tvnz_authorize("x")
        self.assertIn("run out", str(ctx.exception))

    def test_tvnz_resolve_uses_the_catalogue_for_names(self):
        saved_auth = rr.tvnz_authorize
        self.addCleanup(setattr, rr, "tvnz_authorize", saved_auth)
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15: {"data": {
            "lon": [{"n": "Flash"}], "lostl": [{"n": "Colin from Accounts"}],
            "snum": 1, "epnum": 1, "ed_dt": "2029-07-31T11:59:59Z"}}))
        rr.tvnz_authorize = lambda cid, log=None: {
            "contentUrl": "https://vod.example/m.mpd", "licenseUrl": "https://vod.example/lic",
            "licenseToken": "cat", "subtitle": ["https://subs.example/en.vtt"]}
        out = rr.tvnz_resolve("https://www.tvnz.co.nz/player/tvepisode/colin-from-accounts-s1-e1-flash")
        self.assertEqual(out["info"]["title"], "Flash")
        self.assertEqual(out["info"]["series"], "Colin from Accounts")
        self.assertEqual(out["info"]["season_number"], 1)
        self.assertEqual(out["info"]["episode_number"], 1)
        self.assertIn("S01E01", out["fname"])
        self.assertEqual(out["licence_headers"], {"common-access-token": "cat"})
        self.assertEqual(out["text_tracks"][0]["src"], "https://subs.example/en.vtt")

    # -- the show listings ----------------------------------------------------
    def test_tvnz_show_listing_pages_through_and_skips_expired(self):
        saved_api = ripper.sites._api_json
        self.addCleanup(setattr, ripper.sites, "_api_json", saved_api)

        def fake_api(url, headers=None, timeout=15):
            if "/tvseries/" in url:
                return {"data": {"id": "SERIES", "lon": [{"n": "Colin from Accounts"}]}}
            if "/seasons?" in url:
                return {"data": [{"id": "SEASON", "snum": 1}]}
            if "pageNumber=1" in url:
                return {"data": [
                    {"nu": "ep-1", "lon": [{"n": "One"}], "snum": 1, "epnum": 1,
                     "ed_dt": "2029-01-01T00:00:00Z"},
                    {"nu": "ep-old", "lon": [{"n": "Old"}], "snum": 1, "epnum": 2,
                     "ed_dt": "2020-01-01T00:00:00Z"}]}
            return {"data": []}
        self.addCleanup(everywhere("_api_json", fake_api))
        leaving = {}
        entries = ripper.nz.tvnz_show_episodes("colin-from-accounts", leaving=leaving)
        self.assertEqual(entries, [
            ("S01E01 - One", "https://www.tvnz.co.nz/player/tvepisode/ep-1", "1", "1")])
        # task 12: the picker asks for the leaving dates the same read already carries
        self.assertEqual(leaving, {"https://www.tvnz.co.nz/player/tvepisode/ep-1": "2029-01-01T00:00:00Z"})

    def test_threenow_show_listing(self):
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15: self.fullscreen_fixture()))
        leaving = {}
        entries = ripper.nz.threenow_show_episodes("179659", "the-blame", leaving=leaving)
        url = "https://www.threenow.co.nz/shows/the-blame/episode-1/mac_sh_179659/mac_11890314"
        self.assertEqual(entries, [("S01E01 - Episode 1", url, "1", "1")])
        self.assertEqual(leaving, {url: "2029-01-01T00:00:00Z"})  # task 12: the Leaves date
        plain = ripper.nz.threenow_show_episodes("179659", "the-blame")  # no dict: unchanged
        self.assertEqual(plain, entries)

    def test_list_entries_routes_the_nz_shows(self):
        hits = []

        def fake_tvnz(slug, log=None, leaving=None):
            hits.append("tvnz")
            u = "https://www.tvnz.co.nz/player/tvepisode/x"
            if leaving is not None:
                leaving[u] = "2029-01-02T00:00:00Z"
            return [("S01E01 - X", u, "1", "1")]

        def fake_three(sid, slug="", log=None, leaving=None):
            hits.append("three")
            u = "https://www.threenow.co.nz/shows/s/episode-1/mac_sh_1/mac_2"
            if leaving is not None:
                leaving[u] = "2029-01-03T00:00:00Z"
            return [("S01E01 - Y", u, "1", "1")]
        self.addCleanup(everywhere("tvnz_show_episodes", fake_tvnz))
        self.addCleanup(everywhere("threenow_show_episodes", fake_three))
        tv = ripper.library.list_entries("yt-dlp", "https://www.tvnz.co.nz/tvseries/colin-from-accounts",
                                         {}, log=None)
        th = ripper.library.list_entries("yt-dlp", "https://www.threenow.co.nz/shows/the-blame/mac_sh_9",
                                         {}, log=None)
        self.assertEqual(tv[0]["url"], "https://www.tvnz.co.nz/player/tvepisode/x")
        self.assertEqual(th[0]["url"], "https://www.threenow.co.nz/shows/s/episode-1/mac_sh_1/mac_2")
        self.assertEqual(hits, ["tvnz", "three"])
        self.assertEqual(tv[0]["expires"], ripper.library.expiry_of({"expiry_date": "2029-01-02T00:00:00Z"}))
        self.assertEqual(th[0]["expires"], ripper.library.expiry_of({"expiry_date": "2029-01-03T00:00:00Z"}))

    def test_list_entries_adds_sbs_leaving_dates_for_the_picker(self):
        self.addCleanup(everywhere("sbs_episodes", lambda kind, slug, log=None: [
            ("Ep 1", "https://www.sbs.com.au/ondemand/video/1112223334444"),
            ("Ep 2", "https://www.sbs.com.au/ondemand/video/2223334445555")]))
        self.addCleanup(everywhere("sbs_leaving", lambda kind, slug, log=None: {
            "1112223334444": "2029-02-01T00:00:00Z", "9999999999999": "2029-02-02T00:00:00Z"}))
        got = ripper.library.list_entries("yt-dlp", "https://www.sbs.com.au/ondemand/tv-series/the-dry", {})
        self.assertEqual(got[0]["expires"], ripper.library.expiry_of({"expiry_date": "2029-02-01T00:00:00Z"}))
        self.assertNotIn("expires", got[1])           # the catalogue didn't give that one a date
        self.assertEqual(ripper.library.leaves_cell(got[0]),
                         ripper.library.leaving_day(got[0]["expires"]))
        self.assertEqual(ripper.library.leaves_cell(got[1]), "")

    def test_list_entries_leaves_dates_ignore_gone_and_junk(self):
        self.assertEqual(ripper.library.leaves_cell({"expires": True}), "")   # bool isn't a date
        self.assertEqual(ripper.library.leaves_cell({"expires": "soon"}), "")
        self.assertEqual(ripper.library.leaves_cell({}), "")
        self.assertEqual(ripper.library.leaves_cell(None), "")
        self.assertIsNone(ripper.library._leaving_of("2020-01-01T00:00:00Z"))  # already gone
        self.assertIsNone(ripper.library._leaving_of("not a date"))
        self.assertIsNone(ripper.library._leaving_of(""))
        self.assertTrue(ripper.library._leaving_of("2099-01-01T00:00:00Z") > time.time())

    # -- the licence request's headers ----------------------------------------
    def test_tvnz_licence_headers_carry_the_edge_token(self):
        self.assertEqual(rr._tvnz_licence_headers({"edgeToken": "ET", "licenseToken": "CAT"}),
                         {"Authorization": "Bearer ET", "common-access-token": "CAT"})

    def test_tvnz_licence_headers_edge_token_only_or_none(self):
        self.assertEqual(rr._tvnz_licence_headers({"edgeToken": "ET"}),
                         {"Authorization": "Bearer ET"})
        self.assertEqual(rr._tvnz_licence_headers({"licenseToken": "CAT"}),
                         {"common-access-token": "CAT"})
        self.assertIsNone(rr._tvnz_licence_headers({}))

    def test_tvnz_authorize_hands_the_edge_token_to_the_recipe(self):
        saved_open = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", saved_open)
        self.addCleanup(everywhere("_tvnz_tokens", lambda: {"accessToken": "AT", "contactID": "C1", "deviceId": "D1"}))
        self.addCleanup(everywhere("_load_json", lambda path, default=None: {"deviceId": "D1", "secret": "S"}))
        self.addCleanup(everywhere("_save_json", lambda path, data: None))
        self.addCleanup(everywhere("_tvnz_device_jwt", lambda device_id, secret: "JWT"))
        self.addCleanup(everywhere("tvnz_harvest_firefox", lambda log=None: False))
        self.addCleanup(everywhere("tvnz_harvest_chromium", lambda log=None: False))
        def fake_post(url, body, headers=None):
            if "/getEntitlements" in url:
                return {"GetEntitlementsResponseMessage": {"ovatToken": "OV"}}
            if "/oauth2/token" not in url:
                if "/device/app/register" in url:
                    return {"data": {"deviceId": "D1", "secret": "S"}}
                if "/media/content/authorize" in url:
                    return {"header": {"code": 0}, "data": {
                        "contentUrl": "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/a.mpd",
                        "licenseUrl": "https://go-widevine-proxy-cdn.edge-api.tvnz.co.nz/wvp/getlicense?ptoken=P"}}
            return {}
        self.addCleanup(everywhere("_tvnz_post", fake_post))
        class FakeTokenReply:
            def __init__(self, body): self.body = body
            def read(self): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False
        self.addCleanup(everywhere("open_site", lambda req, timeout, *a, **kw: FakeTokenReply(
            json.dumps({"access_token": "EDGE"}).encode())))
        play = rr.tvnz_authorize("taskmaster-nz-1")
        self.assertEqual(play["edgeToken"], "EDGE")
        self.assertEqual(rr._tvnz_licence_headers(play), {"Authorization": "Bearer EDGE"})

    def test_tvnz_resolve_wires_the_licence_headers(self):
        play = {"contentUrl": "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/x/index.mpd",
                "licenseUrl": "https://go-widevine-proxy-cdn.edge-api.tvnz.co.nz/wvp/getlicense"
                              "?service=tvnz&version=1.0&ptoken=abc",
                "edgeToken": "ET"}
        saved = (rr.tvnz_authorize, ripper.sites._api_json)
        self.addCleanup(setattr, rr, "tvnz_authorize", saved[0])
        rr.tvnz_authorize = lambda content_id, log=None: play
        self.addCleanup(everywhere("_api_json", lambda url, headers=None, timeout=15: {"data": {}}))
        rec = rr.tvnz_resolve("https://www.tvnz.co.nz/player/tvepisode/taskmaster-nz-1")
        self.assertEqual(rec["licence_headers"], {"Authorization": "Bearer ET"})
        # the manifest and the licence host it learned both ride the NZ connection
        ripper.nz.set_nz_proxy("http://nz:1")
        self.assertEqual(rr.proxy_for(rec["source"]["src"]), "http://nz:1")
        self.assertEqual(rr.proxy_for(rec["source"]["key_systems"]["com.widevine.alpha"]["license_url"]),
                         "http://nz:1")

    def test_tvnz_manifest_url_drops_the_ad_stitching(self):
        # the play service's address asks for the ad-stitched manifest: dropping its
        # ads.* query params yields the clean episode as a single period
        url = ("https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/h/index.mpd"
               "?filter=video&ads.ad_rule=1&ads.output=xml_vmap1"
               "&python_pipeline_config=ttml_removal")
        clean = ripper.nz._tvnz_clean_manifest_url(url)
        self.assertNotIn("ads.", clean)
        self.assertIn("filter=video", clean)
        self.assertIn("python_pipeline_config=ttml_removal", clean)

    def test_tvnz_manifest_url_without_ads_params_is_untouched(self):
        plain = "https://vod-origin-cdn.cms-api.tvnz.co.nz/v1/dash/h/index.mpd?filter=video"
        self.assertEqual(ripper.nz._tvnz_clean_manifest_url(plain), plain)
        self.assertEqual(ripper.nz._tvnz_clean_manifest_url(""), "")
        self.assertIsNone(ripper.nz._tvnz_clean_manifest_url(None))

class ThreenowHopTests(unittest.TestCase):
    """ThreeNow's catalogue keeps listing episodes the player has let expire; a
    row whose player copy is gone hops to the nearest episode the player still
    serves - catch-up style, and never one the history already has."""

    @staticmethod
    def _catalog():
        def ep(vid, en, mid, name="Episode %d", avail=None):
            d = {"videoId": vid, "episode": en, "name": name % en}
            if mid is not None:
                d["externalMediaId"] = mid
            if avail:
                d["availableDate"] = avail
            return d
        return {"seasons": [{"seasonNumber": 1, "episodes": [
            ep("v16", 16, "mid16"), ep("v15", 15, "mid15"), ep("v6", 6, "mid6"),
            ep("v5", 5, "mid5"), ep("v4", 4, "mid4"),
            ep("vtr", 99, "midtr", name="Trailer %d"),
            ep("vfut", 17, "midfut", avail="2099-01-01T00:00:00Z")]}]}

    def setUp(self):
        fd, self.hist = tempfile.mkstemp(suffix=".jsonl")
        os.close(fd)
        self._old = (ripper.paths.HISTORY_FILE, ripper.library.HISTORY_FILE, ripper.nz._threenow_playback)
        ripper.paths.HISTORY_FILE = self.hist
        ripper.library.HISTORY_FILE = self.hist

    def tearDown(self):
        (ripper.paths.HISTORY_FILE, ripper.library.HISTORY_FILE,
         ripper.nz._threenow_playback) = self._old
        os.remove(self.hist)

    def _alive(self, table):
        """The playback fetcher doubles as the liveness probe: a tabled id plays, the
        rest get the player's 403 (its 'expired' answer)."""
        probed = []

        def fake_pb(mid, _t=table, _p=probed):
            _p.append(mid)
            if _t.get(mid, False):
                return {}
            raise urllib.error.HTTPError("https://edge.api.brightcove.com/x", 403,
                                         "Forbidden", None, None)
        ripper.nz._threenow_playback = fake_pb
        return probed

    def test_the_hop_walks_down_to_the_newest_alive_episode(self):
        probed = self._alive({"mid5": True})
        picked = ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertEqual((picked[2], picked[3], picked[4]), (5, "v5", "mid5"))
        self.assertIn("mid6", probed)      # the ones between were checked...
        self.assertIn("mid15", probed)
        self.assertNotIn("midfut", probed) # ...the dated-ahead one was never tried
        self.assertNotIn("midtr", probed)  # trailers never count

    def test_the_hop_never_picks_what_the_history_already_has(self):
        # the history entry is written exactly as the app queues it - the same
        # canonical address the hop builds for each candidate
        with open(self.hist, "w", encoding="utf-8") as f:
            f.write(json.dumps({"url": "https://www.threenow.co.nz/shows/7-days/"
                                       "episode-5/mac_sh_1/v5"}) + "\n")
        self._alive({"mid5": True})
        with self.assertRaises(ripper.nz.NZError) as ctx:
            ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertIn("already in your history", str(ctx.exception))
        self.assertIn("Episode 5", str(ctx.exception))

    def test_all_dead_says_so_in_plain_words(self):
        self._alive({})
        with self.assertRaises(ripper.nz.NZError) as ctx:
            ripper.nz._threenow_hop(self._catalog(), "v16", "7-days", "1")
        self.assertIn("no longer serves", str(ctx.exception))

    def test_a_resolve_with_a_dead_episode_grabs_the_next_alive_one(self):
        catalog, played = self._catalog(), {}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            mid = url.rsplit("/", 1)[-1]
            if mid in ("mid16", "mid15", "mid6"):  # the player let these go
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            played[mid] = True
            return {"sources": [{"src": MANIFEST, "type": "application/dash+xml",
                                 "key_systems": {"com.widevine.alpha":
                                                 {"license_url": LICENCE}}}],
                    "text_tracks": []}

        real_site = ripper.net.open_site
        self.addCleanup(everywhere("_api_json", fake_api))
        restore_open = everywhere("open_site", lambda *a, **k: (_ for _ in ()).throw(OSError("no")))
        try:
            out = rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                      "mac_sh_61183/v16", log=lambda t: None)
        finally:
            restore_open()
            ripper.net.open_site = real_site
        self.assertIn("[v5]", out["fname"])
        self.assertEqual(out["info"]["episode_number"], 5)
        self.assertTrue(played.get("mid5"))

class ThreeNowHopGateTests(unittest.TestCase):
    """The hop trigger's gate and the hop's own manners: a 403/404 means 'expired -
    hop', anything else (a timeout, the proxy down) means 'the read failed' - the hop
    must not run; and a winner's play data is fetched once, never twice."""

    def _catalog(self):
        return {"name": "7 Days", "seasons": [{"seasonNumber": 19, "episodes": [
            {"videoId": "v%d" % n, "externalMediaId": "mid%d" % n, "name": "Episode %d" % n,
             "episode": n, "showTitle": "7 Days"} for n in range(1, 20)]}]}

    def _route(self, fake_api):
        self.addCleanup(everywhere("_api_json", fake_api))

    def test_a_non_4xx_read_failure_does_not_hop(self):
        catalog = self._catalog()
        probed = []

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            probed.append(url.rsplit("/", 1)[-1])
            raise urllib.error.URLError("the connection dropped")
        self._route(fake_api)
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("Couldn't read ThreeNow's play data", str(ctx.exception))
        self.assertEqual(probed, ["mid16"])  # not one neighbour was probed

    def test_a_hop_with_a_dead_connection_says_so_in_plain_words(self):
        catalog = self._catalog()
        calls = {"n": 0}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            calls["n"] += 1
            if calls["n"] == 1:  # the asked episode: a real 403 - the hop fires
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            raise urllib.error.URLError("the tunnel is down")
        self._route(fake_api)
        with self.assertRaises(ripper.nz.NZError) as ctx:
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("Couldn't reach ThreeNow", str(ctx.exception))

    def test_the_hop_bounds_every_probe(self):
        catalog = self._catalog()
        probed = []

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            if not url.rsplit("/", 1)[-1] == "mid16":  # count hop probes only -
                probed.append(1)  # the first fetch is the asked episode itself
            raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
        self._route(fake_api)
        real_hist = ripper.library.load_history
        self.addCleanup(setattr, ripper.library, "load_history", real_hist)
        ripper.library.load_history = lambda: []  # nothing is "already had"
        with self.assertRaises(ripper.nz.NZError):
            rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                "mac_sh_61183/v16", log=lambda t: None)
        self.assertEqual(len(probed), 6)  # the limit counts every probe

    def test_the_winner_play_data_is_fetched_once(self):
        # the hop returns the JSON its probe already fetched - the old code threw it
        # away and re-fetched the same document, and a flaky second read wasted the hop
        catalog = self._catalog()
        fetches = {}

        def fake_api(url, headers=None, timeout=15):
            if url.endswith("/shows/61183"):
                return catalog
            mid = url.rsplit("/", 1)[-1]
            fetches[mid] = fetches.get(mid, 0) + 1
            if mid == "mid16":  # the asked episode's copy has expired
                raise urllib.error.HTTPError(url, 403, "Forbidden", None, None)
            return {"sources": [{"src": MANIFEST, "type": "application/dash+xml",
                                 "key_systems": {"com.widevine.alpha":
                                                 {"license_url": LICENCE}}}],
                    "text_tracks": []}
        self._route(fake_api)
        real_open = ripper.net.open_site
        self.addCleanup(setattr, ripper.net, "open_site", real_open)
        ripper.net.open_site = lambda *a, **k: (_ for _ in ()).throw(OSError("no"))
        out = rr.threenow_resolve("https://www.threenow.co.nz/shows/7-days/episode-16/"
                                  "mac_sh_61183/v16", log=lambda t: None)
        self.assertIn("[v15]", out["fname"])
        self.assertEqual(fetches.get("mid15"), 1)  # probed once, reused, never re-fetched


import shutil
import sqlite3


class FirefoxCookieCopyTests(unittest.TestCase):
    """1.4.1, after a user report (the status said signed in while downloads said the
    browser's sign-in couldn't be read): a download that can't read Firefox's cookies
    retries once from a private copy of the cookie database - main file plus the -wal and
    -shm side files, so a sign-in made while Firefox is still open (still sitting in the
    -wal) comes through. Fixture profiles only; the copy's temp path never shows anywhere."""

    DOM = "abc.net.au"

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ffcopy-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def _fixture(self, prof="prof", name="auth_token", host=".abc.net.au"):
        """A Firefox profile folder with one site cookie. -> (root, profile, connection).
        The connection stays OPEN with the row uncheckpointed, so the cookie lives in the
        -wal side file exactly like a sign-in made while Firefox is still running."""
        root = os.path.join(self.tmp, "fxroot")
        p = os.path.join(root, prof)
        os.makedirs(p)
        with open(os.path.join(root, "profiles.ini"), "w", encoding="utf-8") as f:
            f.write("[Profile0]\nName=%s\nIsRelative=1\nPath=%s\nDefault=1\n" % (prof, prof))
        con = sqlite3.connect(os.path.join(p, "cookies.sqlite"))
        con.execute("CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, name TEXT, host TEXT, value TEXT)")
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("INSERT INTO moz_cookies (name, host, value) VALUES (?, ?, 'v')", (name, host))
        con.commit()
        return root, p, con

    def test_a_wal_only_sign_in_comes_through_in_the_copy(self):
        root, prof, con = self._fixture()
        copy = None
        try:
            copy = ripper.sites.firefox_cookie_copy("https://iview.abc.net.au/show", root=root)
            self.assertTrue(copy, "no private copy was made")
            self.assertTrue(os.path.isfile(os.path.join(copy, "cookies.sqlite")))
            self.assertTrue(os.path.isfile(os.path.join(copy, "cookies.sqlite-wal")))
            self.assertIn("auth_token",
                          ripper.sites._profile_cookies(copy, self.DOM, with_wal=True))
            # the row was only in the -wal when the copy was made: the main file alone lacks it
            self.assertNotIn("auth_token",
                             ripper.sites._profile_cookies(prof, self.DOM, with_wal=False))
        finally:
            con.close()
        shutil.rmtree(copy, ignore_errors=True)   # the caller's job (the runner's finally)
        self.assertFalse(os.path.exists(copy))

    def test_the_profile_holding_the_site_cookies_wins(self):
        root = os.path.join(self.tmp, "fxroot2")
        os.makedirs(root)
        with open(os.path.join(root, "profiles.ini"), "w", encoding="utf-8") as f:
            f.write("[Profile0]\nName=a\nIsRelative=1\nPath=newer\nDefault=1\n"
                    "[Profile1]\nName=b\nIsRelative=1\nPath=older\n")
        for prof, name, host, mtime in (("newer", "sbs_sess", ".sbs.com.au", time.time()),
                                        ("older", "abc_sess", ".abc.net.au", time.time() - 5000)):
            p = os.path.join(root, prof)
            os.makedirs(p)
            con = sqlite3.connect(os.path.join(p, "cookies.sqlite"))
            con.execute("CREATE TABLE moz_cookies (id INTEGER PRIMARY KEY, name TEXT, host TEXT)")
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("INSERT INTO moz_cookies (name, host) VALUES (?, ?)", (name, host))
            con.commit()
            con.close()
            os.utime(os.path.join(p, "cookies.sqlite"), (mtime, mtime))  # 'newer' sorts first
        copy = ripper.sites.firefox_cookie_copy("https://iview.abc.net.au/show", root=root)
        self.assertTrue(copy)
        self.assertEqual(ripper.sites._profile_cookies(copy, self.DOM, with_wal=True),
                         ["abc_sess"])  # not the newer profile's sbs cookie
        shutil.rmtree(copy, ignore_errors=True)

    def test_no_copy_when_there_is_nothing_to_copy_or_the_copy_fails(self):
        self.assertIsNone(ripper.sites.firefox_cookie_copy("https://iview.abc.net.au/",
                                                           root=os.path.join(self.tmp, "nope")))
        root, _prof, con = self._fixture()
        con.close()
        with mock.patch.object(ripper.sites.shutil, "copy2", side_effect=OSError("locked")):
            self.assertIsNone(ripper.sites.firefox_cookie_copy("https://iview.abc.net.au/", root=root))

    def test_the_cookie_error_messages(self):
        hint = ripper.paths.SIGNIN_HINT
        self.assertEqual(hint,
                         "Sign in to the sites in your browser. Firefox works most reliably; Chrome and "
                         "Edge usually work too. If a sign-in isn't picked up, close the browser "
                         "completely and try again, or use Firefox.")
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: could not copy chrome cookie database - it may be in use"]), hint)
        self.assertEqual(ripper.logs.friendly_error(["ERROR: failed to decrypt with dpapi"]), hint)
        self.assertEqual(ripper.logs.friendly_error(["ERROR: Unable to open the cookies database"]), hint)
