#!/usr/bin/env python3
"""Bake the public replay tree from the (private) archive repo.

Reads ../archive/index.json and copies each matched capture into a/<path>, injecting
a small ASCII-only header block: noindex, canonical to the original URL, and a
provenance banner with live/wayback links. Writes replay-index.json (also meant to be
copied to ../contests/data/replay-index.json so the site build can link here).

Stdlib only. Re-runnable: existing files are rewritten (this whole tree is a build
output; the archive repo is the canonical store).
"""
from __future__ import annotations

import argparse
import datetime
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Shards (2026-11-17). One Pages repository holds about 1 GB, and the tree is past that, so it is
# split by the year in the contest's id: (shard, repository, last year it holds). Each shard is a
# checkout beside this one (../replay-2, ...), is self-contained (its own a/_assets, 404.html,
# index.html, replay-index.json) and is served at https://icpc-contest-archive.github.io/<repository>/.
# A contest never moves: when the last shard fills, give it an end year and add a new last one.
# This repository (shard 1) also carries the tool and the index of every shard.
# Editorials (published from 2026-12-05) and online judges' pages that show a contest's problem list
# (2026-12-06) are a shard of their own, every year in one: they fit none of the year shards, whose
# contests never move. Its "last year" is None: it is not a year shard. Problem pages are never published.
SHARDS = ((1, "replay", 2018), (2, "replay-2", 2022), (3, "replay-3", 9999), (4, "replay-4", None))
EDITORIAL_SHARD = (4, "replay-4")


def shard_of(contest: str, artifact: str | None = None) -> tuple[int, str]:
    if artifact == "editorial":
        return EDITORIAL_SHARD
    m = re.search(r"-(\d{4})$", contest or "")
    y = int(m.group(1)) if m else 0
    years = [(n, repo, last) for n, repo, last in SHARDS if last is not None]
    return next(((n, repo) for n, repo, last in years if y <= last), years[-1][:2])


# Other people's access tokens in a page's own scripts (a map on a team list) are not ours to
# republish, and GitHub refuses a push that carries one (2026-11-16: Mapbox, swerc-2017/2018 teams).
TOKEN_RE = re.compile(rb"\b[ps]k\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}")


def redact_tokens(raw: bytes) -> bytes:
    return TOKEN_RE.sub(b"token-removed-by-icpc-contest-archive", raw)


# The standings pages we rendered ourselves say in their first line where their rows were fetched.
# That is not published (ruling of 2026-12-02): the line keeps the contest, year and team count.
RENDERED_FROM_RE = re.compile(rb" \xe2\x80\x94 rendered \d{4}-\d{2}-\d{2} from the icpc\.global public API archive "
                              rb"\(contest id \d+, DB fetch [0-9-]+\)\.")


def strip_rendered_from(raw: bytes) -> bytes:
    return RENDERED_FROM_RE.sub(b"", raw, count=1)


def shard_root(repo: str) -> Path:
    return ROOT.parent / repo

BANNER = """<!-- baked by icpc-contest-archive/replay -->
{charset}<meta name="robots" content="noindex">
{canonical}
<style>#icpc-archive-banner{{position:sticky;top:0;z-index:99999;background:#1a2634;
color:#dfe7ee;font:13px/1.4 system-ui,sans-serif;padding:6px 12px;border-bottom:2px solid #4a90d9}}
#icpc-archive-banner a{{color:#8fc1f0}}</style>
"""

# Same shape as the local server's banner (contests/tools/serve.py):
#   ICPC contest archive — archived copy of <url (time)> (<provenance>) · catalogue: <contest> · wayback · live
BANNER_BODY = """<div id="icpc-archive-banner"><b><a href="https://icpc-contest-archive.github.io/contests/">ICPC contest archive</a></b>
— archived copy of {url_link}{fetched} · catalogue: {contest_link}{wayback}{live}</div>
"""


META_CS_RE = re.compile(rb"charset\s*=\s*[\"']?\s*([A-Za-z0-9_.:-]+)", re.I)
META_CS_SUB = re.compile(rb"(charset\s*=\s*)([\"']?)\s*[A-Za-z0-9_.:-]+", re.I)
TLD_HINTS = {  # preferred legacy encodings when nothing decodes as declared/utf-8
    "pl": "windows-1250", "hr": "windows-1250", "cz": "windows-1250", "sk": "windows-1250",
    "si": "windows-1250", "hu": "windows-1250", "ro": "windows-1250",
    "ru": "windows-1251", "ua": "windows-1251", "by": "windows-1251", "bg": "windows-1251",
    "kz": "windows-1251", "eg": "windows-1256", "sa": "windows-1256", "jo": "windows-1256",
    "sy": "windows-1256", "lb": "windows-1256", "ma": "windows-1256", "tn": "windows-1256",
    "gr": "windows-1253", "tr": "windows-1254", "jp": "shift_jis", "kr": "euc-kr",
    "tw": "big5", "cn": "gb18030", "hk": "big5",
}


def to_utf8(raw: bytes, content_type: str, url: str):
    """Best-effort transcode to UTF-8 (GitHub Pages force-serves charset=utf-8, so
    anything else garbles no matter what the page declares). Returns (bytes, encoding)
    — encoding None when undecodable (bytes returned untouched)."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw, None  # UTF-16 with BOM: browsers handle via BOM
    cands = []
    m = re.search(r"charset=([A-Za-z0-9_.:-]+)", content_type or "", re.I)
    if m:
        cands.append(m.group(1))
    m = META_CS_RE.search(raw[:4096])
    if m:
        cands.append(m.group(1).decode("ascii", "ignore"))
    cands.append("utf-8")
    host = re.sub(r"^https?://(web\.archive\.org/web/[^/]+/https?://)?", "", url or "")
    tld = host.split("/")[0].rsplit(".", 1)[-1].lower() if host else ""
    cands.append(TLD_HINTS.get(tld, "windows-1252"))
    cands.append("windows-1252")
    for enc in cands:
        try:
            text = raw.decode(enc)
        except Exception:
            continue
        if enc.lower().replace("-", "").replace("_", "") in ("utf8", "usascii", "ascii"):
            return raw, "utf-8"
        out = text.encode("utf-8")
        head = META_CS_SUB.sub(rb"\g<1>\g<2>utf-8", out[:4096])
        return head + out[4096:], enc
    return raw, None


def apply_assets(raw: bytes, manifest: dict, src_dir, dest_dir, root=None) -> bytes:
    """Point the page's refs at its backfilled assets. An asset is stored once for the whole
    tree, under a/_assets/<xx>/<sha1><ext>, however many pages use it (2026-11-17: the same
    stylesheet, font file and logo came with every page of a site; one copy per page made the
    tree 2.5 GB of assets, 0.7 GB of them distinct). Scripts are not published: a baked page is
    a document, and nothing in it needs to run."""
    import hashlib
    root = root or ROOT
    pool = root / "a" / "_assets"
    up = "../" * len(dest_dir.relative_to(root / "a").parts)
    for a in manifest.get("assets") or []:
        f = src_dir / a["file"]
        ext = f.suffix.lower()
        if ext == ".js" or not f.exists():
            continue
        body = f.read_bytes()
        h = hashlib.sha1(body).hexdigest()
        d = pool / h[:2] / (h + ext)
        if not d.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            d.write_bytes(body)
        ref, rel = a["ref"].encode(), f"{up}_assets/{h[:2]}/{h}{ext}".encode()
        for q in (b'"%s"', b"'%s'"):
            raw = raw.replace(q % ref, q % rel)
    return raw


# Wayback's own additions to a page fetched through its wrapper rather than id_
# (the sheet-era 2026-04 captures and a few wrapper-URL live fetches): toolbar block,
# scripts/stylesheets, wombat init, playback/archived-on comments. Stripped at bake so
# the replay page is the resource, not Wayback's chrome around it; root-relative
# /web/<ts>/ links are made absolute so they keep working off web.archive.org.
_WB_JUNK = [
    re.compile(rb"(?is)<!--\s*BEGIN WAYBACK TOOLBAR INSERT\s*-->.*?<!--\s*END WAYBACK TOOLBAR INSERT\s*-->"),
    re.compile(rb"(?is)<script[^>]*(?:web-static\.archive\.org|archive\.org/_static/|/_static/js/)[^>]*>\s*</script>"),
    re.compile(rb"(?is)<link[^>]*(?:web-static\.archive\.org|archive\.org/_static/|/_static/css/)[^>]*>"),
    re.compile(rb"(?is)<script[^>]*>(?:(?!</script>).)*?(?:__wm\.(?:init|wombat|bt|rw)|wombat\.js|wbinfo\s*=)(?:(?!</script>).)*?</script>"),
    re.compile(rb"(?is)<!--\s*playback timings.*?-->"),
    re.compile(rb"(?is)<!--\s*FILE ARCHIVED ON .*?-->"),
    re.compile(rb"(?is)<!--\s*(?:End )?Wayback Rewrite JS Include\s*-->"),
]
_WB_RELLINK = re.compile(rb"""(?i)((?:href|src|action)\s*=\s*["']?)(/web/\d{4,14}[a-z_]*/)""")
_WRAP = re.compile(r"^https?://web\.archive\.org/web/(\d{4,14})(?:[a-z]{1,2}_?)?/+(.+)$", re.I)


def strip_wayback(raw: bytes):
    """-> (raw, stripped?)"""
    before = raw
    for rx in _WB_JUNK:
        raw = rx.sub(b"", raw)
    raw = _WB_RELLINK.sub(rb"\1https://web.archive.org\2", raw)
    return raw, raw != before


def unwrap(url: str):
    m = _WRAP.match(url or "")
    return (m.group(2) if m.group(2).startswith(("http://", "https://")) else "http://" + m.group(2),
            m.group(1)) if m else (url, None)


def inject(raw: bytes, head_extra: str, body_extra: str) -> bytes:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):  # UTF-16: skip injection
        return raw
    he, be = head_extra.encode("ascii", "ignore"), body_extra.encode("ascii", "ignore")
    m = re.search(rb"<head[^>]*>", raw, re.I)
    if m:
        raw = raw[: m.end()] + b"\n" + he + raw[m.end():]
    else:
        raw = he + raw
    m = re.search(rb"<body[^>]*>", raw, re.I)
    if m:
        return raw[: m.end()] + b"\n" + be + raw[m.end():]
    return raw + be


# Hosts where pages fetched from a person's own browser (capture_urls_bundle.py, tool "...+browser-bundle"
# without "+rendered") were fetched signed in: the page shows that account, so it is not published.
SIGNED_IN_HOSTS = {"codeforces.com", "qoj.ac", "spoj.com", "www.spoj.com", "br.spoj.com", "dmoj.ca"}


MAIL_RE = re.compile(r"([A-Za-z0-9._%+-]{1,3})[A-Za-z0-9._%+-]*@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")


def usenet_page(raw: bytes, cap: dict, manifest: dict) -> bytes:
    """A Usenet message (archive/tools/usenet_from_mbox.py: headers and body as posted) as a page: the
    headers a reader needs, the body as it was typed, the banner and noindex every baked page carries.
    A bare .txt could carry neither. Mail addresses are shortened the way Google Groups shows them
    (abc...@host): the archive keeps the message whole, the public copy need not hand out addresses."""
    m = re.search(r"charset=([A-Za-z0-9_.:-]+)", cap.get("content_type") or "", re.I)
    try:
        text = raw.decode(m.group(1) if m else "ascii")
    except (UnicodeDecodeError, LookupError):
        text = raw.decode("latin-1")
    head, _, body = text.partition("\n\n")
    head = re.sub(r"\n[ \t]+", " ", head)       # unfold continued header lines
    hdr = {}
    for line in head.split("\n"):
        k, sep, v = line.partition(":")
        if sep and k.lower() not in hdr:
            hdr[k.lower()] = v.strip()
    mask = lambda s: MAIL_RE.sub(r"\1...@\2", s)
    rows = "".join(f"<tr><th>{html.escape(label)}</th><td>{html.escape(v)}</td></tr>\n"
                   for label, v in (("From", mask(hdr.get("from", ""))), ("Newsgroups", hdr.get("newsgroups", "")),
                                    ("Subject", hdr.get("subject", "")), ("Date", hdr.get("date", "")),
                                    ("Message-ID", hdr.get("message-id", ""))) if v)
    url = cap.get("url") or ""
    title = html.escape(hdr.get("subject") or "Usenet message")
    page = (f"<!doctype html>\n<html><head>\n<title>{title}</title>\n"
            "<style>body{font:15px/1.45 system-ui,sans-serif;margin:0}main{padding:12px 16px}"
            "table{border-collapse:collapse;margin:0 0 14px}th{text-align:left;padding:1px 12px 1px 0;color:#555;font-weight:600}"
            "pre{font:13px/1.4 ui-monospace,Menlo,Consolas,monospace;white-space:pre-wrap}</style>\n"
            f"</head><body>\n<main>\n<table>\n{rows}</table>\n<pre>{html.escape(mask(body))}</pre>\n</main>\n</body></html>\n")
    url_link = f'<a href="{html.escape(url, True)}">{html.escape(url[:80])}</a>' if url else "a Usenet message"
    contest_link = (f'<a href="https://icpc-contest-archive.github.io/contests/contest/'
                    f'{cap["contest"]}.html">{cap["contest"]}</a>')
    return inject(page.encode("utf-8"),
                  BANNER.format(charset='<meta charset="utf-8">\n',
                                canonical=f'<link rel="canonical" href="{html.escape(url, True)}">' if url else ""),
                  BANNER_BODY.format(url_link=url_link, fetched=f" (the Usenet message; copy of {str(cap.get('fetched', ''))[:10]})",
                                     contest_link=contest_link, wayback="",
                                     live=f' · <a href="{html.escape(url, True)}">live</a>' if url else ""))


def signed_in(cap: dict, src: Path) -> bool:
    from urllib.parse import urlsplit
    if urlsplit(cap.get("url") or "").netloc.lower() not in SIGNED_IN_HOSTS or cap.get("source") == "wayback":
        return False
    try:
        tool = json.loads((src.parent / "manifest.json").read_text()).get("tool") or ""
    except (OSError, ValueError):
        return False
    return "browser-bundle" in tool and "rendered" not in tool and "signed-out" not in tool


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--archive", default=str(ROOT.parent / "archive"))
    ap.add_argument("--exclude-artifacts", default="problemset,problem,judge-*",
                    help="comma list of capture artifacts NOT published on this Pages shard; a trailing * matches a "
                         "prefix (2026-11-02 decision: problem-set captures stay private in the archive — "
                         "1.7 GB of PDFs do not fit a Pages repo; served locally via serve.py. Pages on an online "
                         "judge and single problems likewise, on every judge: the default names the "
                         "kinds, not four judges, so that a newly registered judge is not published by accident. "
                         "Team lists are public (ruling of 2026-11-16), and so are reports (ruling of 2026-12-02: every "
                         "one was fetched from a public address, none in a signed-in session) and editorials (ruling "
                         "of 2026-12-05, same test; they go to shard 4, replay-4).)")
    ap.add_argument("--only-shard", type=int, default=0,
                    help="bake the pages of one shard only (the others keep what they have; the index of every "
                         "shard, in shard 1, is brought up to date). For a machine where a whole bake takes too long.")
    args = ap.parse_args()
    import fnmatch
    patterns = [x.strip() for x in args.exclude_artifacts.split(",") if x.strip()]

    class _Excluded:
        def __contains__(self, artifact):
            return any(fnmatch.fnmatch(artifact or "", p) for p in patterns)
    excluded = _Excluded()
    arch = Path(args.archive)
    index = json.loads((arch / "index.json").read_text())
    # captures filed under a left-out artifact that a contest cites as a result, report or team list
    # (ruling of 2026-12-05; written by contests/tools/publish_by_role.py)
    pbr = ROOT.parent / "contests" / "data" / "publish-by-role.json"
    by_role = {x["path"] for x in json.loads(pbr.read_text())["captures"]} if pbr.exists() else set()

    pages, total = [], 0
    stats: dict = {}
    once: dict = {}   # (shard, sha256 of a file) -> the baked path that holds it
    for cap in index["captures"]:
        if cap.get("content_caveat"):
            continue  # junk-flagged captures stay in the archive but are not published
        if cap.get("artifact") in excluded and cap["path"] not in by_role:
            stats["excluded artifact: " + cap["artifact"]] = stats.get("excluded artifact: " + cap["artifact"], 0) + 1
            continue
        src = arch / cap["path"]
        if not src.exists():
            print(f"missing in archive: {cap['path']}", file=sys.stderr)
            continue
        if signed_in(cap, src):
            stats["not published: fetched in a signed-in session"] = stats.get("not published: fetched in a signed-in session", 0) + 1
            continue
        shard, repo = (EDITORIAL_SHARD if (cap.get("artifact") or "").startswith("judge-")
                       else shard_of(cap["contest"], cap.get("artifact")))   # judges' problem lists: shard 4 (2026-12-06)
        if args.only_shard and shard != args.only_shard:
            continue
        sroot = shard_root(repo)
        dest = sroot / "a" / cap["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = src.read_bytes()
        try:
            manifest = json.loads((src.parent / "manifest.json").read_text())
        except Exception:
            manifest = {}
        if cap.get("source") == "usenet-mbox":
            # published as a page beside the path of the message; `at` tells the catalogue where it is
            page = usenet_page(raw, cap, manifest)
            hdest = dest.with_suffix(".html")
            hdest.write_bytes(page)
            if dest.exists():
                dest.unlink()
            total += len(page)
            stats["Usenet messages as pages"] = stats.get("Usenet messages as pages", 0) + 1
            pages.append({"contest": cap["contest"], "artifact": cap["artifact"], "shard": shard, "repo": repo,
                          "path": "a/" + cap["path"], "url": cap.get("url"), "fetched": cap.get("fetched"),
                          "sha256_source": cap["sha256"], "_size": len(page),
                          "at": "a/" + str(Path(cap["path"]).with_suffix(".html"))})
            continue
        is_html = (cap.get("content_type") or "").startswith("text/html") or \
            src.suffix.lower() in (".html", ".htm")
        if is_html:
            url = cap.get("url") or ""
            raw, _enc = to_utf8(raw, cap.get("content_type") or "", url)
            raw = apply_assets(raw, manifest, src.parent, dest.parent, sroot)
            raw = redact_tokens(raw)
            raw, stripped = strip_wayback(raw)
            # resource model: a wrapper URL is (url, time), never the address shown
            raw_url, inner_ts = unwrap(url)
            if inner_ts and not cap.get("wayback_timestamp"):
                cap = {**cap, "wayback_timestamp": inner_ts,
                       "wayback_url": f"https://web.archive.org/web/{inner_ts}/{raw_url}"}
            url = raw_url
            if stripped:
                stats["wayback chrome stripped"] = stats.get("wayback chrome stripped", 0) + 1
            canonical = f'<link rel="canonical" href="{html.escape(url, True)}">' if url else ""
            url_link = f'<a href="{html.escape(url, True)}">{html.escape(url[:80])}</a>' if url \
                else "an ICPC result page"
            ts = cap.get("wayback_timestamp")
            if ts:
                hm = f" {ts[8:10]}:{ts[10:12]}" if len(ts) >= 12 else ""
                when = f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}{hm}"
                url_link = (f'<a href="{html.escape(url, True)}">{html.escape(url[:80])} ({when})</a>' if url
                            else "an ICPC result page")
                fetched = f" (Wayback snapshot {when}; fetched {str(cap.get('fetched', ''))[:10]})"
            elif cap.get("source") == "icpc-api-archive":
                fetched = f" (copy of {str(cap.get('fetched', ''))[:10]})"
            else:
                fetched = f" (live fetch {cap['fetched'][:10]})" if cap.get("fetched") else ""
            wayback = ""
            wb = cap.get("wayback_url") or (f"https://web.archive.org/web/*/{url}" if url else "")
            if wb:
                wayback = f' · <a href="{html.escape(wb, True)}">wayback</a>'
            contest_link = (f'<a href="https://icpc-contest-archive.github.io/contests/contest/'
                            f'{cap["contest"]}.html">{cap["contest"]}</a>')
            live = f' · <a href="{html.escape(url, True)}">live</a>' if url else ""
            shot = manifest.get("screenshot") or {}
            if shot.get("file") and (src.parent / shot["file"]).exists():
                # a page saved by a browser with a picture of it (capture_browser.py --screenshot, 2026-12-05)
                (dest.parent / "screenshot.png").write_bytes((src.parent / shot["file"]).read_bytes())
                live += ' · <a href="screenshot.png">screenshot</a>'
                stats["with a screenshot"] = stats.get("with a screenshot", 0) + 1
            if cap.get("source") == "icpc-api-archive":
                raw = strip_rendered_from(raw)
            raw = inject(raw, BANNER.format(
                charset='<meta charset="utf-8">\n' if _enc else "", canonical=canonical),
                         BANNER_BODY.format(url_link=url_link, fetched=fetched,
                                            contest_link=contest_link, wayback=wayback, live=live))
        # A file (a PDF, a zip: not a page, which carries its own banner) is published once per shard,
        # however many captures hold the same bytes: the live and the Wayback copy of one address
        # are often the same file (2026-11-24: 108 MB of the first shard were such second copies).
        # The index still lists every capture; `at` names the path where its file is.
        at = None
        if not is_html:
            first = once.setdefault((shard, cap["sha256"]), "a/" + cap["path"])
            if first != "a/" + cap["path"]:
                at = first
        if at:
            stats["published once: the same file as another copy"] = stats.get("published once: the same file as another copy", 0) + 1
            if dest.exists():
                dest.unlink()
                try:
                    dest.parent.rmdir()
                except OSError:
                    pass
        else:
            dest.write_bytes(raw)
            total += len(raw)
        pages.append({"contest": cap["contest"], "artifact": cap["artifact"], "shard": shard, "repo": repo,
                      "path": "a/" + cap["path"], "url": cap.get("url"),
                      "fetched": cap.get("fetched"), "sha256_source": cap["sha256"], "_size": 0 if at else len(raw),
                      **({"at": at} if at else {})})

    if stats:
        print(stats)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    if args.only_shard:   # the other shards' pages stay as the index has them
        kept = [dict(p, _size=0) for p in json.loads((ROOT / "replay-index.json").read_text())["pages"] if p.get("shard", 1) != args.only_shard]
        pages = kept + pages
    for shard, repo, last in SHARDS:
        if args.only_shard and shard not in (1, args.only_shard):
            continue
        sroot = shard_root(repo)
        mine = [p for p in pages if p["shard"] == shard]
        if not mine and not sroot.exists():
            continue
        sroot.mkdir(exist_ok=True)
        # shard 1 carries the index of every shard (the catalogue reads that one file); the others list their own pages
        out = {"generated": now, "shard": shard, "shards": {str(n): r for n, r, _l in SHARDS}, "pages": [{k: v for k, v in p.items() if k != "_size"} for p in (pages if shard == 1 else mine)]}
        (sroot / "replay-index.json").write_text(json.dumps(out, indent=1, ensure_ascii=False))
        (sroot / ".nojekyll").write_text("")
        (sroot / "404.html").write_text("""<!doctype html><html><head><meta charset="utf-8">
<meta name="robots" content="noindex"><title>Not in this archive</title>
<style>body{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:15vh auto;padding:0 1rem}</style>
</head><body><h1>Not in this archive shard</h1>
<p>The page you followed a link to isn't part of this baked replay — typically an internal
link on an archived page pointing at a resource that was never captured.</p>
<p>Try the <a id="wb" href="https://web.archive.org/">Wayback Machine</a>, or start from the
<a href="https://icpc-contest-archive.github.io/contests/">ICPC contest catalogue</a>.</p>
<script>
if (document.referrer) { document.getElementById('wb').href =
  'https://web.archive.org/web/*/' + document.referrer; }
</script></body></html>""")
        (sroot / "index.html").write_text(f"""<!doctype html><html><head><meta charset="utf-8">
<title>ICPC contest archive — replay</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;max-width:38rem;margin:15vh auto;padding:0 1rem}}</style>
</head><body><h1>ICPC contest archive — replay shard {shard}</h1>
<p>Baked copies of archived ICPC result pages. There is no index here by design — browse
via the <a href="https://icpc-contest-archive.github.io/contests/">contest catalogue</a>,
where every archived page is linked from its contest.</p></body></html>""")
        if shard != 1 and not (sroot / "README.md").exists():
            years = ("editorials and online judges' problem lists of every year" if last is None else
                     f"contests of {SHARDS[shard - 2][2] + 1} to {last}" if last < 9999 else f"contests from {SHARDS[shard - 2][2] + 1} on")
            (sroot / "README.md").write_text(f"""# ICPC contest archive — replay (shard {shard})

**This repo is a build output.** Do not edit by hand: everything in it is generated by
`tools/bake.py` of the [replay](https://github.com/icpc-contest-archive/replay) repository
(shard 1) from the private `archive` repo. This shard holds the {years}.

Baked copies of archived ICPC result pages, served via GitHub Pages (from branch, root).
Browse via the [contest catalogue](https://icpc-contest-archive.github.io/contests/).
""")
        print(f"shard {shard} ({repo}): {len(mine)} pages, {sum(p['_size'] for p in mine) / 1e6:.0f} MB of pages")
    for p in pages:
        p.pop("_size", None)
    (ROOT / "replay-index.json").write_text(json.dumps(
        {"generated": now, "shard": 1, "shards": {str(n): r for n, r, _l in SHARDS}, "pages": pages}, indent=1, ensure_ascii=False))

    print(f"baked {len(pages)} pages, {total / 1e6:.0f} MB payload")
    return 0


if __name__ == "__main__":
    sys.exit(main())
