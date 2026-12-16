#!/usr/bin/env python3
"""Bake the crawled contest websites of the (private) archive repo into public, static copies.

Ruling of 2026-12-12 (it takes back decision 6 of 2026-11-24, "the archived websites are not
published"): our copy of a public website is published. What is published of a crawl:
  - its pages (HTML), transcoded to UTF-8, with the archive's banner, links rewritten;
  - their pictures, style sheets and fonts.
What is not:
  - documents and files (PDF, PostScript, Word, archives, test data, source code, plain text):
    problem statements, data and solutions have their home in the ICPC Problem Archive, and a
    results sheet, report or team list a contest cites is published by tools/bake.py already;
  - a page a contest cites as a problem (`problem`), and a page it cites as a problem set
    (`problemset`, other than one that holds only names) when the page itself reads like the
    statements (it speaks of input and output three times or more and links fewer than three
    document files); a page that hands out the set's files is a list and is published. A page
    cited as a result, report or team list too is always published;
  - scripts (a baked page is a document, as in tools/bake.py), script elements included;
  - crawls of hosts that are excluded from the Wayback Machine (the owner asked not to be archived);
  - empty crawls and crawls whose front page is a shell or an error page (contests/data/website-index.json).
A link to a page or file of the site that is not published goes to the Wayback Machine at the
page's own time (a snapshot crawl) or to the address itself (a live crawl).

Layout, in each website shard (a Pages repository beside this one, ../replay-5 ...):
  s/<contest>/<crawl>/index.html        forwards to the crawl's first page
  s/<contest>/<crawl>/<file>.html       a page, named as the crawl's manifest names its file
  s/_assets/<xx>/<sha256><ext>          a picture, style sheet or font, once per shard
A contest never moves: sites-shards.json (here, shard 1) records the shard of every contest; a new
contest goes to the last shard, and a new last shard is opened when that one is past CAP_MB.

  python3 tools/bake_sites.py --assign            # give every contest a shard (reads every manifest)
  python3 tools/bake_sites.py [--budget 150]      # bake; stops after --budget seconds, run again to go on
  python3 tools/bake_sites.py --only nordic-2005  # one contest
  python3 tools/bake_sites.py --index             # write sites-index.json (here and contests/data/)

Stdlib only. Needs ../archive and ../contests checked out beside this repository.
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parent.parent
CONTESTS = ROOT.parent / "contests"
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(CONTESTS / "tools"))
import bake  # noqa: E402  (decoding, transcoding, token redaction, Wayback chrome)
import catalogue as cat  # noqa: E402
from content_check_pack import norm_key  # noqa: E402
from resources import fmt_time, unwrap, wayback_link  # noqa: E402

TOOL = "bake_sites.py/1.2"
FIRST_SHARD = 5                 # replay-5: the year shards and the editorial shard are 1 to 4 (tools/bake.py SHARDS)
YEAR_SHARDS = {10, 11}             # numbers above FIRST_SHARD that are year shards of tools/bake.py (SHARDS), not website shards
CAP_MB = 850                    # a Pages repository holds about 1 GB
PUBLIC_ROLES = {"scoreboard", "frozen_scoreboard", "standings", "rankings", "winners", "teams", "report"}
SITE_BASE = "https://icpc-contest-archive.github.io"

HTML_TYPES = ("text/html", "application/xhtml+xml", "application/x-httpd-php")
ASSET_EXT = {"image/gif": ".gif", "image/jpeg": ".jpg", "image/jpg": ".jpg", "image/pjpeg": ".jpg", "image/png": ".png",
             "image/x-png": ".png", "image/svg+xml": ".svg", "image/x-icon": ".ico", "image/vnd.microsoft.icon": ".ico",
             "image/bmp": ".bmp", "image/x-ms-bmp": ".bmp", "image/webp": ".webp", "image/tiff": ".tif", "image/avif": ".avif",
             "text/css": ".css", "font/ttf": ".ttf", "font/otf": ".otf", "font/woff": ".woff", "font/woff2": ".woff2",
             "application/font-woff": ".woff", "application/font-woff2": ".woff2", "application/font-sfnt": ".ttf",
             "application/vnd.ms-fontobject": ".eot", "application/x-font-ttf": ".ttf", "application/x-font-woff": ".woff"}
MAGIC_EXT = {".pdf", ".ps", ".rar", ".7z", ".zip", ".xlsx", ".docx", ".pptx", ".xls", ".doc"}   # bake.file_ext: a file, not a page

# a quoted value may hold spaces ("../photos/swerc 096.jpg"); an unquoted one ends at the first
ATTR_RE = re.compile(r"""(?i)(\b(?:href|src|action|poster|data|background|lowsrc)\s*=\s*)(?:(")([^"<>]*)(")|(')([^'<>]*)(')|()([^"'\s>]+)())""")
SRCSET_RE = re.compile(r"""(?i)(\bsrcset\s*=\s*)(["'])(.*?)(\2)""", re.S)
CSS_URL_RE = re.compile(r"""(?i)url\(\s*(["']?)([^"')]+)(\1)\s*\)""")
META_REFRESH_RE = re.compile(r"""(?i)(content\s*=\s*["']\s*\d+\s*;\s*url=)([^"']+)""")
BASE_RE = re.compile(r"(?is)<base\b[^>]*>")
SCRIPT_RE = re.compile(r"(?is)<script\b[^>]*>.*?</script\s*>|<script\b[^>]*/>")
FRAMESET_RE = re.compile(r"(?i)<frameset\b")
BODY_RE = re.compile(r"(?i)<body\b[^>]*>")

BANNER_HEAD = ('<!-- baked by icpc-contest-archive/replay (tools/bake_sites.py) -->\n'
               '<meta name="robots" content="noindex">\n{canonical}\n'
               '<style>#icpc-archive-banner{{position:sticky;top:0;z-index:99999;background:#1a2634;'
               'color:#dfe7ee;font:13px/1.4 system-ui,sans-serif;padding:6px 12px;border-bottom:2px solid #4a90d9;text-align:left}}'
               '#icpc-archive-banner a{{color:#8fc1f0}}</style>\n')


def site_norm(url: str) -> str:
    """The key a crawl's pages are looked up by (as contests/tools/serve.py): no scheme, no trailing slash."""
    url = unwrap(url)[0]
    try:
        s = urlsplit(url)
        host = (s.hostname or "").lower()
        port = s.port
    except ValueError:                   # a link that is no address ("http://host:blank/")
        return url
    if port and port not in (80, 443):
        host += f":{port}"
    path = s.path or "/"
    if path != "/":
        path = path.rstrip("/")
    return f"{host}{path}{'?' + s.query if s.query else ''}"


def host_of(url: str) -> str:
    try:
        return (urlsplit(unwrap(url or "")[0]).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def excluded_hosts() -> set:
    """Hosts with an address the Wayback Machine refuses as excluded (contests/data/resources.json)."""
    out = set()
    f = CONTESTS / "data" / "resources.json"
    if f.exists():
        for v in json.loads(f.read_text())["locators"].values():
            if (v.get("wayback") or {}).get("state") == "excluded":
                out.add(host_of(v["url"]))
    out.discard("")
    return out


def statement_pages() -> tuple[set, set]:
    """norm_keys of the addresses contests cite (and not as a result, report or team list):
    as a problem; as a problem set that holds more than names."""
    out, sets = set(), set()
    contests = [c for doc in cat.load_series().values() for c in doc["contests"]] + list(cat.load_non_mainline())
    public = set()
    for c in contests:
        for s in c.get("sources") or []:
            r = set(s.get("roles") or [])
            k = norm_key(s["url"])
            if r & PUBLIC_ROLES:
                public.add(k)
            if "problem" in r:
                out.add(k)
            elif "problemset" in r and (s.get("contains") or []) != ["names"] and not s.get("judge"):
                sets.add(k)
    return out - public, sets - public - out


DOC_LINK_RE = re.compile(r"""(?i)href\s*=\s*["']?[^"'\s>]+\.(?:pdf|ps|ps\.gz|zip|doc|docx|tex|dvi|tar|tgz|gz|rar)\b""")
IO_RE = re.compile(r"(?i)\binput\b|\boutput\b")


def reads_like_statements(raw: bytes) -> bool:
    raw, _how = bake.decoded(raw)
    t = raw.decode("utf-8", "replace")
    text = re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", "", t))
    return len(IO_RE.findall(text)) >= 3 and len(DOC_LINK_RE.findall(t)) < 3


def kind_of(url: str, page: dict, raw: bytes | None = None) -> str:
    """html · asset · script · document (anything else: not published)."""
    ct = str(page.get("ctype") or "").split(";")[0].strip().lower()
    name = page.get("file") or ""
    if ct in ("application/javascript", "text/javascript", "application/x-javascript") or name.endswith(".js"):
        return "script"
    if ct in ASSET_EXT:
        return "asset"
    if ct in HTML_TYPES or (ct == "application/octet-stream" and name.endswith((".html", ".htm"))):
        return "html"
    return "document"


def year_of(contest: str) -> int:
    m = re.search(r"-(\d{4})$", contest or "")
    return int(m.group(1)) if m else 0


def repo_name(n: int) -> str:
    return f"replay-{n}"


def load_sites() -> list:
    """The crawls that are website copies (not empty, not a shell), oldest contests first."""
    sites = json.loads((CONTESTS / "data" / "website-index.json").read_text())["sites"]
    return sorted(sites, key=lambda e: (year_of(e["contest"]), e["contest"], e["dir"]))


def why_not(e: dict, excl: set) -> str | None:
    if e.get("empty"):
        return "empty crawl"
    if e.get("shell"):
        return "front page is a shell or an error page"
    if host_of(e.get("seed") or "") in excl:
        return "host excluded from the Wayback Machine"
    return None


def assign(arch: Path) -> int:
    """Give every contest with a website copy a shard, by year, filling each shard to CAP_MB of pages plus
    assets not yet in it. Contests that have a shard keep it."""
    f = ROOT / "sites-shards.json"
    state = json.loads(f.read_text()) if f.exists() else {"cap_mb": CAP_MB, "contests": {}, "mb": {}}
    had = dict(state["contests"])
    excl = excluded_hosts()
    size: dict = {}                      # repo -> bytes
    seen: dict = {}                      # repo -> asset hashes
    per: dict = {}                       # contest -> [(kind, sha, size)]
    for e in load_sites():
        if why_not(e, excl):
            continue
        m = json.loads((arch / e["dir"] / "site-manifest.json").read_text())
        for u, p in (m.get("pages") or {}).items():
            if p.get("file"):
                k = kind_of(u, p)
                if k in ("html", "asset"):
                    per.setdefault(e["contest"], []).append((k, p.get("sha256"), p.get("size") or 0))
    def add(repo, rows):
        s = seen.setdefault(repo, set())
        n = 0
        for k, sha, sz in rows:
            if k == "asset":
                if sha in s:
                    continue
                s.add(sha)
            n += sz + (700 if k == "html" else 0)
        size[repo] = size.get(repo, 0) + n
        return n
    for c, repo in had.items():          # what is placed already
        if c in per:
            add(repo, per[c])
    last = max([int(r.rsplit("-", 1)[1]) for r in had.values()] or [FIRST_SHARD])
    for c in sorted(per, key=lambda c: (year_of(c), c)):
        if c in had:
            continue
        repo = repo_name(last)
        need = sum(sz for _k, _s, sz in per[c])
        if size.get(repo, 0) and size.get(repo, 0) + need > CAP_MB * 1e6:
            last += 1
            while last in YEAR_SHARDS:   # a number a year shard of tools/bake.py took (replay-10, 2026-12-15)
                last += 1
            repo = repo_name(last)
        state["contests"][c] = repo
        add(repo, per[c])
    state["cap_mb"] = CAP_MB
    state["mb"] = {r: round(b / 1e6) for r, b in sorted(size.items())}
    state["years"] = {}
    for c, r in state["contests"].items():
        y = year_of(c)
        lo, hi = state["years"].get(r, (y, y))
        state["years"][r] = (min(lo, y), max(hi, y))
    f.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    print(f"{len(state['contests'])} contests ({len(state['contests']) - len(had)} new) in {len(size)} shards:")
    for r in sorted(size, key=lambda r: int(r.rsplit('-', 1)[1])):
        print(f"  {r}: {size[r] / 1e6:.0f} MB, contests of {state['years'][r][0]} to {state['years'][r][1]}")
    return 0


class Crawl:
    def __init__(self, e: dict, arch: Path, repo: str, statements: tuple):
        self.e, self.repo = e, repo
        self.contest = e["contest"]
        self.name = e["dir"].rsplit("/", 1)[-1]
        self.src = arch / e["dir"]
        self.m = json.loads((self.src / "site-manifest.json").read_text())
        self.pages = self.m.get("pages") or {}
        self.lookup: dict = {}
        for u in self.pages:
            self.lookup.setdefault(site_norm(u), u)
        self.root = ROOT.parent / repo
        self.out = self.root / "s" / self.contest / self.name
        self.rel = f"s/{self.contest}/{self.name}"
        self.left: dict = {}
        self.where: dict = {}            # page url -> path in the shard, for what is published
        for u, p in self.pages.items():
            if not p.get("file"):
                continue
            k = kind_of(u, p)
            if k == "html":
                nk = norm_key(unwrap(u)[0])
                if nk in statements[0]:
                    k = "statement page"
                elif nk in statements[1]:
                    f = self.src / "files" / p["file"]
                    if f.exists() and reads_like_statements(f.read_bytes()):
                        k = "statement page"
            if k == "html":
                self.where[u] = f"{self.rel}/{Path(p['file']).stem}.html"
            elif k == "asset":
                ext = ASSET_EXT[str(p["ctype"]).split(";")[0].strip().lower()]
                sha = p.get("sha256") or Path(p["file"]).stem
                self.where[u] = f"s/_assets/{sha[:2]}/{sha}{ext}"
            else:
                self.left[k] = self.left.get(k, 0) + 1

    def seed(self) -> str | None:
        s = self.e.get("seed")
        if s in self.where and self.where[s].endswith(".html"):
            return s
        k = self.lookup.get(site_norm(s or ""))
        if k in self.where and self.where[k].endswith(".html"):
            return k
        # the crawl starts at a file, a picture or a page we do not publish: its shallowest page stands in
        pages = [(self.pages[u].get("depth", 99), i, u) for i, u in enumerate(self.where) if self.where[u].startswith(self.rel + "/")]
        return min(pages)[2] if pages else None

    def target(self, raw: str, page_url: str, page_ts: str | None, here: str, flag: str = "") -> str | None:
        raw = raw.strip()
        if not raw or raw.startswith(("#", "javascript:", "mailto:", "data:", "tel:", "about:")):
            return None
        try:
            absu = urljoin(page_url, html.unescape(raw))
        except ValueError:
            return None
        frag = ""
        if "#" in absu:
            absu, frag = absu.split("#", 1)
            frag = "#" + frag
        key = self.lookup.get(site_norm(absu)) or self.lookup.get(site_norm(absu.replace(" ", "%20")))
        if key and key in self.where:
            return os.path.relpath(self.where[key], os.path.dirname(here)) + frag
        absu = absu.replace(" ", "%20")
        raw_u, ts, via = unwrap(absu)
        if via:                          # a wrapper link: keep it pinned
            if not raw_u.startswith(("http://", "https://")):
                return raw_u + frag
            return (wayback_link(raw_u, ts, flag) if ts else absu) + frag
        if not absu.startswith(("http://", "https://")):
            return None
        if self.m.get("mode") == "wayback" or page_ts:
            return f"https://web.archive.org/web/{page_ts or self.m.get('pivot') or '2'}{flag}/{absu}{frag}"
        return absu + frag               # a live crawl: the address itself

    def page(self, url: str, raw: bytes, stats: dict) -> bytes | None:
        p = self.pages[url]
        raw, how = bake.decoded(raw)
        if bake.undecoded(raw):
            stats["not published: compressed body, no decoder here"] = stats.get("not published: compressed body, no decoder here", 0) + 1
            return None
        if bake.file_ext(raw) in MAGIC_EXT:
            stats["not published: a file served as a page"] = stats.get("not published: a file served as a page", 0) + 1
            return None
        raw_url, ts, via = unwrap(url)
        page_ts = p.get("wayback_timestamp") or ts
        raw, enc = bake.to_utf8(raw, str(p.get("ctype") or ""), raw_url)
        if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
            try:
                raw, enc = raw.decode("utf-16").encode("utf-8"), "utf-16"
            except UnicodeDecodeError:
                return None
        raw = bake.redact_tokens(raw)
        raw, _n = bake.redact_session(raw)
        if via:
            raw, _s = bake.strip_wayback(raw)
        text = raw.decode("utf-8", errors="replace")
        here = self.where[url]
        text = BASE_RE.sub("", text)
        text = SCRIPT_RE.sub("", text)
        text = re.sub(r"(?i)<script\b", '<script type="text/plain"', text)   # one that never closes: it does not run

        def attr(mo):
            value = next(v for v in (mo.group(3), mo.group(6), mo.group(9)) if v is not None)
            t = self.target(value, url, page_ts, here)
            return mo.group(0) if t is None else f'{mo.group(1)}"{html.escape(t, quote=True)}"'

        def srcset(mo):
            parts = []
            for cand in mo.group(3).split(","):
                bits = cand.strip().split(None, 1)
                if not bits:
                    continue
                t = self.target(bits[0], url, page_ts, here, "im_")
                bits[0] = html.escape(t, quote=True) if t else bits[0]
                parts.append(" ".join(bits))
            return f"{mo.group(1)}{mo.group(2)}{', '.join(parts)}{mo.group(4)}"

        def cssurl(mo):
            t = self.target(mo.group(2), url, page_ts, here, "im_")
            return mo.group(0) if t is None else f"url({mo.group(1)}{t}{mo.group(3)})"

        def refresh(mo):
            t = self.target(mo.group(2), url, page_ts, here)
            return mo.group(0) if t is None else f"{mo.group(1)}{html.escape(t, quote=True)}"

        text = ATTR_RE.sub(attr, text)
        text = SRCSET_RE.sub(srcset, text)
        text = CSS_URL_RE.sub(cssurl, text)
        text = META_REFRESH_RE.sub(refresh, text)

        if page_ts:
            prov = f"Wayback snapshot {fmt_time(page_ts)}"
        else:
            prov = f"live crawl {str(self.m.get('fetched', ''))[:10]}"
        shown = f"{raw_url[:100]} ({fmt_time(page_ts)})" if page_ts else raw_url[:100]
        wb = wayback_link(raw_url, page_ts or (self.m.get("pivot") if self.m.get("mode") == "wayback" else None))
        banner = (f'<div id="icpc-archive-banner"><b><a href="{SITE_BASE}/contests/">ICPC contest archive</a></b> '
                  f'&mdash; archived copy of <a href="{html.escape(raw_url, True)}">{html.escape(shown)}</a> '
                  f'({html.escape(prov)}; website copy, {sum(1 for w in self.where.values() if w.endswith(".html"))} pages) &middot; '
                  f'catalogue: <a href="{SITE_BASE}/contests/contest/{self.contest}.html">{self.contest}</a> &middot; '
                  f'<a href="{html.escape(wb, True)}">wayback</a> &middot; <a href="{html.escape(raw_url, True)}">live</a></div>\n')
        head = BANNER_HEAD.format(canonical=f'<link rel="canonical" href="{html.escape(raw_url, True)}">')
        if enc and not re.search(r"(?i)<meta[^>]+charset", text[:4096]):
            head = '<meta charset="utf-8">\n' + head
        mo = re.search(r"(?i)<head\b[^>]*>", text)
        text = text[:mo.end()] + "\n" + head + text[mo.end():] if mo else head + text
        if FRAMESET_RE.search(text) and not BODY_RE.search(text.split("<frameset", 1)[0].split("<FRAMESET", 1)[0]):
            stats["framesets (no banner: the frames carry it)"] = stats.get("framesets (no banner: the frames carry it)", 0) + 1
        else:
            mo = BODY_RE.search(text)
            if mo:
                text = text[:mo.end()] + "\n" + banner + text[mo.end():]
            else:
                mo = re.search(r"(?i)</head\s*>", text)
                text = text[:mo.end()] + "\n" + banner + text[mo.end():] if mo else text + "\n" + banner
        return text.encode("utf-8")

    def css(self, url: str, raw: bytes) -> bytes:
        raw, _how = bake.decoded(raw)
        text = raw.decode("utf-8", errors="replace")
        here = self.where[url]
        ts = self.pages[url].get("wayback_timestamp") or unwrap(url)[1]

        def cssurl(mo):
            t = self.target(mo.group(2), url, ts, here, "im_")
            return mo.group(0) if t is None else f"url({mo.group(1)}{t}{mo.group(3)})"
        return CSS_URL_RE.sub(cssurl, text).encode("utf-8")

    def bake(self, stats: dict) -> dict:
        seed = self.seed()
        if not seed:
            return {"published": False, "why": "holds no page we publish (files only)"}
        self.out.mkdir(parents=True, exist_ok=True)
        keep = {"index.html"}
        n_pages = n_assets = size = 0
        for url, where in self.where.items():
            p = self.pages[url]
            f = self.src / "files" / p["file"]
            if not f.exists():
                stats["file missing in the archive"] = stats.get("file missing in the archive", 0) + 1
                continue
            dest = self.root / where
            if where.endswith(".html") and where.startswith(self.rel + "/"):
                body = self.page(url, f.read_bytes(), stats)
                if body is None:
                    self.left["page not decodable or a file"] = self.left.get("page not decodable or a file", 0) + 1
                    continue
                dest.write_bytes(body)
                keep.add(dest.name)
                n_pages += 1
                size += len(body)
            else:
                n_assets += 1
                if dest.exists():
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                body = f.read_bytes()
                if where.endswith(".css"):
                    # a style sheet's own links are relative to the pool; it is kept once, as its first crawl has it
                    body = self.css(url, body)
                else:
                    body, _how = bake.decoded(body) if body[:3] == b"\x1f\x8b\x08" else (body, None)
                dest.write_bytes(body)
                size += len(body)
        first = os.path.basename(self.where[seed])
        raw_seed = unwrap(seed)[0]
        (self.out / "index.html").write_text(
            f'<!doctype html><html><head><meta charset="utf-8"><meta name="robots" content="noindex">\n'
            f'<meta http-equiv="refresh" content="0; url={first}"><title>{html.escape(self.contest)}: archived website</title></head>\n'
            f'<body><p>ICPC contest archive: our copy of <a href="{html.escape(raw_seed, True)}">{html.escape(raw_seed)}</a>, '
            f'the website of <a href="{SITE_BASE}/contests/contest/{self.contest}.html">{self.contest}</a>. '
            f'<a href="{first}">Open its first page</a>.</p></body></html>\n')
        for old in self.out.iterdir():   # pages of an earlier bake that the crawl no longer has
            if old.is_file() and old.name not in keep:
                try:
                    old.unlink()
                except OSError:
                    pass
        return {"published": True, "first": first, "pages": n_pages, "assets": n_assets, "bytes_written": size,
                "left_out": dict(sorted(self.left.items()))}


def shard_files(repo: str, years) -> None:
    sroot = ROOT.parent / repo
    (sroot / "s").mkdir(parents=True, exist_ok=True)
    (sroot / ".nojekyll").write_text("")
    n = repo.rsplit("-", 1)[1]
    span = f"contests of {years[0]} to {years[1]}" if years else "contests"
    (sroot / "404.html").write_text("""<!doctype html><html><head><meta charset="utf-8">
<meta name="robots" content="noindex"><title>Not in this archive</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:15vh auto;padding:0 1rem}</style>
</head><body><h1>Not in this archive shard</h1>
<p>The page you followed a link to isn't part of this copy of the website.</p>
<p>Try the <a id="wb" href="https://web.archive.org/">Wayback Machine</a>, or start from the
<a href="https://icpc-contest-archive.github.io/contests/">ICPC contest catalogue</a>.</p>
</body></html>""")
    (sroot / "index.html").write_text(f"""<!doctype html><html><head><meta charset="utf-8">
<title>ICPC contest archive — archived websites</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:15vh auto;padding:0 1rem}}</style>
</head><body><h1>ICPC contest archive — replay shard {n}</h1>
<p>Copies of archived ICPC contest websites ({span}). There is no index here by design — browse
via the <a href="https://icpc-contest-archive.github.io/contests/">contest catalogue</a>,
where every archived website is linked from its contest.</p></body></html>""")
    (sroot / "README.md").write_text(f"""# ICPC contest archive — replay (shard {n})

**This repo is a build output.** Do not edit by hand: everything in it is generated by
`tools/bake_sites.py` of the [replay](https://github.com/icpc-contest-archive/replay) repository
(shard 1) from the private `archive` repo. This shard holds copies of contest websites
({span}): their pages, pictures and style sheets, without scripts and without problem
statements, test data and solutions.

Served via GitHub Pages (from branch, root).
Browse via the [contest catalogue](https://icpc-contest-archive.github.io/contests/).
""")


def write_index(state: dict, shards: dict) -> None:
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    sites = [dict(v, dir=d) for d, v in sorted(state["crawls"].items()) if v.get("published")]
    out = {"generated": now, "tool": TOOL, "repos": sorted({s["repo"] for s in sites}, key=lambda r: int(r.rsplit("-", 1)[1])),
           "sites": [{"contest": s["contest"], "dir": s["dir"], "repo": s["repo"], "path": s["path"], "pages": s["pages"],
                      "assets": s["assets"], **({"left_out": s["left_out"]} if s.get("left_out") else {})} for s in sites],
           "not_published": [{"dir": d, "why": v["why"]} for d, v in sorted(state["crawls"].items()) if not v.get("published")]}
    text = json.dumps(out, indent=1, ensure_ascii=False) + "\n"
    (ROOT / "sites-index.json").write_text(text)
    (CONTESTS / "data" / "sites-index.json").write_text(text)
    print(f"sites-index.json: {len(out['sites'])} websites published in {len(out['repos'])} shards, {len(out['not_published'])} not published")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", default=str(ROOT.parent / "archive"))
    ap.add_argument("--assign", action="store_true", help="give every contest a shard, write sites-shards.json")
    ap.add_argument("--index", action="store_true", help="write sites-index.json from what is baked")
    ap.add_argument("--only", default="", help="comma list of contests to bake (again)")
    ap.add_argument("--again", action="store_true", help="bake crawls that are baked already too")
    ap.add_argument("--budget", type=int, default=0, help="stop after this many seconds (run again to go on)")
    args = ap.parse_args()
    arch = Path(args.archive)
    if args.assign:
        return assign(arch)
    sf = ROOT / "sites-shards.json"
    if not sf.exists():
        print("run with --assign first")
        return 1
    shards = json.loads(sf.read_text())
    stf = ROOT / "sites-state.json"
    state = json.loads(stf.read_text()) if stf.exists() else {"crawls": {}}
    if args.index:
        write_index(state, shards)
        return 0
    only = {x for x in args.only.split(",") if x}
    excl = excluded_hosts()
    statements = statement_pages()
    for repo in sorted(set(shards["contests"].values())):
        shard_files(repo, (shards.get("years") or {}).get(repo))
    t0 = time.time()
    stats: dict = {}
    done = left = 0
    for e in load_sites():
        if only and e["contest"] not in only:
            continue
        d = e["dir"]
        sig = f"{TOOL}:{e.get('fetched')}:{e.get('pages')}:{e.get('bytes')}"
        was = state["crawls"].get(d)
        if was and was.get("sig") == sig and not args.again and not only:
            continue
        if args.budget and time.time() - t0 > args.budget:
            left += 1
            continue
        why = why_not(e, excl)
        repo = shards["contests"].get(e["contest"])
        if not why and not repo:
            why = "holds no page we publish (files only)"
        if why:
            state["crawls"][d] = {"sig": sig, "contest": e["contest"], "published": False, "why": why}
            continue
        try:
            c = Crawl(e, arch, repo, statements)
            r = c.bake(stats)
        except Exception as ex:          # one crawl must not stop the run; it is tried again next time
            print(f"failed: {d}: {type(ex).__name__}: {ex}", file=sys.stderr)
            stats["crawls that failed"] = stats.get("crawls that failed", 0) + 1
            continue
        state["crawls"][d] = {"sig": sig, "contest": e["contest"], "repo": repo, "path": c.rel + "/", **r}
        done += 1
        if done % 25 == 0:
            stf.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    gone = [d for d in state["crawls"] if d not in {e["dir"] for e in load_sites()}]
    for d in gone:                       # a crawl that left the website index
        state["crawls"].pop(d)
    stf.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    if stats:
        print(stats)
    print(f"baked {done} crawls in {time.time() - t0:.0f} s; {left} left for another run")
    if not left:
        write_index(state, shards)
    return 0


if __name__ == "__main__":
    sys.exit(main())
