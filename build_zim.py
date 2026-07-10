#!/usr/bin/env python3
"""Package the bg3.wiki offline mirror into a ZIM archive.

Layout inside the ZIM matches the on-disk mirror exactly:
  index.html                      (main entry redirect page)
  wiki/<Title>.html               (articles, FRONT_ARTICLE + fulltext indexed)
  _assets/...                     (images, css, icons)
Wiki redirects become native ZIM redirection entries instead of the
meta-refresh stub files used by the filesystem mirror.
"""
import io
import json
import mimetypes
import os
import sys
import time

from libzim.writer import Creator, Item, FileProvider, StringProvider, Hint

ROOT = os.path.dirname(os.path.abspath(__file__))
MIRROR = os.path.join(ROOT, "mirror")
WORK = os.path.join(ROOT, "work")
OUT = os.path.join(ROOT, sys.argv[1] if len(sys.argv) > 1 else "bg3wiki_%s.zim"
                   % time.strftime("%Y-%m"))

MIME_OVERRIDES = {
    ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon",
    ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf",
    ".css": "text/css", ".html": "text/html",
}


def mime_for(path):
    ext = os.path.splitext(path)[1].lower()
    if ext in MIME_OVERRIDES:
        return MIME_OVERRIDES[ext]
    guess = mimetypes.guess_type(path)[0]
    return guess or "application/octet-stream"


class FileItem(Item):
    def __init__(self, zim_path, fs_path, title=None, front=False, index=False):
        super().__init__()
        self._path = zim_path
        self._fs = fs_path
        self._title = title or ""
        self._front = front
        self._index = index

    def get_path(self):
        return self._path

    def get_title(self):
        return self._title

    def get_mimetype(self):
        return mime_for(self._fs)

    def get_contentprovider(self):
        return FileProvider(self._fs)

    def get_hints(self):
        return {Hint.FRONT_ARTICLE: self._front, Hint.COMPRESS: True}


def title_from_filename(fname):
    return fname[:-len(".html")].replace("_", " ")


def make_illustration():
    """48x48 PNG from the downloaded wiki logo."""
    from PIL import Image
    logo = None
    for cand in ("static/logo-192px.webp", "favicon.ico"):
        p = os.path.join(MIRROR, "_assets", cand)
        if os.path.exists(p):
            logo = p
            break
    if not logo:
        return None
    img = Image.open(logo).convert("RGBA").resize((48, 48), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def main():
    pages_dir = os.path.join(MIRROR, "wiki")
    assets_dir = os.path.join(MIRROR, "_assets")

    # articles vs redirect stubs; resolve targets through the same
    # filename map the scraper used (handles case-collision suffixes)
    from scrape_bg3wiki import load_titles, build_filename_map
    fmap = build_filename_map(load_titles())
    redirects = {}
    probe_path = os.path.join(WORK, "probe_cache.json")
    if os.path.exists(probe_path):
        with open(probe_path) as f:
            for t, r in json.load(f).items():
                if r.get("status") == "redirect" and r["target"] in fmap:
                    redirects[t.replace("/", "⁄") + ".html"] = \
                        fmap[r["target"]]

    page_files = sorted(f for f in os.listdir(pages_dir) if f.endswith(".html"))
    articles = [f for f in page_files if f not in redirects]

    creator = Creator(OUT).config_indexing(True, "eng").config_nbworkers(4)
    with creator as c:
        c.set_mainpath("index.html")

        c.add_item(FileItem("index.html", os.path.join(MIRROR, "index.html"),
                            title="bg3.wiki offline"))

        n = 0
        for fname in articles:
            c.add_item(FileItem(
                "wiki/" + fname,
                os.path.join(pages_dir, fname),
                title=title_from_filename(fname),
                front=True))
            n += 1
            if n % 1000 == 0:
                print("articles: %d/%d" % (n, len(articles)), flush=True)

        article_set = set(articles)
        for stub, target in sorted(redirects.items()):
            if stub in article_set:
                continue
            if not os.path.exists(os.path.join(pages_dir, target)):
                continue
            c.add_redirection("wiki/" + stub, title_from_filename(stub),
                              "wiki/" + target, {Hint.FRONT_ARTICLE: False})

        n = 0
        total_assets = sum(len(fs) for _, _, fs in os.walk(assets_dir))
        for dirpath, _, filenames in os.walk(assets_dir):
            for fname in filenames:
                fs_path = os.path.join(dirpath, fname)
                zim_path = os.path.relpath(fs_path, MIRROR)
                c.add_item(FileItem(zim_path, fs_path))
                n += 1
                if n % 5000 == 0:
                    print("assets: %d/%d" % (n, total_assets), flush=True)

        c.add_metadata("Name", "bg3wiki_en_all")
        c.add_metadata("Title", "Baldur's Gate 3 Wiki")
        c.add_metadata("Description",
                       "Offline copy of bg3.wiki, the community wiki for "
                       "Baldur's Gate 3")
        c.add_metadata("Language", "eng")
        c.add_metadata("Creator", "bg3.wiki contributors")
        c.add_metadata("Publisher", "bg3wiki-offline-mirror")
        c.add_metadata("Date", time.strftime("%Y-%m-%d"))
        c.add_metadata("Source", "https://bg3.wiki/")
        c.add_metadata("License", "CC BY-NC-SA 4.0")
        c.add_metadata("Tags", "baldurs-gate;wiki;games")
        c.add_metadata("Scraper", "scrape_bg3wiki.py + build_zim.py")

        illus = make_illustration()
        if illus:
            c.add_illustration(48, illus)

    print("done: %s (%.1f MB)" % (OUT, os.path.getsize(OUT) / 1e6))


if __name__ == "__main__":
    main()
