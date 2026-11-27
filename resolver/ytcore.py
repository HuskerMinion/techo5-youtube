"""The resolver's pure parts: no network, no subprocesses, no Pillow.

Everything here is covered by tests/test_ytcore.py, so it can be checked without YouTube, Docker or
Home Assistant.
"""
import datetime
import ipaddress
import re
import urllib.parse
import secrets
import threading
import time
from urllib.parse import quote_plus

YT_URL = re.compile(r"^https?://(www\.|m\.|music\.)?(youtube\.com|youtu\.be)/", re.I)
CHANNEL_URL = re.compile(
    r"^https?://(www\.|m\.)?youtube\.com/(@[\w.-]+|channel/UC[\w-]{22}|c/[\w.-]+|user/[\w.-]+)", re.I)
HANDLE = re.compile(r"^@[\w.-]{3,30}$")
VID = re.compile(r"^[A-Za-z0-9_-]{11}$")
SEARCH_ID = re.compile(r"^[a-z0-9]{6,16}$")
SLOTS = ("a", "b")
MAX_QUERY = 200

# Audio the TECHO5 player takes in an MPEG-TS stream, best first.
AUDIO_OK = ("mp4a", "opus", "mp3", "ac-3")


# --- queries and URLs --------------------------------------------------------------------------

def clean_query(q):
    """A spoken or typed query, trimmed and bounded. Leading dashes are dropped so nothing can look
    like a yt-dlp option (the command line also puts "--" before it)."""
    q = re.sub(r"\s+", " ", (q or "")).strip()
    q = q.lstrip("-").strip()
    return q[:MAX_QUERY]


def channel_search_target(channel_videos, q):
    """A search inside one channel, from its uploads address (https://www.youtube.com/@x/videos)."""
    base = channel_videos[: -len("/videos")] if channel_videos.endswith("/videos") else channel_videos
    return base + "/search?query=" + urllib.parse.quote(clean_query(q))


def merge_round(lists, start, n):
    """Results from several channels, one from each in turn, without repeats: n of them after the
    first start."""
    out, seen, i = [], set(), 0
    while any(i < len(l) for l in lists):
        for l in lists:
            if i < len(l) and l[i]["vid"] not in seen:
                seen.add(l[i]["vid"])
                out.append(l[i])
        i += 1
    return out[start:start + n]


def search_target(q, n):
    """What yt-dlp is given for a search of n results: a YouTube address as it is, otherwise
    ytsearchN:words."""
    q = clean_query(q)
    if not q:
        raise ValueError("empty query")
    if YT_URL.match(q):
        return q
    n = max(1, min(int(n), 50))
    return f"ytsearch{n}:{q}"


def watch_url(vid):
    if not VID.match(vid or ""):
        raise ValueError("not a video id: %r" % vid)
    return f"https://www.youtube.com/watch?v={vid}"


def thumb_source(vid):
    """YouTube's 16:9 thumbnail (no letterbox bars) for a video id."""
    if not VID.match(vid or ""):
        raise ValueError("not a video id: %r" % vid)
    return f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg"


def channel_search_url(q):
    """YouTube's results page filtered to channels (sp=EgIQAg== is the 'Channel' filter)."""
    return "https://www.youtube.com/results?search_query=%s&sp=EgIQAg%%3D%%3D" % quote_plus(clean_query(q))


def normalize_name(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def channel_videos_url(q, aliases=None):
    """A channel's uploads tab when q names one directly: a channel address, an @handle, or a name
    in the aliases file. None when q has to be searched for."""
    q = clean_query(q)
    if not q:
        return None
    for name, url in (aliases or {}).items():
        if normalize_name(name) == normalize_name(q):
            q = url.strip()
            break
    m = CHANNEL_URL.match(q)
    if m:
        return "https://www.youtube.com/%s/videos" % m.group(2)
    if HANDLE.match(q):
        return f"https://www.youtube.com/{q}/videos"
    return None


def channel_videos_from_entry(url_or_id):
    """The uploads tab for a channel search result (its URL or its UC... id)."""
    s = (url_or_id or "").strip()
    m = CHANNEL_URL.match(s)
    if m:
        return "https://www.youtube.com/%s/videos" % m.group(2)
    if re.fullmatch(r"UC[\w-]{22}", s):
        return f"https://www.youtube.com/channel/{s}/videos"
    return None


# --- yt-dlp output -----------------------------------------------------------------------------

# One line per entry from yt-dlp --flat-playlist --print LIST_FIELDS.
LIST_FIELDS = ("%(id)s\t%(title)s\t%(channel,uploader|)s\t%(upload_date|)s\t%(duration|)s\t%(live_status|)s"
               "\t%(timestamp|)s\t%(channel_id|)s\t%(playlist_index|)s")


def parse_list(stdout, n):
    """yt-dlp's printed lines as up to n results. Lives and premieres are left out: the Show plays
    a recorded video, not a live stream."""
    res = []
    for line in (stdout or "").splitlines():
        if "\t" not in line:
            continue
        vid, title, channel, udate, dur, live, ts, cid, idx = [p.strip() for p in (line.split("\t") + [""] * 9)[:9]]
        if not VID.match(vid):
            continue
        if live in ("is_live", "is_upcoming", "post_live"):
            continue
        res.append({
            "vid": vid,
            "title": title if title and title != "NA" else vid,
            "channel": "" if channel == "NA" else channel,
            "udate": udate if re.fullmatch(r"\d{8}", udate) else "",
            "ts": int(float(ts)) if re.fullmatch(r"\d+(\.\d+)?", ts) else 0,
            "duration": int(float(dur)) if re.fullmatch(r"\d+(\.\d+)?", dur) else 0,
            "cid": cid if cid != "NA" else "",
            "idx": int(idx) if idx.isdigit() else 0,   # its place in what yt-dlp listed, from 1
        })
        if len(res) >= n:
            break
    return res


def parse_channel_line(stdout):
    """The first channel from a channel search: (uploads URL, name), or (None, "")."""
    for line in (stdout or "").splitlines():
        parts = (line.split("\t") + ["", ""])[:3]
        url = channel_videos_from_entry(parts[2].strip()) or channel_videos_from_entry(parts[0].strip())
        if url:
            name = parts[1].strip()
            return url, "" if name == "NA" else name
    return None, ""


# --- format choice -----------------------------------------------------------------------------

def _codec(s):
    return (s or "none").lower()


def _audio_rank(acodec):
    a = _codec(acodec)
    for i, ok in enumerate(AUDIO_OK):
        if a.startswith(ok):
            return len(AUDIO_OK) - i
    return 0


def choose_format(formats, max_height=720, allow_merge=False):
    """The yt-dlp format the Show can play: H.264 video at max_height or less with audio it takes.

    A muxed format (one file, video and audio) is preferred: it streams through a pipe as it is
    (format 18, 360p, is the one nearly every YouTube video has). With allow_merge, a separate
    H.264 video and audio pair is taken when it is taller than the best muxed one; yt-dlp then has
    ffmpeg join them on the fly. None when nothing fits.
    """
    def usable(f):
        return (f.get("protocol") or "https").startswith("http") and not f.get("has_drm")

    def height(f):
        return int(f.get("height") or 0)

    muxed = [f for f in formats if usable(f)
             and _codec(f.get("vcodec")).startswith("avc1") and _audio_rank(f.get("acodec"))
             and 0 < height(f) <= max_height]
    muxed.sort(key=lambda f: (height(f), _audio_rank(f.get("acodec")), f.get("tbr") or 0))
    best = muxed[-1] if muxed else None

    if allow_merge:
        videos = [f for f in formats if usable(f) and _codec(f.get("vcodec")).startswith("avc1")
                  and _codec(f.get("acodec")) == "none" and 0 < height(f) <= max_height]
        audios = [f for f in formats if usable(f) and _codec(f.get("vcodec")) == "none"
                  and _audio_rank(f.get("acodec"))]
        if videos and audios:
            videos.sort(key=lambda f: (height(f), f.get("fps") or 0, f.get("tbr") or 0))
            audios.sort(key=lambda f: (_audio_rank(f.get("acodec")), f.get("abr") or 0))
            v, a = videos[-1], audios[-1]
            if best is None or height(v) > height(best):
                return f"{v['format_id']}+{a['format_id']}"
    return best["format_id"] if best else None


def fallback_format(max_height=720):
    """The format string used when the video's formats could not be read first (Stoney's original
    choice): 18, else any muxed H.264/AAC at max_height or less."""
    return f"18/best[vcodec^=avc1][acodec^=mp4a][height<={int(max_height)}]"


# --- text on tiles -----------------------------------------------------------------------------

EMOJI = re.compile(r"[\U00010000-\U0010FFFF☀-➿️‍]")


def tile_title(title):
    """A title as a tile draws it: no emoji or symbols the font has no glyphs for, one space each."""
    return re.sub(r"\s+", " ", EMOJI.sub("", title or "")).strip()


def pretty_duration(secs):
    secs = int(secs or 0)
    if secs <= 0:
        return ""
    h, rest = divmod(secs, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def pretty_date(ts, ud="", now=None):
    """'12 min ago' / '5 hr ago' (under 48 h) / '3 days ago' (under 2 weeks) / 'Nov 4' /
    'Dec 30, 2025'. ts is epoch seconds or 0, ud 'YYYYMMDD' or ''."""
    now = time.time() if now is None else now
    today = datetime.datetime.fromtimestamp(now).date()
    if ts:
        age = max(0, now - ts)
        if age < 3600:
            return f"{max(1, int(age // 60))} min ago"
        if age < 48 * 3600:
            return f"{int(age // 3600)} hr ago"
        if age < 14 * 86400:
            return f"{int(age // 86400)} days ago"
        dt = datetime.datetime.fromtimestamp(ts)
    elif re.fullmatch(r"\d{8}", ud or ""):
        dt = datetime.datetime.strptime(ud, "%Y%m%d")
        days = (today - dt.date()).days
        if days <= 0:
            return "Today"
        if days == 1:
            return "Yesterday"
        if days < 14:
            return f"{days} days ago"
    else:
        return ""
    day = f"{dt.strftime('%b')} {dt.day}"
    return day if dt.year == today.year else f"{day}, {dt.year}"


# --- who may ask -------------------------------------------------------------------------------

def parse_nets(s):
    nets = []
    for part in (s or "").replace(";", ",").split(","):
        part = part.strip()
        if part:
            nets.append(ipaddress.ip_network(part, strict=False))
    return nets


def client_allowed(addr, extra_nets=()):
    """LAN only: loopback, private and link-local addresses, and any networks added (a VPN's)."""
    try:
        ip = ipaddress.ip_address((addr or "").split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_private or ip.is_link_local:
        return True
    return any(ip in n for n in extra_nets)


# --- searches ----------------------------------------------------------------------------------

class Search:
    def __init__(self, sid, slot, query, kind, items, title="", offset=0, seen=()):
        self.id = sid
        # Every video shown in this search's earlier pages and this one: YouTube orders a search a
        # little differently each time it is asked, so "more" leaves out what was already shown.
        self.seen = set(seen) | {it["vid"] for it in items}
        self.offset = offset      # where "more results" starts: entries listed before it
        self.slot = slot
        self.query = query
        self.kind = kind          # "search" or "channel"
        self.items = items        # [{"vid", "title", ...}], n = index + 1
        self.title = title        # a channel's name
        self.thumbs = {}          # n -> JPEG bytes
        self.created = time.time()
        self.last = 0             # the n played last, for "next video"

    def item(self, n):
        return self.items[n - 1] if 1 <= n <= len(self.items) else None

    def next_n(self):
        """The result after the one played last; None at the end of the list."""
        n = self.last + 1
        return n if n <= len(self.items) else None

    def thumb_path(self, n):
        return f"/thumb/{self.id}/{n}.jpg"


class SearchStore:
    """The last few searches, each with an id of its own, so a picture or a pick names the search it
    belongs to and an old one can't be mistaken for a new one.

    Searches also take turns at two slots, a and b. The picker dashboard has one view for each slot,
    with addresses /thumb/a/N.jpg and /thumb/b/N.jpg, and Home Assistant shows the slot a search
    landed in. TECHO5 keeps a drawn dashboard's pictures by address, so every search changes the view
    the device shows, and the device fetches its pictures afresh.
    """

    def __init__(self, keep=6, token=None):
        self.keep = max(2, keep)
        self._token = token or (lambda: secrets.token_hex(5))
        self._lock = threading.Lock()
        self._list = []   # oldest first
        self._turn = 0

    def add(self, query, kind, items, title="", offset=0, seen=()):
        with self._lock:
            sid = self._token()
            while not SEARCH_ID.match(sid) or any(s.id == sid for s in self._list):
                sid = self._token()
            slot = SLOTS[self._turn % len(SLOTS)]
            self._turn += 1
            s = Search(sid, slot, query, kind, items, title, offset, seen)
            self._list.append(s)
            del self._list[:-self.keep]
            return s

    def get(self, ref=""):
        """A search by its id, by its slot (the newest in it), or the newest of all for ""."""
        ref = (ref or "").strip().lower()
        with self._lock:
            if not self._list:
                return None
            if not ref:
                return self._list[-1]
            if ref in SLOTS:
                for s in reversed(self._list):
                    if s.slot == ref:
                        return s
                return None
            if not SEARCH_ID.match(ref):
                return None
            for s in self._list:
                if s.id == ref:
                    return s
            return None
