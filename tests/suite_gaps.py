"""gaps finder tests (1.4.1 QoL task 3): reading episode numbers out of file
names, walking a show's folder read-only, and comparing the service's episode
rows with what the folder, the history and archive.txt already hold."""
import os as _os, sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))

from tests._common import (  # noqa: F401
    mock,
    os,
    ripper,
    tempfile,
    unittest,
)


def _mk(folder, rel, text="x"):
    path = os.path.join(folder, rel.replace("/", os.sep))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


class EpisodeNameTests(unittest.TestCase):
    """episode_of_name: the file-name shapes a show's downloads use."""

    def test_sxxexy(self):
        eo = ripper.library.episode_of_name
        self.assertEqual(eo("Show - S01E02 - Title.mkv"), ("1", "2"))
        self.assertEqual(eo("show.s02.e05.1080p.mkv"), ("2", "5"))
        self.assertEqual(eo("SHOW_S01E03_TITLE.mp4"), ("1", "3"))
        self.assertEqual(eo("s1e2.ts"), ("1", "2"))
        self.assertEqual(eo("Show S12E345 part 1.mkv"), ("12", "345"))

    def test_nxn(self):
        eo = ripper.library.episode_of_name
        self.assertEqual(eo("1x02 - Title.mkv"), ("1", "2"))
        self.assertEqual(eo("12x345.avi"), ("12", "345"))
        self.assertIsNone(eo("1920x1080.mkv"))  # a resolution isn't an episode
        self.assertEqual(eo("4x4 offroad.mkv"), ("4", "4"))  # ambiguous but honest

    def test_episode_only(self):
        eo = ripper.library.episode_of_name
        self.assertEqual(eo("Episode 12.mp4"), ("", "12"))
        self.assertEqual(eo("Ep 12 - The Beach.mp4"), ("", "12"))
        self.assertEqual(eo("EP_3.mp3"), ("", "3"))
        self.assertEqual(eo("episode12.mkv"), ("", "12"))

    def test_no_numbers(self):
        eo = ripper.library.episode_of_name
        self.assertIsNone(eo("Home and Away - 08 Dec 2026.mkv"))
        self.assertIsNone(eo("Pilot.mkv"))
        self.assertIsNone(eo(""))
        self.assertIsNone(eo(None))


class DiskEpisodesTests(unittest.TestCase):
    """disk_episodes walks a folder and its subfolders and reads names - nothing else."""

    def test_reads_numbers_and_season_folders_only_readonly(self):
        with tempfile.TemporaryDirectory() as d:
            _mk(d, "Show - S01E02 - Title.mkv")
            _mk(d, "Season 01/Episode 12.mp4")
            _mk(d, "Season 01/Episode 5.avi")
            _mk(d, "S02/Ep 3.mp4")
            _mk(d, "notes.txt")
            _mk(d, ".hidden.mkv")
            _mk(d, "dl.mp4.part")
            _mk(d, "cover.jpg")
            _mk(d, "BIG S03E04.MKV")
            _mk(d, "audio Ep 2.mp3")
            before = {os.path.join(r, f): os.path.getmtime(os.path.join(r, f))
                      for r, _, fs in os.walk(d) for f in fs}
            rows = ripper.library.disk_episodes(d)
            after = {os.path.join(r, f): os.path.getmtime(os.path.join(r, f))
                     for r, _, fs in os.walk(d) for f in fs}
            self.assertEqual(before, after)  # read-only: names and stamps untouched
            got = {(r["season"], r["episode"]) for r in rows}
            self.assertEqual(got, {("1", "2"), ("1", "12"), ("1", "5"), ("2", "3"),
                                   ("3", "4"), ("", "2")})
            # the "Episode 12" file took its season from the "Season 01" folder around it
            ep12 = [r for r in rows if r["episode"] == "12"][0]
            self.assertEqual(ep12["season"], "1")
            self.assertTrue(os.path.isabs(ep12["path"]))
            self.assertEqual(rows, sorted(rows, key=lambda r: r["path"].lower()))

    def test_empty_and_missing_folders(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(ripper.library.disk_episodes(d), [])
        self.assertEqual(ripper.library.disk_episodes(os.path.join(d, "nope")), [])


class UrlIdBitsTests(unittest.TestCase):
    """_url_id_bits: the address bits archive.txt lines end with."""

    def test_each_service_spells_its_id_differently(self):
        bits = ripper.library._url_id_bits
        self.assertIn("2514210883666", bits("https://www.sbs.com.au/ondemand/video/2514210883666"))
        self.assertIn("haaw39-702", bits("https://7plus.com.au/home-and-away?episode-id=HAAW39-702"))
        self.assertIn("tpv261202mopye", bits("https://10.com.au/big-brother/sh251001ntbfa/video/tpv261202mopye"))
        self.assertIn("ch1702q005s00", bits("https://iview.abc.net.au/video/CH1702Q005S00"))
        self.assertEqual(bits("https://svc.test/"), [])


class GapsMissingTests(unittest.TestCase):
    """gaps_missing: a row is had when the folder, the history or archive.txt says
    so, and says why (number / title / history / archive) so the dialog can show it."""

    ENTRIES = [{"title": "Ep B", "url": "https://svc.test/show/epx2", "season": "1", "episode": "2"},
               {"title": "Ep C", "url": "https://svc.test/show/epx3", "season": "1", "episode": "3"},
               {"title": "The Beach", "url": "https://svc.test/show/beach", "season": "", "episode": ""}]

    def test_numbers_decide(self):
        disk = [{"name": "Show - S01E02 - x.mkv", "path": "d/S01E02.mkv", "season": "1", "episode": "2"}]
        missing, had, unmatched = ripper.library.gaps_missing(self.ENTRIES, disk, history=[], archive=[])
        self.assertEqual([e["title"] for e in missing], ["Ep C", "The Beach"])
        self.assertEqual([(h["entry"]["title"], h["by"]) for h in had], [("Ep B", "number")])
        self.assertEqual(unmatched, 0)

    def test_titles_decide_when_files_have_no_numbers(self):
        disk = [{"name": "The Beach.mkv", "path": "d/The Beach.mkv", "season": "", "episode": ""}]
        missing, had, unmatched = ripper.library.gaps_missing(self.ENTRIES, disk, history=[], archive=[])
        self.assertEqual([e["title"] for e in missing], ["Ep B", "Ep C"])
        self.assertEqual([(h["entry"]["title"], h["by"]) for h in had], [("The Beach", "title")])
        self.assertEqual(unmatched, 0)

    def test_history_addresses_count_as_had(self):
        missing, had, _ = ripper.library.gaps_missing(
            self.ENTRIES, [], history=[{"url": "https://www.svc.test/show/epx2/"}], archive=[])
        self.assertEqual([e["title"] for e in missing], ["Ep C", "The Beach"])
        self.assertEqual([(h["entry"]["title"], h["by"]) for h in had], [("Ep B", "history")])

    def test_archive_lines_count_as_had(self):
        missing, had, _ = ripper.library.gaps_missing(
            self.ENTRIES, [], history=[],
            archive=["sbs 2514210883666", "svc.test epx3"])
        self.assertEqual([e["title"] for e in missing], ["Ep B", "The Beach"])
        self.assertEqual([(h["entry"]["title"], h["by"]) for h in had], [("Ep C", "archive")])

    def test_an_archive_line_for_a_different_episode_does_not_count(self):
        missing, had, _ = ripper.library.gaps_missing(
            self.ENTRIES, [], history=[], archive=["sbs 2514210883667"])
        self.assertEqual(len(missing), 3)
        self.assertEqual(had, [])

    def test_archive_matching_keeps_whole_space_separated_suffixes(self):
        # the cached suffix lookup must still only match what ends with " " + id,
        # including decoded query ids that contain spaces
        entries = [{"title": "X", "url": "https://svc.test/show?x=aa%20bb",
                    "season": "", "episode": ""},
                   {"title": "Y", "url": "https://svc.test/show?y=cc%20dd",
                    "season": "", "episode": ""}]
        missing, had, _ = ripper.library.gaps_missing(
            entries, [], history=[], archive=["svc.test other aa bb", "svc.test xcc dd"])
        self.assertEqual([h["entry"]["title"] for h in had], ["X"])
        self.assertEqual([h["by"] for h in had], ["archive"])
        self.assertEqual([e["title"] for e in missing], ["Y"])

    def test_episode_only_files_match_rows_without_a_season(self):
        # 10-style rows carry no season; "Episode 12.mp4" files state only the episode.
        entries = [{"title": "Episode 12", "url": "https://svc.test/e12", "season": "", "episode": "12"}]
        disk = [{"name": "Episode 12.mp4", "path": "d/Episode 12.mp4", "season": "", "episode": "12"}]
        missing, had, unmatched = ripper.library.gaps_missing(entries, disk, history=[], archive=[])
        self.assertEqual(missing, [])
        self.assertEqual([(h["entry"]["title"], h["by"]) for h in had], [("Episode 12", "number")])
        self.assertEqual(unmatched, 0)

    def test_unmatched_files_are_counted(self):
        disk = [{"name": "Extra Feature.mkv", "path": "d/x.mkv", "season": "", "episode": ""}]
        missing, had, unmatched = ripper.library.gaps_missing(self.ENTRIES, disk, history=[], archive=[])
        self.assertEqual(len(missing), 3)
        self.assertEqual(had, [])
        self.assertEqual(unmatched, 1)

    def test_the_real_files_and_defaults_reach_it(self):
        # without history=/archive= it reads the real store files; give it a folder
        # that cannot match and check it still comes back a list.
        with tempfile.TemporaryDirectory() as d:
            missing, had, _ = ripper.library.gaps_missing(
                [{"title": "Ep B", "url": "https://svc.test/show/epx2", "season": "1", "episode": "2"}],
                ripper.library.disk_episodes(d))
            self.assertEqual([e["title"] for e in missing], ["Ep B"])
            self.assertEqual(had, [])


class ArchiveReadTests(unittest.TestCase):
    """Reading archive.txt: the archive is cached until the file changes, so a queue
    of rows doesn't re-read a year-sized archive for every item."""

    def test_in_archive_reads_the_file_once_until_it_changes(self):
        import builtins
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "archive.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("sbs 111\n")
            want = os.path.normcase(os.path.abspath(p))
            real_open, calls = builtins.open, []

            def counting_open(file, *a, **k):
                try:
                    same = os.path.normcase(os.path.abspath(str(file))) == want
                except (TypeError, ValueError):
                    same = False
                if same:
                    calls.append(1)
                return real_open(file, *a, **k)

            with mock.patch.object(ripper.library, "ARCHIVE_FILE", p), \
                 mock.patch("builtins.open", counting_open):
                for _ in range(5):
                    self.assertTrue(ripper.library.in_archive("sbs 111"))
                self.assertEqual(len(calls), 1, "each in_archive() re-read the whole archive")
                with real_open(p, "a", encoding="utf-8") as f:
                    f.write("sbs 222\n")  # a new download: a different size and mtime
                self.assertTrue(ripper.library.in_archive("sbs 222"))
                self.assertIn("sbs 222", ripper.library.archive_set())

    def test_archive_set_returns_an_independent_copy(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "archive.txt")
            with open(p, "w", encoding="utf-8") as f:
                f.write("sbs 111\n")
            with mock.patch.object(ripper.library, "ARCHIVE_FILE", p):
                got = ripper.library.archive_set()
                got.add("poison")
                self.assertEqual(ripper.library.archive_set(), {"sbs 111"})


class GapsMismatchTests(unittest.TestCase):
    """gaps_mismatch: the folder and the service disagreeing too much warns and
    unticks everything - more than half the files matched nothing, or more than
    half the listing is missing while the folder holds files."""

    def test_more_than_half_the_files_matched_nothing(self):
        gm = ripper.library.gaps_mismatch
        self.assertTrue(gm(["a"], ["a", "b", "c", "d"], 3, 4))   # 3 of 4 files unmatched
        self.assertFalse(gm([], ["a", "b", "c", "d"], 2, 4))     # exactly half is fine
        self.assertFalse(gm([], ["a", "b"], 1, 2))

    def test_more_than_half_the_listing_missing_while_the_folder_has_files(self):
        gm = ripper.library.gaps_mismatch
        self.assertTrue(gm(["a", "b", "c"], ["a", "b", "c", "d"], 1, 2))   # 3 of 4 missing
        self.assertFalse(gm(["a", "b"], ["a", "b", "c", "d"], 1, 2))       # exactly half
        self.assertFalse(gm(["a", "b", "c"], ["a", "b", "c", "d"], 0, 0))  # no folder contents

    def test_an_empty_folder_never_warns(self):
        gm = ripper.library.gaps_mismatch
        self.assertFalse(gm(["a", "b"], ["a", "b"], 2, 0))
        self.assertFalse(gm(["a"], ["a"], 1, 0))


class SeasonDirTests(unittest.TestCase):
    """_season_of_dir: the season a parent folder name states."""

    def test_shapes(self):
        sd = ripper.library._season_of_dir
        self.assertEqual(sd(os.path.join("d", "Show", "Season 01")), "1")
        self.assertEqual(sd(os.path.join("d", "Show", "S02")), "2")
        self.assertEqual(sd(os.path.join("d", "Show", "season 12")), "12")
        self.assertEqual(sd(os.path.join("d", "Show", "Extras")), "")
        self.assertEqual(sd(""), "")
