#!/usr/bin/env python3
"""YouTube on a TECHO5 Echo Show: search, pick from tiles, play.

yt-dlp fetches the video and ffmpeg remuxes it to MPEG-TS (no re-encode), served on the LAN for
esphome.<device>_play_video. The Show can't play Google's own addresses (they answer 403), so the
fetching happens here.

GET /search?q=words[&n=6]       top n results; tiles at /thumb/<search id>/<n>.jpg and
                                /thumb/<slot>/<n>.jpg (the slot alternates a, b between searches)
GET /channel?q=name[&n=6]       a channel's latest uploads, as tiles (a name, @handle, address or alias)
GET /pick?search=<id|slot>&n=N  play result N of that search (newest search without search=)
GET /next?search=<id|slot>      play the result after the one played last
GET /resolve?q=...              play the top hit straight away
    each answers {"title", "url": "http://<this host>/stream?s=<session>", ...}
GET /stream?s=<session>         the MPEG-TS stream
GET /loading?t=text             a short "Loading text..." video;  /card?t=text&secs=6  any short line
GET /health                     yt-dlp, ffmpeg and deno versions; 503 when one is missing

Created by Stoney (stoney66); this version by HuskerMinion. MIT licensed, see LICENSE. LAN only.
"""
import json
import os
import queue
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import ytcore

# --- settings ---------------------------------------------------------------------------------
PORT = int(os.environ.get("PORT", "8099"))
BIND = os.environ.get("BIND", "0.0.0.0")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")   # e.g. http://192.168.x.y:8099; else the Host header
NRESULTS = max(1, min(int(os.environ.get("NRESULTS", "6")), 12))
SHOW_DATES = os.environ.get("SHOW_DATES", "1") != "0"
MAX_HEIGHT = int(os.environ.get("MAX_HEIGHT", "720"))
MERGE = os.environ.get("MERGE", "0") == "1"      # experimental: separate H.264 + audio above 360p
PLAYER_CLIENT = os.environ.get("PLAYER_CLIENT", "mweb")   # mweb starts faster than the default client
CHANNELS_FILE = os.environ.get("CHANNELS_FILE", "/config/channels.json")
# Kids mode: only the channels in CHANNELS_FILE are searched, listed and played; nothing else is.
KIDS_MODE = os.environ.get("KIDS_MODE", "0") == "1"
# At once, at most: searches (each runs yt-dlp, and more for dates) and cards (each an x264 encode).
SEARCHES = threading.BoundedSemaphore(3)
CARDS = threading.BoundedSemaphore(3)
STARTS = threading.Lock()   # streams are counted and started one at a time
FORMAT_ID = re.compile(r"^[\w.+/-]+$")
ALLOW_NETS = ytcore.parse_nets(os.environ.get("ALLOW_NETS", ""))   # beyond private/loopback, e.g. 100.64.0.0/10
ALLOW_ANY = os.environ.get("ALLOW_ANY", "0") == "1"
UPDATE_HOURS = float(os.environ.get("UPDATE_HOURS", "24"))
YTDLP_CHANNEL = os.environ.get("YTDLP_CHANNEL", "stable")   # stable | nightly | pinned
YTDLP_VERSION = os.environ.get("YTDLP_VERSION", "")         # with pinned
MAX_STREAMS = int(os.environ.get("MAX_STREAMS", "3"))
START_DELAY = float(os.environ.get("START_DELAY", "2"))     # hold the stream after /pick (the Show's info screen)
PREBUFFER_CHUNKS = int(os.environ.get("PREBUFFER_CHUNKS", "4"))   # 64 KB chunks before /pick answers

EXTRACTOR = ["--extractor-args", f"youtube:player_client={PLAYER_CLIENT}"] if PLAYER_CLIENT else []
QUEUE_CHUNKS = 96      # ~6 MB of backpressure
START_TIMEOUT = 40
IDLE_REAP = 120        # nobody ever connected
DETACH_GRACE = 15      # no client for this long -> kill
FONT_REGULAR = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"

STORE = ytcore.SearchStore(keep=6)
SESS = {}
SESS_LOCK = threading.Lock()
DATES = {}             # video id -> (ts, udate)
HEALTH = {"yt-dlp": "", "ffmpeg": "", "deno": "", "updated": ""}


def log(*a):
    print(time.strftime("%Y-%m-%d %H:%M:%S"), *a, flush=True)


# --- yt-dlp updates ---------------------------------------------------------------------------

def tool_version(cmd):
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
        return (out.stdout or out.stderr).strip().splitlines()[0] if out.returncode == 0 else ""
    except Exception:
        return ""


def refresh_health():
    HEALTH["yt-dlp"] = tool_version(["yt-dlp", "--version"])
    m = re.match(r"ffmpeg version (\S+)", tool_version(["ffmpeg", "-version"]))
    HEALTH["ffmpeg"] = m.group(1) if m else ""
    HEALTH["deno"] = tool_version(["deno", "--version"])


def update_ytdlp():
    """pip-updates yt-dlp on its release channel. YouTube changes often, and an old yt-dlp is the
    usual reason searches or playback stop working."""
    before = tool_version(["yt-dlp", "--version"])
    if YTDLP_CHANNEL == "pinned" and not YTDLP_VERSION:
        log("YTDLP_CHANNEL is pinned but YTDLP_VERSION is empty: updating on stable")
    if YTDLP_CHANNEL == "pinned" and YTDLP_VERSION:
        spec, extra = [f"yt-dlp[default]=={YTDLP_VERSION}"], []
    elif YTDLP_CHANNEL == "nightly":
        spec, extra = ["yt-dlp[default]"], ["--pre"]
    else:
        spec, extra = ["yt-dlp[default]"], []
    try:
        out = subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                              "--no-cache-dir", "-q", "-U", *extra, *spec],
                             capture_output=True, text=True, timeout=600)
        if out.returncode != 0:
            log("yt-dlp update failed:", (out.stderr or out.stdout).strip()[-400:])
    except Exception as e:
        log("yt-dlp update failed:", e)
    refresh_health()
    HEALTH["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    after = HEALTH["yt-dlp"]
    log("yt-dlp", YTDLP_CHANNEL, before or "?", "->" if after != before else "is current:", after or "missing")


def updater():
    while True:
        update_ytdlp()
        if UPDATE_HOURS <= 0:
            return
        time.sleep(UPDATE_HOURS * 3600)


# --- looking things up ------------------------------------------------------------------------

def ytdlp(args, timeout):
    return subprocess.run(["yt-dlp", "--no-warnings", *args], capture_output=True, text=True, timeout=timeout)


def load_aliases():
    try:
        with open(CHANNELS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        log("channels file unreadable:", e)
        return {}


def fetch_date(vid):
    """(epoch seconds or 0, 'YYYYMMDD' or '') for one video: flat results often carry neither."""
    if vid in DATES:
        return DATES[vid]
    ts, ud = 0, ""
    try:
        out = ytdlp(["--no-playlist", "--skip-download", *EXTRACTOR,
                     "--print", "%(timestamp)s\t%(upload_date)s", "--", ytcore.watch_url(vid)], 25)
        parts = ((out.stdout.strip().splitlines() or [""])[-1].split("\t") + ["", ""])[:2]
        ts = int(float(parts[0])) if re.fullmatch(r"\d+(\.\d+)?", parts[0].strip()) else 0
        ud = parts[1].strip() if re.fullmatch(r"\d{8}", parts[1].strip()) else ""
    except Exception:
        pass
    if ts or ud:
        if len(DATES) > 5000:
            DATES.clear()
        DATES[vid] = (ts, ud)
    return ts, ud


def add_dates(items):
    need = [r for r in items if not r["udate"] and not r["ts"]]
    if not (SHOW_DATES and need):
        return
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=6) as ex:
        for r, (ts, ud) in zip(need, ex.map(lambda r: fetch_date(r["vid"]), need)):
            r["ts"], r["udate"] = ts, ud
    log("dates fetched in %.1fs" % (time.time() - t0))


def list_target(target, n, start=0, timeout=45):
    """Up to n results from a yt-dlp target (a search, a playlist, a channel's uploads), after the
    first start of its entries."""
    # A few extra: lives and premieres are dropped.
    out = ytdlp(["--flat-playlist", "--playlist-start", str(start + 1), "--playlist-end", str(start + n + 4),
                 "--print", ytcore.LIST_FIELDS, "--", target], timeout)
    return ytcore.parse_list(out.stdout, n), out.stderr


CHANNEL_IDS = {}   # uploads address -> its channel's id


def channel_id(videos_url):
    """The channel id (UC...) behind a channel's uploads address, "" if it can't be read."""
    if videos_url not in CHANNEL_IDS:
        try:
            out = ytdlp(["--flat-playlist", "--playlist-end", "1", "--print", "%(playlist_channel_id|)s",
                         "--", videos_url], 30)
            cid = (out.stdout.strip().splitlines() or [""])[0].strip()
        except subprocess.TimeoutExpired:
            cid = ""
        if not re.fullmatch(r"UC[\w-]{22}", cid):
            return ""
        CHANNEL_IDS[videos_url] = cid
    return CHANNEL_IDS[videos_url]


def kids_search_one(videos_url, q, n):
    """One listed channel's results for q, only its own uploads: a channel's search page also shows
    its playlists, and videos from those can be other channels'."""
    try:
        cid = channel_id(videos_url)
        if not cid:
            return [], f"could not read the channel {videos_url}"
        items, err = list_target(ytcore.channel_search_target(videos_url, q), n, timeout=30)
        return [it for it in items if it["cid"] == cid], err
    except subprocess.TimeoutExpired:
        return [], f"the channel {videos_url} timed out"


def kids_channels():
    """Kids mode's channels: their uploads addresses, from CHANNELS_FILE."""
    urls = []
    for v in load_aliases().values():
        u = ytcore.channel_videos_url(v)
        if u and u not in urls:
            urls.append(u)
    return urls


def next_start(kind, start, items):
    """Where "more results" goes on from: after the last entry used. yt-dlp's own numbering, since
    lives and premieres it listed are left out; in kids mode, the merged list's count."""
    if KIDS_MODE and kind == "search":
        return start + len(items)
    last = items[-1].get("idx", 0) if items else 0
    return last if last > start else start + len(items)


def results(kind, q, start, n):
    """(items, error, channel name) for a search or a channel listing, n results after start, at
    most a few at once. In kids mode a search looks inside the listed channels only, and a channel
    has to be one of them."""
    if not SEARCHES.acquire(timeout=60):
        return [], "busy: too many searches at once", ""
    try:
        return _results(kind, q, start, n)
    finally:
        SEARCHES.release()


def _results(kind, q, start, n):
    if kind == "channel":
        if KIDS_MODE:
            url = ytcore.channel_videos_url(q, load_aliases())
            if not url or url not in kids_channels():
                return [], "that channel is not allowed in kids mode", ""
            name = q
        else:
            url, name = find_channel(q)
            if not url:
                return [], f"no channel found for {q}", ""
        items, err = list_target(url, n, start)
        return items, err, name or q
    if not KIDS_MODE:
        items, err = list_target(ytcore.search_target(q, start + n + 4), n, start)
        return items, err, ""
    chans = kids_channels()
    if not chans:
        return [], "kids mode has no channels listed", ""
    if ytcore.YT_URL.match(q):
        return [], "addresses are not allowed in kids mode", ""
    with ThreadPoolExecutor(max_workers=min(6, len(chans))) as ex:
        found = list(ex.map(lambda c: kids_search_one(c, q, start + n), chans))
    items = ytcore.merge_round([f[0] for f in found], start, n)
    return items, ("" if items else "; ".join(f[1].strip() for f in found if f[1].strip())), ""


def find_channel(q):
    """A channel's uploads tab and name, from an address, @handle, alias or a channel search."""
    url = ytcore.channel_videos_url(q, load_aliases())
    if url:
        return url, ""
    out = ytdlp(["--flat-playlist", "--playlist-end", "1", "--print",
                 "%(id)s\t%(title,channel|)s\t%(url|)s", "--", ytcore.channel_search_url(q)], 30)
    return ytcore.parse_channel_line(out.stdout)


def tile_picture(vid):
    try:
        return urllib.request.urlopen(ytcore.thumb_source(vid), timeout=10).read()
    except Exception:
        return None


def build_tiles(search):
    import thumbs   # Pillow, only needed here

    def one(n):
        it = search.item(n)
        if not it:
            return n, thumbs.make_blank(n)
        return n, thumbs.make_tile(n, it["title"], tile_picture(it["vid"]),
                                   ytcore.pretty_date(it["ts"], it["udate"]),
                                   ytcore.pretty_duration(it["duration"]))

    with ThreadPoolExecutor(max_workers=NRESULTS) as ex:
        search.thumbs = dict(ex.map(one, range(1, NRESULTS + 1)))


def describe(search, host):
    base = PUBLIC_URL or f"http://{host}"
    return {
        "search_id": search.id,
        "slot": search.slot,
        "kind": search.kind,
        "query": search.query,
        "channel": search.title,
        "count": len(search.items),
        "offset": search.offset,
        "results": [{"n": i + 1, "title": it["title"], "channel": it["channel"], "vid": it["vid"]}
                    for i, it in enumerate(search.items)],
        "thumbs": [base + search.thumb_path(n) for n in range(1, NRESULTS + 1)],
    }


# --- streaming --------------------------------------------------------------------------------

def read_info(vid):
    """The video's info as yt-dlp extracts it, saved to a file so the download needn't extract it again."""
    out = ytdlp(["--no-playlist", "-J", *EXTRACTOR, "--", ytcore.watch_url(vid)], 40)
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError((out.stderr or "yt-dlp failed").strip()[-300:])
    info = json.loads(out.stdout)
    fd, path = tempfile.mkstemp(prefix="yt-", suffix=".info.json")
    with os.fdopen(fd, "w") as f:
        f.write(out.stdout)
    return info, path


class Session:
    def __init__(self, vid):
        self.sid = secrets.token_urlsafe(9)
        self.vid = vid
        self.q = queue.Queue(maxsize=QUEUE_CHUNKS)
        self.ready = threading.Event()
        self.done = False
        self.closed = False
        self.ever = False
        self.clients = 0
        self.owner = None
        self.created = time.time()
        self.last_detach = time.time()
        self.ready_at = time.time()
        self.info_path = None
        self.error = ""

        src = ["--", ytcore.watch_url(vid)]
        fmt = ytcore.fallback_format(MAX_HEIGHT)
        try:
            info, self.info_path = read_info(vid)
            chosen = ytcore.choose_format(info.get("formats") or [], MAX_HEIGHT, MERGE)
            if chosen and not FORMAT_ID.match(chosen):
                chosen = None   # from YouTube's answer: never anything that could read as an option
            if chosen:
                fmt, src = chosen, ["--load-info-json", self.info_path]
            log("format", vid, chosen or "none listed, trying " + fmt)
        except Exception as e:
            log("format list failed, trying", fmt, "-", e)
        self.ytdlp = subprocess.Popen(
            ["yt-dlp", "--no-playlist", "--quiet", "--no-warnings", "-f", fmt, *EXTRACTOR, "-o", "-", *src],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.ff = subprocess.Popen(
            ["ffmpeg", "-loglevel", "error", "-probesize", "65536", "-analyzeduration", "0",
             "-i", "pipe:0", "-c", "copy", "-flush_packets", "1", "-f", "mpegts", "pipe:1"],
            stdin=self.ytdlp.stdout, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.ytdlp.stdout.close()
        threading.Thread(target=self._errors, daemon=True).start()
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Timer(IDLE_REAP, self._reap).start()

    def _errors(self):
        for line in self.ytdlp.stderr:
            line = line.decode(errors="replace").strip()
            if line:
                self.error = line[-300:]
                log("yt-dlp:", self.error)

    def _pump(self):
        try:
            while not self.closed:
                chunk = self.ff.stdout.read(65536)
                if not chunk:
                    break
                while not self.closed:
                    try:
                        self.q.put(chunk, timeout=1)
                        break
                    except queue.Full:
                        continue
                if self.q.qsize() >= PREBUFFER_CHUNKS:
                    self.ready.set()
        finally:
            self.done = True
            self.ready.set()

    def _reap(self):
        if not self.ever:
            log("reap (never connected)", self.sid)
            self.kill()

    def maybe_kill(self):
        if self.clients == 0 and time.time() - self.last_detach >= DETACH_GRACE - 0.5:
            log("kill (no clients)", self.sid)
            self.kill()

    def kill(self):
        if self.closed:
            return
        self.closed = True
        with SESS_LOCK:
            SESS.pop(self.sid, None)
        for p in (self.ff, self.ytdlp):
            try:
                p.kill()
            except Exception:
                pass
        for p in (self.ff, self.ytdlp):
            try:
                p.wait(timeout=5)
            except Exception:
                pass
        if self.info_path:
            try:
                os.unlink(self.info_path)
            except OSError:
                pass


def start_session(vid):
    # One start at a time, so plays at the same moment can't all count the streams before any is
    # added and go past MAX_STREAMS.
    with STARTS:
        with SESS_LOCK:
            old = sorted(SESS.values(), key=lambda s: s.created)
        for s in old[:max(0, len(old) - MAX_STREAMS + 1)]:
            log("kill (too many streams)", s.sid)
            s.kill()
        s = Session(vid)
        with SESS_LOCK:
            SESS[s.sid] = s
    return s


def card_ffmpeg(text, secs):
    draw = ("drawtext=fontfile=%s:text='%s':fontcolor=white:fontsize=30:"
            "x=(w-text_w)/2:y=(h-text_h)/2") % (FONT_REGULAR, text)
    return ["ffmpeg", "-loglevel", "error", "-re",
            "-f", "lavfi", "-i", "color=c=0x101820:s=640x360:r=15",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
            "-vf", draw, "-t", str(secs),
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "32k", "-f", "mpegts", "pipe:1"]


def card_text(t):
    """Words safe inside ffmpeg's drawtext (no quotes, colons or backslashes)."""
    return re.sub(r"[^A-Za-z0-9 ,.!?-]", "", t or "").strip()[:60]


# --- HTTP -------------------------------------------------------------------------------------

class H(BaseHTTPRequestHandler):
    server_version = "techo5-youtube"
    timeout = 60   # a client that sends nothing, or stops reading, is dropped

    def _json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _arg(self, u, name, default=""):
        return (parse_qs(u.query).get(name, [default])[0]).strip()

    def _int(self, u, name, default):
        try:
            return int(self._arg(u, name, str(default)))
        except ValueError:
            return default

    def _allowed(self):
        if ALLOW_ANY or ytcore.client_allowed(self.client_address[0], ALLOW_NETS):
            return True
        log("refused", self.client_address[0], self.path[:80])
        self._json(403, {"error": "LAN only"})
        return False

    def do_HEAD(self):
        if not self._allowed():
            return
        u = urlparse(self.path)
        if u.path == "/stream" and self._arg(u, "s") in SESS:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
        else:
            self.send_response(404)
        self.end_headers()

    def do_GET(self):
        if not self._allowed():
            return
        u = urlparse(self.path)
        if u.path != "/health":
            log("GET", self.path[:160], self.client_address[0])
        routes = {"/search": self._search, "/channel": self._channel, "/more": self._more, "/pick": self._pick,
                  "/next": self._next, "/resolve": self._resolve, "/stream": self._stream,
                  "/loading": self._loading, "/card": self._card, "/health": self._health}
        if u.path in routes:
            return routes[u.path](u)
        m = re.fullmatch(r"/thumb/([a-z0-9]{1,16})/(\d{1,2})\.jpg", u.path)
        if m:
            return self._thumb(m.group(1), int(m.group(2)))
        self._json(404, {"error": "not found"})

    # searches

    def _finish_search(self, q, kind, items, err, title="", start=0, seen=()):
        if not items:
            return self._json(502 if err else 404, {"error": (err or "no results").strip()[-300:]})
        add_dates(items)
        s = STORE.add(q, kind, items, title, next_start(kind, start, items), seen)
        build_tiles(s)
        log(kind, repr(q), "->", len(items), "results as", s.id, "slot", s.slot)
        self._json(200, describe(s, self.headers.get("Host") or f"localhost:{PORT}"))

    def _search(self, u):
        q = ytcore.clean_query(self._arg(u, "q"))
        if not q:
            return self._json(400, {"error": "missing q"})
        n = max(1, min(self._int(u, "n", NRESULTS), NRESULTS))
        try:
            items, err, _ = results("search", q, 0, n)
        except subprocess.TimeoutExpired:
            return self._json(504, {"error": "search timed out"})
        self._finish_search(q, "search", items, err)

    def _channel(self, u):
        q = ytcore.clean_query(self._arg(u, "q"))
        if not q:
            return self._json(400, {"error": "missing q"})
        n = max(1, min(self._int(u, "n", NRESULTS), NRESULTS))
        try:
            items, err, name = results("channel", q, 0, n)
        except subprocess.TimeoutExpired:
            return self._json(504, {"error": "channel lookup timed out"})
        self._finish_search(q, "channel", items, err, name)

    def _more(self, u):
        """The next results of a search or a channel, as a search of their own (new tiles)."""
        s = STORE.get(self._arg(u, "search"))
        if not s:
            return self._json(410, {"error": "that search is gone; search again"})
        start = s.offset
        try:
            # A few spare, for the ones already shown that come back in a new order.
            items, err, name = results(s.kind, s.query, start, NRESULTS + 6)
        except subprocess.TimeoutExpired:
            return self._json(504, {"error": "search timed out"})
        items = [it for it in items if it["vid"] not in s.seen][:NRESULTS]
        if not items:
            return self._json(404, {"error": "no more results"})
        self._finish_search(s.query, s.kind, items, err, name or s.title, start, s.seen)

    def _thumb(self, ref, n):
        s = STORE.get(ref)
        b = s.thumbs.get(n) if s else None
        if not b:
            return self._json(404, {"error": "no such tile"})
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    # playing

    def _play(self, vid, title, extra=None):
        s = start_session(vid)
        s.ready.wait(timeout=START_TIMEOUT)
        if not s.ready.is_set() or (s.done and s.q.empty()):
            err = s.error or "no data from yt-dlp (timeout or failure)"
            s.kill()
            return self._json(502, {"error": err})
        host = self.headers.get("Host") or f"localhost:{PORT}"
        s.ready_at = time.time()
        log("session ready", s.sid, vid)
        self._json(200, {"title": title, "url": f"{PUBLIC_URL or 'http://' + host}/stream?s={s.sid}",
                         **(extra or {})})

    def _play_n(self, s, n):
        it = s.item(n)
        if not it:
            return self._json(404, {"error": "no such result"})
        s.last = n
        self._play(it["vid"], it["title"], {"n": n, "search_id": s.id, "count": len(s.items)})

    def _pick(self, u):
        s = STORE.get(self._arg(u, "search"))
        if not s:
            return self._json(410, {"error": "that search is gone; search again"})
        self._play_n(s, self._int(u, "n", 0))

    def _next(self, u):
        s = STORE.get(self._arg(u, "search"))
        if not s:
            return self._json(410, {"error": "no search to go on from"})
        n = s.next_n()
        if not n:
            return self._json(404, {"error": "that was the last one"})
        self._play_n(s, n)

    def _resolve(self, u):
        q = ytcore.clean_query(self._arg(u, "q"))
        if not q:
            return self._json(400, {"error": "missing q"})
        try:
            items, err, _ = results("search", q, 0, 1)
        except subprocess.TimeoutExpired:
            return self._json(504, {"error": "search timed out"})
        if not items:
            return self._json(502 if err else 404, {"error": (err or "no results").strip()[-300:]})
        self._play(items[0]["vid"], items[0]["title"])

    def _stream(self, u):
        sid = self._arg(u, "s")
        s = SESS.get(sid)
        if not s or s.closed:
            return self._json(404, {"error": "no such session"})
        me = object()
        s.owner = me
        s.ever = True
        s.clients += 1
        log("stream attach", sid, "clients=", s.clients)
        try:
            wait = s.ready_at + START_DELAY - time.time()
            if wait > 0:
                time.sleep(wait)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while s.owner is me and not s.closed:
                try:
                    chunk = s.q.get(timeout=1)
                except queue.Empty:
                    if s.done:
                        break
                    continue
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            s.clients -= 1
            s.last_detach = time.time()
            log("stream detach", sid, "clients=", s.clients)
            if s.done and s.q.empty():
                s.kill()
            else:
                threading.Timer(DETACH_GRACE, s.maybe_kill).start()

    # cards

    def _send_card(self, text, secs):
        if not CARDS.acquire(blocking=False):
            return self._json(503, {"error": "busy"})
        try:
            self._card_stream(text, secs)
        finally:
            CARDS.release()

    def _card_stream(self, text, secs):
        ff = subprocess.Popen(card_ffmpeg(text, secs), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "video/mp2t")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            while True:
                chunk = ff.stdout.read(4096)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            try:
                ff.kill()
                ff.wait(timeout=5)
            except Exception:
                pass

    def _loading(self, u):
        self._send_card("Loading %s..." % (card_text(self._arg(u, "t")) or "video"), 90)

    def _card(self, u):
        self._send_card(card_text(self._arg(u, "t")) or "...", max(2, min(self._int(u, "secs", 6), 30)))

    def _health(self, u):
        ok = bool(HEALTH["yt-dlp"] and HEALTH["ffmpeg"])
        self._json(200 if ok else 503, {"ok": ok, **HEALTH, "streams": len(SESS)})

    def log_message(self, *a):
        pass


def main():
    refresh_health()
    for tool in ("yt-dlp", "ffmpeg", "deno"):
        if not shutil.which(tool):
            log("warning:", tool, "not found on PATH")
    threading.Thread(target=updater, daemon=True).start()
    log("listening on", f"{BIND}:{PORT}", "tiles", NRESULTS, "max height", MAX_HEIGHT, "merge", MERGE)
    ThreadingHTTPServer((BIND, PORT), H).serve_forever()


if __name__ == "__main__":
    main()
