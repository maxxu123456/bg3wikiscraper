#!/usr/bin/env python3
"""
Polite offline mirror of bg3.wiki content pages.

Phases (resumable, run via --phase):
  fetch     download raw HTML for every content page listed in the sitemaps
  probe     resolve internal links to unknown titles (wiki redirects)
  rewrite   produce offline HTML: local links, local assets, no scripts
  assets    download every referenced image/CSS asset
  all       run everything in order

Only uses /wiki/ page URLs and sitemap/static asset paths (no api.php,
no Special: pages), matching the site's robots.txt.
"""
import argparse
import hashlib
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, unquote, urljoin, urlsplit

import requests
from bs4 import BeautifulSoup

BASE = "https://bg3.wiki"
ROOT = os.path.dirname(os.path.abspath(__file__))
WORK = os.path.join(ROOT, "work")
RAW = os.path.join(WORK, "raw")
MIRROR = os.path.join(ROOT, "mirror")
PAGES_DIR = os.path.join(MIRROR, "wiki")
ASSETS_DIR = os.path.join(MIRROR, "_assets")

USER_AGENT = (
    "bg3wiki-offline-mirror/1.0 (personal offline archival copy; "
    "contact: maxxu123456@gmail.com; python-requests)"
)

SITEMAPS = [
    "/sitemap/sitemap-bg3wiki-NS_0-0.xml",
    "/sitemap/sitemap-bg3wiki-NS_3000-0.xml",
    "/sitemap/sitemap-bg3wiki-NS_3002-0.xml",
    "/sitemap/sitemap-bg3wiki-NS_3004-0.xml",
]

# Namespace prefixes that are never mirrored; links to them stay external.
EXTERNAL_NS = (
    "Special:", "Talk:", "User:", "User_talk:", "File:", "File_talk:",
    "Category:", "Category_talk:", "Template:", "Template_talk:",
    "Help:", "Help_talk:", "MediaWiki:", "MediaWiki_talk:",
    "bg3wiki:", "Bg3wiki:", "bg3wiki_talk:", "Bg3wiki_talk:",
    "Guide_talk:", "Modding_talk:", "Mods_talk:",
)

MAX_ASSET_BYTES = 30 * 1024 * 1024

_thread_local = threading.local()
_rate_lock = threading.Lock()
_next_slot = [0.0]


def log(msg):
    print("[%s] %s" % (time.strftime("%H:%M:%S"), msg), flush=True)


def session():
    s = getattr(_thread_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers["User-Agent"] = USER_AGENT
        _thread_local.s = s
    return s


def rate_wait(min_interval):
    """Global token spacing: at most one request start per min_interval."""
    with _rate_lock:
        now = time.time()
        slot = max(_next_slot[0], now)
        _next_slot[0] = slot + min_interval
    delay = slot - now
    if delay > 0:
        time.sleep(delay)


def get(url, min_interval, stream=False):
    last_exc = None
    for attempt in range(5):
        rate_wait(min_interval)
        try:
            r = session().get(url, timeout=60, stream=stream)
        except requests.RequestException as e:
            last_exc = e
            time.sleep(2 * (attempt + 1))
            continue
        if r.status_code in (429, 502, 503, 504):
            retry_after = r.headers.get("Retry-After")
            try:
                pause = float(retry_after) if retry_after else 5.0 * (attempt + 1)
            except ValueError:
                pause = 5.0 * (attempt + 1)
            log("HTTP %d on %s - backing off %.0fs" % (r.status_code, url, pause))
            r.close()
            time.sleep(pause)
            continue
        return r
    if last_exc:
        raise last_exc
    raise RuntimeError("retries exhausted for %s" % url)


# ---------------------------------------------------------------- titles ---

def load_titles():
    """Title list from local sitemap copies (title = path after /wiki/,
    percent-decoded, underscores kept)."""
    titles = []
    seen = set()
    for sm in SITEMAPS:
        path = os.path.join(WORK, os.path.basename(sm))
        if not os.path.exists(path):
            r = get(BASE + sm, 0.1)
            r.raise_for_status()
            with open(path, "wb") as f:
                f.write(r.content)
        with open(path, "r", encoding="utf-8") as f:
            for loc in re.findall(r"<loc>([^<]+)</loc>", f.read()):
                if loc.rstrip("/") == BASE:
                    t = "Main_Page"
                elif "/wiki/" in loc:
                    t = unquote(loc.split("/wiki/", 1)[1])
                else:
                    continue
                if t not in seen:
                    seen.add(t)
                    titles.append(t)
    if "Main_Page" not in seen:
        titles.append("Main_Page")
    return titles


def build_filename_map(titles):
    """title -> local html filename. Handles '/' in titles and
    case-insensitive filesystem collisions deterministically."""
    fmap = {}
    used_lower = {}
    for t in sorted(titles):
        base_name = t.replace("/", "⁄")  # U+2044 FRACTION SLASH
        name = base_name
        n = 1
        while name.lower() in used_lower:
            n += 1
            name = "%s~%d" % (base_name, n)
        used_lower[name.lower()] = t
        fmap[t] = name + ".html"
    return fmap


def norm_title(t):
    """Normalize a /wiki/ link target the way MediaWiki does (spaces ->
    underscores, first letter uppercase, strip fragment handled by caller)."""
    t = unquote(t).replace(" ", "_")
    t = re.sub(r"_+", "_", t).strip("_")
    if not t:
        return t
    return t[0].upper() + t[1:]


# ----------------------------------------------------------------- fetch ---

def phase_fetch(titles, fmap, workers, min_interval, limit=None):
    os.makedirs(RAW, exist_ok=True)
    todo = []
    for t in titles:
        raw_path = os.path.join(RAW, fmap[t])
        if not os.path.exists(raw_path):
            todo.append((t, raw_path))
    if limit:
        todo = todo[:limit]
    log("fetch: %d pages to download (%d already done)" %
        (len(todo), len(titles) - len(todo)))
    failures = []
    done = 0

    def fetch_one(t, raw_path):
        url = BASE + "/wiki/" + quote(t, safe=":()!,'&")
        r = get(url, min_interval)
        if r.status_code != 200:
            return (t, "HTTP %d" % r.status_code)
        tmp = raw_path + ".tmp"
        with open(tmp, "wb") as f:
            f.write(r.content)
        os.replace(tmp, raw_path)
        return (t, None)

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(fetch_one, t, p) for t, p in todo]
        for fut in as_completed(futs):
            t, err = fut.result()
            done += 1
            if err:
                failures.append((t, err))
                log("FAIL %s: %s" % (t, err))
            if done % 200 == 0:
                log("fetch: %d/%d" % (done, len(todo)))
    with open(os.path.join(WORK, "fetch_failures.json"), "w") as f:
        json.dump(failures, f, indent=1)
    log("fetch done: %d ok, %d failed" % (done - len(failures), len(failures)))


# ----------------------------------------------------------------- probe ---

def collect_internal_links(fmap):
    """Scan raw pages for /wiki/ link targets not in the title map."""
    unknown = set()
    href_re = re.compile(r'href="/wiki/([^"#?]+)')
    for fname in os.listdir(RAW):
        if not fname.endswith(".html"):
            continue
        with open(os.path.join(RAW, fname), "r", encoding="utf-8",
                  errors="replace") as f:
            html = f.read()
        for m in href_re.finditer(html):
            t = norm_title(m.group(1))
            if not t or t in fmap:
                continue
            if t.startswith(EXTERNAL_NS):
                continue
            unknown.add(t)
    return unknown


def phase_probe(fmap, workers, min_interval):
    cache_path = os.path.join(WORK, "probe_cache.json")
    cache = {}
    if os.path.exists(cache_path):
        with open(cache_path) as f:
            cache = json.load(f)
    unknown = sorted(t for t in collect_internal_links(fmap) if t not in cache)
    log("probe: %d unknown link targets to check (%d cached)" %
        (len(unknown), len(cache)))
    canon_re = re.compile(r'rel="canonical" href="%s/wiki/([^"]+)"' % BASE)
    lock = threading.Lock()
    counter = [0]

    def probe_one(t):
        url = BASE + "/wiki/" + quote(t, safe=":()!,'&")
        try:
            r = get(url, min_interval)
        except Exception as e:
            return t, {"status": "error", "err": str(e)}
        if r.status_code != 200:
            return t, {"status": "missing"}
        m = canon_re.search(r.text)
        target = norm_title(m.group(1)) if m else None
        if target and target in fmap and target != t:
            return t, {"status": "redirect", "target": target}
        return t, {"status": "external"}

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(probe_one, t) for t in unknown]
        for fut in as_completed(futs):
            t, res = fut.result()
            with lock:
                cache[t] = res
                counter[0] += 1
                if counter[0] % 200 == 0:
                    log("probe: %d/%d" % (counter[0], len(unknown)))
                    with open(cache_path, "w") as f:
                        json.dump(cache, f)
    with open(cache_path, "w") as f:
        json.dump(cache, f, indent=0)
    n_redir = sum(1 for v in cache.values() if v["status"] == "redirect")
    log("probe done: %d redirects, %d external/missing" %
        (n_redir, len(cache) - n_redir))


# --------------------------------------------------------------- rewrite ---

def asset_local_path(url_path):
    """'/w/images/thumb/a/b.png/25px-b.png' -> ('_assets/w/images/...',
    decoded segments)."""
    segs = [unquote(s) for s in url_path.lstrip("/").split("/") if s]
    return segs


def asset_href_from_page(segs):
    return "../_assets/" + "/".join(quote(s) for s in segs)


def css_local_name(url):
    return "css/%s.css" % hashlib.md5(url.encode()).hexdigest()[:12]


def is_site_asset(path):
    return path.startswith(("/w/images/", "/w/resources/", "/w/skins/",
                            "/w/extensions/", "/static/", "/favicon"))


class Rewriter(object):
    def __init__(self, fmap, redirects):
        self.fmap = fmap
        self.redirects = redirects
        self.assets = set()      # url paths (relative to BASE, encoded)
        self.css_urls = set()    # full load.php style URLs

    def local_page_href(self, title, frag):
        fname = self.fmap.get(title)
        if fname is None:
            r = self.redirects.get(title)
            if r and r.get("status") == "redirect":
                fname = self.fmap.get(r["target"])
        if fname is None:
            return None
        return quote(fname) + (("#" + frag) if frag else "")

    def reg_asset(self, path):
        # strip fragments and cache-buster queries: same file either way
        path = path.split("#")[0].split("?")[0]
        self.assets.add(path)
        return asset_href_from_page(asset_local_path(path))

    def rewrite_url(self, val):
        """Rewrite a single href/src URL. Returns new value."""
        if not val or val.startswith(("data:", "mailto:", "#", "javascript:")):
            return val
        if val.startswith("//"):
            return "https:" + val
        parts = urlsplit(val)
        if parts.scheme in ("http", "https") and parts.netloc not in (
                "bg3.wiki", "www.bg3.wiki"):
            return val
        path = parts.path
        if path.startswith("/wiki/") and not parts.query:
            title = norm_title(path[len("/wiki/"):])
            if title and not title.startswith(EXTERNAL_NS):
                local = self.local_page_href(title, parts.fragment)
                if local:
                    return local
            return BASE + path + (("#" + parts.fragment) if parts.fragment else "")
        if is_site_asset(path):
            return self.reg_asset(path)
        # anything else (index.php actions, rest.php, api) -> live site
        return urljoin(BASE, val)

    def rewrite_srcset(self, val):
        out = []
        for cand in val.split(","):
            cand = cand.strip()
            if not cand:
                continue
            bits = cand.split(None, 1)
            url = self.rewrite_url(bits[0])
            out.append(url + ((" " + bits[1]) if len(bits) > 1 else ""))
        return ", ".join(out)

    def process(self, html_bytes, page_title):
        soup = BeautifulSoup(html_bytes, "lxml")

        for tag in soup.find_all("script"):
            tag.decompose()
        for tag in soup.find_all("span", class_="mw-editsection"):
            tag.decompose()
        for tag in soup.find_all("link"):
            rel = " ".join(tag.get("rel") or []).lower()
            href = tag.get("href", "")
            if rel == "stylesheet":
                if href.startswith("data:"):
                    continue
                full = urljoin(BASE, href)
                if "load.php" in href:
                    self.css_urls.add(full)
                    tag["href"] = "../_assets/" + css_local_name(full)
                else:
                    tag["href"] = self.rewrite_url(href)
            elif rel in ("icon", "shortcut icon", "apple-touch-icon"):
                tag["href"] = self.rewrite_url(href)
            elif rel in ("canonical", "license"):
                tag["href"] = urljoin(BASE, href)
            else:  # EditURI, search, alternate, preload...
                tag.decompose()

        for tag in soup.find_all(["a", "area"]):
            if tag.get("href"):
                tag["href"] = self.rewrite_url(tag["href"])

        for tag in soup.find_all(["img", "source", "video", "audio", "embed"]):
            if tag.get("src"):
                tag["src"] = self.rewrite_url(tag["src"])
            if tag.get("srcset"):
                tag["srcset"] = self.rewrite_srcset(tag["srcset"])
            if tag.get("poster"):
                tag["poster"] = self.rewrite_url(tag["poster"])

        # <a class="mw-file-description" href=external File: page> around a
        # local <img>: point the link at the local image instead.
        for a in soup.find_all("a", href=True):
            if a["href"].startswith(BASE + "/wiki/File:"):
                img = a.find("img")
                if img and img.get("src", "").startswith("../_assets/"):
                    a["href"] = img["src"]

        html = str(soup)
        stamp = ("<!-- offline copy of %s/wiki/%s (archived %s) -->\n"
                 % (BASE, quote(page_title, safe=":()!,'&"),
                    time.strftime("%Y-%m-%d")))
        return (stamp + html).encode("utf-8")


def phase_rewrite(titles, fmap, limit=None):
    redirects = {}
    cache_path = os.path.join(WORK, "probe_cache.json")
    if os.path.exists(cache_path):
        with open(cache_path) as f:
            redirects = json.load(f)
    os.makedirs(PAGES_DIR, exist_ok=True)
    rw = Rewriter(fmap, redirects)
    done = 0
    skipped = 0
    todo = titles[:limit] if limit else titles
    for t in todo:
        raw_path = os.path.join(RAW, fmap[t])
        if not os.path.exists(raw_path):
            skipped += 1
            continue
        with open(raw_path, "rb") as f:
            out = rw.process(f.read(), t)
        with open(os.path.join(PAGES_DIR, fmap[t]), "wb") as f:
            f.write(out)
        done += 1
        if done % 500 == 0:
            log("rewrite: %d/%d" % (done, len(todo)))

    # redirect stubs so old titles resolve locally
    n_stubs = 0
    real_lower = {v.lower() for v in rw.fmap.values()}
    for t, r in redirects.items():
        if r.get("status") != "redirect":
            continue
        target = rw.fmap.get(r["target"])
        if not target:
            continue
        stub_name = t.replace("/", "⁄") + ".html"
        stub_path = os.path.join(PAGES_DIR, stub_name)
        # never clobber a real page (incl. case-insensitive fs collisions)
        if stub_name.lower() in real_lower or os.path.exists(stub_path):
            continue
        with open(stub_path, "w", encoding="utf-8") as f:
            f.write('<!doctype html><meta charset="utf-8">'
                    '<meta http-equiv="refresh" content="0; url=%s">'
                    '<title>%s</title>' % (quote(target), t))
        n_stubs += 1

    # site entry point
    os.makedirs(MIRROR, exist_ok=True)
    with open(os.path.join(MIRROR, "index.html"), "w", encoding="utf-8") as f:
        f.write('<!doctype html><meta charset="utf-8">'
                '<meta http-equiv="refresh" content="0; url=wiki/%s">'
                '<title>bg3.wiki offline</title>' % quote(fmap["Main_Page"]))

    with open(os.path.join(WORK, "assets_wanted.json"), "w") as f:
        json.dump({"assets": sorted(rw.assets),
                   "css": sorted(rw.css_urls)}, f, indent=0)
    log("rewrite done: %d pages, %d redirect stubs, %d missing raw, "
        "%d assets, %d css" %
        (done, n_stubs, skipped, len(rw.assets), len(rw.css_urls)))


# ---------------------------------------------------------------- assets ---

CSS_URL_RE = re.compile(r"url\(\s*(['\"]?)([^)'\"]+)\1\s*\)")


def phase_assets(workers, min_interval):
    with open(os.path.join(WORK, "assets_wanted.json")) as f:
        wanted = json.load(f)
    os.makedirs(os.path.join(ASSETS_DIR, "css"), exist_ok=True)

    asset_paths = set(wanted["assets"])

    # CSS first: they can reference more assets
    for css_url in wanted["css"]:
        local = os.path.join(ASSETS_DIR, css_local_name(css_url))
        if not os.path.exists(local):
            r = get(css_url, min_interval)
            r.raise_for_status()
            css = r.text
            def sub(m):
                u = m.group(2).strip()
                if u.startswith(("data:", "#")) or "://" in u:
                    return m.group(0)
                u = u.split("#")[0].split("?")[0]
                path = u if u.startswith("/") else "/w/" + u
                if not is_site_asset(path):
                    return m.group(0)
                asset_paths.add(path)
                segs = asset_local_path(path)
                return "url(../%s)" % "/".join(quote(s) for s in segs)
            css = CSS_URL_RE.sub(sub, css)
            with open(local, "w", encoding="utf-8") as f:
                f.write(css)
            log("css saved: %s" % os.path.basename(local))

    todo = []
    for path in sorted(asset_paths):
        segs = asset_local_path(path)
        local = os.path.join(ASSETS_DIR, *segs)
        if not os.path.exists(local):
            todo.append((path, local))
    log("assets: %d to download (%d already present)" %
        (len(todo), len(asset_paths) - len(todo)))
    failures = []
    counter = [0]
    lock = threading.Lock()

    def dl(path, local):
        url = BASE + path
        try:
            r = get(url, min_interval, stream=True)
        except Exception as e:
            return path, "error: %s" % e
        if r.status_code != 200:
            r.close()
            return path, "HTTP %d" % r.status_code
        os.makedirs(os.path.dirname(local), exist_ok=True)
        tmp = local + ".tmp"
        size = 0
        try:
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    size += len(chunk)
                    if size > MAX_ASSET_BYTES:
                        f.close()
                        os.remove(tmp)
                        r.close()
                        return path, "too large (>%dMB)" % (MAX_ASSET_BYTES >> 20)
                    f.write(chunk)
        except (requests.RequestException, OSError) as e:
            if os.path.exists(tmp):
                os.remove(tmp)
            return path, "stream error: %s" % e
        os.replace(tmp, local)
        return path, None

    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = [ex.submit(dl, p, l) for p, l in todo]
        for fut in as_completed(futs):
            path, err = fut.result()
            with lock:
                counter[0] += 1
                if err:
                    failures.append((path, err))
                if counter[0] % 500 == 0:
                    log("assets: %d/%d (%d failed)" %
                        (counter[0], len(todo), len(failures)))
    with open(os.path.join(WORK, "asset_failures.json"), "w") as f:
        json.dump(failures, f, indent=1)
    log("assets done: %d ok, %d failed" %
        (len(todo) - len(failures), len(failures)))


# ------------------------------------------------------------------ main ---

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--phase", default="all",
                    choices=["fetch", "probe", "rewrite", "assets", "all"])
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--rate", type=float, default=10.0,
                    help="max requests per second (global)")
    ap.add_argument("--limit", type=int, default=None,
                    help="only handle first N pages (testing)")
    args = ap.parse_args()
    min_interval = 1.0 / args.rate

    os.makedirs(WORK, exist_ok=True)
    titles = load_titles()
    fmap = build_filename_map(titles)
    log("loaded %d titles" % len(titles))

    if args.phase in ("fetch", "all"):
        phase_fetch(titles, fmap, args.workers, min_interval, args.limit)
    if args.phase in ("probe", "all"):
        phase_probe(fmap, args.workers, min_interval)
    if args.phase in ("rewrite", "all"):
        phase_rewrite(titles, fmap, args.limit)
    if args.phase in ("assets", "all"):
        phase_assets(args.workers, min_interval)
    log("phase(s) complete")


if __name__ == "__main__":
    main()
