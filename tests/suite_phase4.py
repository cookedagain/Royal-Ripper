"""Phase 4 (network simulations, local fake server only, plan L62-68): every network
call has a timeout; retries back off and give up; a whole-site outage doesn't burn
through every row's retries in seconds; the status text says what happened and what
to do. All servers are local (http.server / raw sockets); no real network is touched.
"""

import glob
import gzip
import http.server
import re
import socket
import socketserver
import ssl
import struct
import threading
import time as time_mod
import urllib.error
import zlib
from types import SimpleNamespace

from tests._common import mock, os, ripper, tempfile, unittest, rr


def _repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(ripper.__file__)))


class _Handler(http.server.BaseHTTPRequestHandler):
    """One handler that plays every failure the plan lists; each test picks a mode."""
    behaviour = {"mode": "ok"}

    def do_GET(self):
        if self.path == "/redir":    # the redirect hop: its own tiny body and Content-Length
            self.send_response(302)
            self.send_header("Location", "/f")
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"go")
            return
        mode = self.behaviour["mode"]
        if mode in ("403", "404", "429", "500", "503"):
            self.send_response(int(mode))
            if mode == "429":
                self.send_header("Retry-After", "7")
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"oops!")
        elif mode == "half":    # promises 1000 bytes, sends 300, hangs up mid-body
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            self.wfile.write(b"x" * 300)
            self.close_connection = True
        elif mode == "empty":   # 204: says nothing at all
            self.send_response(204)
            self.end_headers()
        elif mode == "stall":   # accepts the request, then goes quiet past any timeout
            time_mod.sleep(10)
            self.send_response(200)
            self.send_header("Content-Length", "5")
            self.end_headers()
            self.wfile.write(b"late!")
        elif mode == "html":    # a block page where JSON was expected
            body = b"<html><body>Blocked by your filter</body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            body = b"y" * 500
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def log_message(self, *a):
        pass


class _Server:
    @classmethod
    def server(cls):
        srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler)
        srv.daemon_threads = True
        cls._thread = threading.Thread(target=srv.serve_forever, daemon=True)
        cls._thread.start()
        return srv


class StatusWords(_Server, unittest.TestCase):
    """The HTTP codes the plan lists, and the words a failed row would show."""

    @classmethod
    def setUpClass(cls):
        cls.srv = cls.server()
        cls.base = "http://127.0.0.1:%d/f" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _set(self, mode):
        old = _Handler.behaviour["mode"]
        _Handler.behaviour["mode"] = mode
        self.addCleanup(_Handler.behaviour.update, {"mode": old})

    def _words(self, mode):
        self._set(mode)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            ripper.net.fetch_text(self.base, timeout=10)
        return caught.exception, ripper.logs.friendly_error(
            ["ERROR: %s" % caught.exception])

    def test_403_says_the_site_refused_it(self):
        e, words = self._words("403")
        self.assertEqual(words, "The site refused it - try Update yt-dlp, or sign in")

    def test_404_says_it_may_have_expired(self):
        e, words = self._words("404")
        self.assertEqual(words, "Not found - the episode may have expired or been removed")

    def test_429_says_to_wait_a_while_and_keeps_retry_after(self):
        e, words = self._words("429")
        self.assertEqual(words, "The site is limiting you - wait a while, then Retry")
        self.assertEqual(e.headers.get("Retry-After"), "7",
                         "the site's own wait hint survives to the caller")

    def test_503_says_the_site_is_having_a_rough_patch(self):
        e, words = self._words("503")
        self.assertEqual(words, "The site is having a rough patch on its end (bad "
                                "gateway) - wait a few minutes, then Retry")

    def test_500_says_something_plain_too(self):
        """A bare 500 is as common as a 503 - it must not fall back to 'see the log'."""
        e, words = self._words("500")
        self.assertEqual(words, "The site is having a rough patch on its end - wait "
                                "a few minutes, then Retry")


class FetchIntegrity(_Server, unittest.TestCase):
    """What lands at the destination when the body misbehaves."""

    @classmethod
    def setUpClass(cls):
        cls.srv = cls.server()
        cls.base = "http://127.0.0.1:%d/f" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _set(self, mode):
        old = _Handler.behaviour["mode"]
        _Handler.behaviour["mode"] = mode
        self.addCleanup(_Handler.behaviour.update, {"mode": old})

    def test_a_body_that_stops_halfway_is_not_saved_as_complete(self):
        self._set("half")
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.zip")
        with self.assertRaises(RuntimeError) as caught:
            ripper.net.fetch(self.base, dest, lambda t: None)
        self.assertIn("stopped partway", str(caught.exception))
        self.assertFalse(os.path.exists(dest), "the truncated body was not saved")
        self.assertFalse(os.path.exists(dest + ".part"), "the temp is cleaned up")

    def test_an_empty_body_still_lands_as_an_empty_file(self):
        self._set("empty")
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.zip")
        ripper.net.fetch(self.base, dest, lambda t: None)
        self.assertEqual(os.path.getsize(dest), 0)

    def _raw_one_shot(self, response):
        """A one-shot raw-socket server that answers every request with these exact
        bytes (for response shapes http.server can't easily produce)."""
        lst = socket.socket()
        self.addCleanup(lst.close)
        lst.bind(("127.0.0.1", 0))
        lst.listen(1)
        port = lst.getsockname()[1]

        def serve():
            conn, _ = lst.accept()
            try:
                conn.recv(65536)
                conn.sendall(response)
            finally:
                conn.close()

        threading.Thread(target=serve, daemon=True).start()
        return port

    def test_a_chunked_response_without_content_length_is_not_flagged(self):
        resp = (b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
                b"5\r\nhello\r\n3\r\nabc\r\n0\r\n\r\n")
        port = self._raw_one_shot(resp)
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.bin")
        ripper.net.fetch("http://127.0.0.1:%d/f" % port, dest, lambda t: None)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"helloabc",
                             "no Content-Length means no length check - all chunked bytes land")

    def test_a_gzip_encoded_response_is_not_flagged_as_truncated(self):
        body = gzip.compress(b"payload" * 40)
        resp = (b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\nContent-Length: %d\r\n\r\n"
                % len(body)) + body
        port = self._raw_one_shot(resp)
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.bin")
        ripper.net.fetch("http://127.0.0.1:%d/f" % port, dest, lambda t: None)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), body,
                             "the compressed bytes are what Content-Length counts, so they check out")

    def test_a_deflate_encoded_response_is_not_flagged_as_truncated(self):
        body = zlib.compress(b"payload" * 40)
        resp = (b"HTTP/1.1 200 OK\r\nContent-Encoding: deflate\r\nContent-Length: %d\r\n\r\n"
                % len(body)) + body
        port = self._raw_one_shot(resp)
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.bin")
        ripper.net.fetch("http://127.0.0.1:%d/f" % port, dest, lambda t: None)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), body)

    def test_a_redirect_checks_the_final_response_not_the_redirects(self):
        """The redirect hop says Content-Length: 2 while the real body is 500 bytes -
        only the final response's headers may drive the length check."""
        self._set("ok")
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.bin")
        ripper.net.fetch(self.base + "/redir", dest, lambda t: None)
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"y" * 500, "the final body arrived whole")

    def test_a_truncated_final_response_is_still_flagged_after_a_redirect(self):
        self._set("half")
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.bin")
        with self.assertRaises(RuntimeError) as caught:
            ripper.net.fetch(self.base + "/redir", dest, lambda t: None)
        self.assertIn("stopped partway", str(caught.exception))
        self.assertFalse(os.path.exists(dest), "the truncated final body was not saved")

    def test_a_slow_trickle_is_not_cut_off_by_the_timeout(self):
        """The timeout guards each read, not the whole download: data still flowing
        means still downloading (a raw socket dribbles 20 bytes, one every 50 ms)."""
        lst = socket.socket()
        self.addCleanup(lst.close)
        lst.bind(("127.0.0.1", 0))
        lst.listen(1)
        port = lst.getsockname()[1]
        done = threading.Event()

        def trickle():
            try:
                conn, _ = lst.accept()
                conn.recv(65536)
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 20\r\n\r\n")
                for _ in range(20):
                    time_mod.sleep(0.05)
                    conn.sendall(b"z")
                conn.close()
            finally:
                done.set()

        t = threading.Thread(target=trickle, daemon=True)
        t.start()
        dest = os.path.join(self.enterContext(tempfile.TemporaryDirectory()), "f.zip")
        ripper.net.fetch("http://127.0.0.1:%d/f" % port, dest, lambda s: None)
        self.assertTrue(done.wait(10))
        with open(dest, "rb") as f:
            self.assertEqual(f.read(), b"z" * 20, "every dribbled byte arrived")


class BlockPageJson(_Server, unittest.TestCase):
    """A filter or outage answers with a web page where the site's JSON API lives:
    the error must say that, not 'Expecting value: line 1 column 1'."""

    @classmethod
    def setUpClass(cls):
        cls.srv = cls.server()
        cls.base = "http://127.0.0.1:%d/f" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def test_a_web_page_where_json_was_expected_raises_plain_words(self):
        old = _Handler.behaviour["mode"]
        _Handler.behaviour["mode"] = "html"
        self.addCleanup(_Handler.behaviour.update, {"mode": old})
        with self.assertRaises(RuntimeError) as caught:
            ripper.sites._api_json(self.base)
        self.assertIn("web page instead of data", str(caught.exception))

    def test_the_block_page_words_reach_the_row(self):
        line = ("ERROR: Couldn't walk the show: the site answered with a web page "
                "instead of data (an outage or a content filter may have blocked it) "
                "- try again in a while")
        self.assertEqual(ripper.logs.friendly_error([line]),
                         "The site sent a web page where data was expected (a filter "
                         "or an outage may have blocked it) - wait a bit, then Retry")


class Refusals(_Server, unittest.TestCase):
    """A refused proxy, a reset connection, a dead name - each gets plain words."""

    @classmethod
    def setUpClass(cls):
        cls.srv = cls.server()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _set(self, mode):
        old = _Handler.behaviour["mode"]
        _Handler.behaviour["mode"] = mode
        self.addCleanup(_Handler.behaviour.update, {"mode": old})

    def _refused_port(self):
        """A loopback port where a new connect is refused instantly: fill a listener's
        backlog, close the listener, and the port stays held by the open connection -
        so the next connect gets a hard refusal (no probing, no firewall surprises)."""
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(5)
        port = lst.getsockname()[1]
        filler = socket.socket()
        filler.connect(("127.0.0.1", port))
        lst.close()
        return port, filler  # keep filler alive: the port can't be handed out again

    def test_a_refused_proxy_is_a_network_problem_not_see_the_log(self):
        """The classic dead local proxy: the site's host goes in the per-site proxy
        table (the app never resolves it - the proxy endpoint is all it touches) and
        that endpoint refuses. The row still gets plain words, not 'see the log'."""
        self._set("ok")
        port, filler = self._refused_port()
        self.addCleanup(filler.close)
        kept, problems = ripper.net.set_proxies(
            "proxytest.local http://127.0.0.1:%d" % port)
        self.addCleanup(ripper.net.set_proxies, "")
        self.assertEqual((kept, problems), (1, []))
        with self.assertRaises(urllib.error.URLError) as caught:
            ripper.net.fetch_text("http://proxytest.local/f", timeout=10)
        self.assertIn("10061", str(caught.exception))
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: Couldn't download: %s" % caught.exception]),
            "Network problem - check the internet connection, then Retry")

    def test_a_reset_connection_is_a_network_problem_not_see_the_log(self):
        self._set("ok")
        lst = socket.socket()
        self.addCleanup(lst.close)
        lst.bind(("127.0.0.1", 0))
        lst.listen(1)
        port = lst.getsockname()[1]
        done = threading.Event()

        def resetter():
            try:
                conn, _ = lst.accept()
                conn.recv(65536)
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER,
                                struct.pack("ii", 1, 0))  # hang up with a hard RST
                conn.close()
            finally:
                done.set()

        threading.Thread(target=resetter, daemon=True).start()
        with self.assertRaises(Exception) as caught:
            ripper.net.fetch_text("http://127.0.0.1:%d/f" % port, timeout=10)
        self.assertTrue(done.wait(10))
        text = str(caught.exception)
        self.assertTrue(ripper.jobs.NET_RETRY_TEXT.search(text),
                        "the quick network retry covers this: %r" % text)
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: Couldn't download: %s" % caught.exception]),
            "Network problem - check the internet connection, then Retry")

    def test_a_dead_name_says_the_network_words(self):
        """The system resolver says no and DoH knows nothing either (faked, so no
        real resolver is touched) - the plain network words still surface."""
        self._set("ok")
        with mock.patch.object(ripper.net, "doh_resolve", lambda host: []):
            with self.assertRaises(urllib.error.URLError) as caught:
                ripper.net.fetch_text("http://rr-p4-dead.invalid/f", timeout=10)
        self.assertIn("getaddrinfo failed", str(caught.exception))
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: Couldn't download: %s" % caught.exception]),
            "Network problem - check the internet connection, then Retry")

    def test_a_timeout_says_the_network_words(self):
        self._set("stall")
        with self.assertRaises(Exception) as caught:
            ripper.net.fetch_text("http://127.0.0.1:%d/f" % self.port, timeout=2)
        self.assertIn("timed out", str(caught.exception).lower())
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: Couldn't download: %s" % caught.exception]),
            "Network problem - check the internet connection, then Retry")


class CertAndDoh(_Server, unittest.TestCase):
    """The certificate fallback and the DoH rescue, end to end against local servers."""

    @classmethod
    def setUpClass(cls):
        cls.srv = cls.server()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def _set(self, mode):
        old = _Handler.behaviour["mode"]
        _Handler.behaviour["mode"] = mode
        self.addCleanup(_Handler.behaviour.update, {"mode": old})

    def test_a_certificate_error_falls_back_to_the_system_downloader(self):
        self._set("ok")
        calls = []

        def fake_open(req, timeout, *a, **kw):
            raise ssl.SSLCertVerificationError(
                1, "certificate verify failed: self signed certificate in certificate chain")

        def fake_download(url, dest, headers=None, timeout=600):
            calls.append(url)
            with open(dest, "w", encoding="utf-8") as f:
                f.write("fallback-text")

        with mock.patch.object(ripper.net, "open_site", fake_open), \
                mock.patch.object(ripper.net, "system_download", fake_download):
            self.assertEqual(ripper.net.fetch_text(
                "http://example.com/f", timeout=5), "fallback-text")
        self.assertEqual(calls, ["http://example.com/f"])

    def test_doh_rescues_a_name_the_system_resolver_refused(self):
        """End to end: the global getaddrinfo wrapper catches the system resolver's
        'no such name' and asks DoH - here a fake resolver that knows the site is
        127.0.0.1, so the page comes off the local server."""
        self._set("ok")
        with mock.patch.object(ripper.net, "doh_resolve", lambda host: ["127.0.0.1"]):
            text = ripper.net.fetch_text(
                "http://rr-p4-doh.invalid:%d/f" % self.port, timeout=15)
        self.assertEqual(text, "y" * 500)

    def test_doh_without_an_answer_still_says_the_network_words(self):
        self._set("ok")
        with mock.patch.object(ripper.net, "doh_resolve", lambda host: []):
            with self.assertRaises(urllib.error.URLError) as caught:
                ripper.net.fetch_text("http://rr-p4-doh2.invalid:%d/f" % self.port,
                                      timeout=15)
        self.assertIn("getaddrinfo failed", str(caught.exception))
        self.assertEqual(ripper.logs.friendly_error(
            ["ERROR: Couldn't download: %s" % caught.exception]),
            "Network problem - check the internet connection, then Retry")


class TimeoutEverywhere(unittest.TestCase):
    """The plan's check 'every network call has a timeout', pinned structurally:
    open_site demands a timeout argument, and nothing in the app calls urlopen
    directly except open_site itself."""

    def test_every_open_site_call_passes_a_timeout(self):
        paths = [p.replace(os.sep, "/") for p in
                 glob.glob(os.path.join(_repo_root(), "ripper", "*.py")) +
                 glob.glob(os.path.join(_repo_root(), "ripper", "*", "*.py"))]
        paths.append(os.path.join(_repo_root(), "royalripper.py").replace(os.sep, "/"))
        bad = []
        for p in sorted(set(paths)):
            with open(p, encoding="utf-8") as f:
                src = f.read()
            for m in re.finditer(r"(?<!def )\bopen_site\(", src):
                rest = src[m.end():src.find("\n", m.end())]
                if "timeout" not in rest:
                    bad.append("%s: open_site(...%s" % (
                        os.path.relpath(p, _repo_root()).replace(os.sep, "/"), rest))
        self.assertEqual(bad, [])

    def test_nothing_calls_urlopen_directly_except_open_site(self):
        hits = []
        for p in sorted(set(glob.glob(os.path.join(_repo_root(), "ripper", "**", "*.py"),
                                      recursive=True)) |
                        {os.path.join(_repo_root(), "royalripper.py")}):
            with open(p, encoding="utf-8") as f:
                src = f.read()
            if re.search(r"\burlopen\(", src):
                hits.append(os.path.relpath(p, _repo_root()).replace(os.sep, "/"))
        self.assertEqual(hits, ["ripper/net.py"])


class _FakeTimer:
    def __init__(self, wait, fn, timers):
        self.wait, self.fn, self.daemon, self._timers = wait, fn, False, timers

    def start(self):
        self._timers.append(self)   # start() records; the test fires when 10 min "passed"

    def cancel(self):
        pass


class OutagePacing(unittest.TestCase):
    """The whole-site outage arithmetic, on the real worker loop: a network failure
    waits out its backoff (24 half-second steps) and tries once more; the row then
    fails with plain words and arms its ONE auto-retry for later; a second failure
    after that gives up; and when the internet comes back, Start picks the rows up.
    The backoff sleeps are counted, not slept - the wait stays proven."""

    def _app(self, outdir, n_rows):
        posted, logged, timers, started = [], [], [], []
        items = {}
        for i in range(1, n_rows + 1):
            items["i%d" % i] = {
                "url": "https://example.com/e%d" % i, "status": "Queued",
                "title": "Ep %d" % i,
                "opts": dict(ripper.paths.DEFAULTS, outdir=outdir, receipts=False,
                             autoretry=True, weatherretry=False, notify=False)}
        app = SimpleNamespace(
            stop_flag=False, running=False, parallel_n=1,
            run_stats={"done": 0, "failed": 0, "other": 0, "new": []},
            items=items, q=SimpleNamespace(put=posted.append), log=logged.append,
            ui=lambda fn: fn(), started=started,
            start=lambda: started.append(1),
            _summary=lambda: None,
            tree=SimpleNamespace(exists=lambda i: False, item=lambda *a, **k: None,
                                 set=lambda *a, **k: ""),
            proc=None, item_lines=[], item_log=[],
            _save_serial=None, _save_serial_path="")
        for name in ("_next", "_worker_loop", "_bump", "_apply_pause",
                     "_arm_auto_retry", "_auto_retry_due", "_requeue_row",
                     "_save_folder_problem", "_pause_for_save_folder",
                     "_record_save_volume", "_weather_wait", "_encode_item",
                     "_write_sidecars", "_check_item_subs", "_decode_verify",
                     "_write_receipt", "_fingerprint_item",
                     "_watch_start", "_watch_stage", "_watch_stop", "_watch_progress"):
            setattr(app, name, getattr(rr.App, name).__get__(app, rr.App))
        return app, posted, logged, timers

    def setUp(self):
        self.outage = {"on": True}
        self.attempts = {}
        self._timers = []
        self._saved_timer = rr.threading.Timer
        rr.threading.Timer = lambda wait, fn: _FakeTimer(wait, fn, self._timers)
        self.addCleanup(setattr, rr, "threading.Timer", self._saved_timer)
        self.sleeps = []

        def counting_sleep(seconds):
            self.sleeps.append(seconds)

        patcher = mock.patch.object(time_mod, "sleep", counting_sleep)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _run_item(self, app):
        def run(exe, iid, item):
            self.attempts[iid] = self.attempts.get(iid, 0) + 1
            if self.outage["on"]:
                app.item_lines.append("ERROR: HTTP Error 503: Service Unavailable")
                return ("Failed", 1)
            return ("Done", 0)
        return run

    def test_a_network_failure_waits_out_the_backoff_then_tries_once_more(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        app, _posted, _logged, _timers = self._app(d, 1)
        app._run_item = self._run_item(app)
        app._worker_loop("yt-dlp")
        self.assertEqual(self.attempts, {"i1": 2}, "exactly the one immediate retry")
        self.assertEqual(self.sleeps, [0.5] * 24, "the full backoff was waited out")
        item = app.items["i1"]
        self.assertEqual(item["status"], "Failed")
        self.assertIn("rough patch", item["shown"])
        self.assertIn("will retry once", item["shown"])
        self.assertEqual(len(self._timers), 1, "the one auto-retry is armed for later")

    def test_an_outage_does_not_stop_the_other_rows_or_burn_extra_attempts(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        app, _posted, _logged, _timers = self._app(d, 3)
        app._run_item = self._run_item(app)
        app._worker_loop("yt-dlp")
        self.assertEqual(self.attempts, {"i1": 2, "i2": 2, "i3": 2},
                         "every row gets its own try-and-retry, nothing skipped")
        self.assertEqual(self.sleeps, [0.5] * 72, "each row waited out its own backoff")
        self.assertFalse(app.stop_flag, "the outage never stalls the whole queue")
        self.assertEqual([app.items["i%d" % i]["status"] for i in (1, 2, 3)],
                         ["Failed"] * 3)
        self.assertEqual(len(self._timers), 3)

    def test_the_auto_retry_fires_once_and_then_gives_up(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        app, _posted, _logged, _timers = self._app(d, 1)
        app._run_item = self._run_item(app)
        app._worker_loop("yt-dlp")          # the outage: 2 attempts, failed, armed
        for t in list(self._timers):        # ten minutes later the retry comes due...
            t.fn()
        self.assertEqual(app.items["i1"]["status"], "Queued",
                         "the armed retry put the row back in the queue")
        app._worker_loop("yt-dlp")          # ...but the site is STILL down
        item = app.items["i1"]
        self.assertEqual(self.attempts, {"i1": 4},
                         "the auto-retry was spent - it brought its own quick retry too")
        self.assertEqual(item["status"], "Failed")
        self.assertEqual(len(self._timers), 1, "no second auto-retry is armed")
        self.assertIn("rough patch", item["shown"])
        self.assertNotIn("will retry once", item["shown"])

    def test_the_queue_rides_out_an_outage_when_the_internet_returns(self):
        d = self.enterContext(tempfile.TemporaryDirectory())
        app, _posted, logged, _timers = self._app(d, 2)
        app._run_item = self._run_item(app)
        app._worker_loop("yt-dlp")          # the site is down
        self.assertEqual(sorted(self.attempts.values()), [2, 2])
        for t in list(self._timers):        # the auto-retries come due
            t.fn()
        self.outage["on"] = False           # ... and the internet is back
        app._worker_loop("yt-dlp")
        self.assertEqual([app.items["i%d" % i]["status"] for i in (1, 2)],
                         ["Done", "Done"])
        self.assertEqual(sorted(self.attempts.values()), [3, 3])
        self.assertTrue(any("Auto-retrying" in line for line in logged))
