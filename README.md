# bg3wikiscraper

Builds a complete, self-contained offline copy of [bg3.wiki](https://bg3.wiki/) (the community Baldur's Gate 3 wiki) and packages it as a [Kiwix](https://kiwix.org) ZIM archive with full-text search.

## Prebuilt ZIM download

If you just want the offline wiki, grab the prebuilt archive (~12 GB, July 2026 snapshot) and open it in Kiwix (desktop/mobile) or serve it with `kiwix-serve`:

**[bg3wiki_2026-07.zim (Google Drive)](https://drive.google.com/file/d/1_TJ4fjk4YibCFGma4E0Bo_j2UVwsnPFk/view?usp=sharing)**

Contents: 13,176 content pages (all main articles plus the `Guide:`, `Modding:`, and `Mods:` namespaces), 88,650 images/assets, the wiki's original dark theme, working internal links and wiki redirects, and a full-text search index.

## How it works

The scraper (`scrape_bg3wiki.py`) runs four resumable phases:

1. **fetch** — enumerates content pages from the site's own sitemaps (which exclude talk/user/special junk by design) and downloads each rendered page. Stays off the robots.txt-disallowed API, uses a contact User-Agent, and rate-limits to 10 requests/second globally.
2. **probe** — resolves internal links pointing at wiki redirect titles so navigation works offline.
3. **rewrite** — produces offline HTML: images (including retina `srcset` variants) and stylesheets localized, CSS-internal `url()` references localized, internal links rewritten to relative paths, scripts and `[edit]` links stripped, redirects materialized as stubs. Links to things deliberately not mirrored (categories, file pages, meta pages, external sites) point at the live site.
4. **assets** — downloads every referenced image/CSS asset (deduplicated, size-capped, resumable).

The result is a browsable static mirror in `mirror/` (open `mirror/index.html`, no server needed). `check_mirror.py` verifies that every local reference resolves on disk.

`build_zim.py` then packages the mirror with [python-libzim](https://github.com/openzim/python-libzim): articles become fulltext-indexed `FRONT_ARTICLE` items, wiki redirects become native ZIM redirection entries, plus openZIM metadata and an icon.

## Usage

```bash
python3 -m venv .venv
./.venv/bin/pip install requests beautifulsoup4 lxml libzim pillow

# full pipeline (resumable; re-running skips completed work)
./.venv/bin/python scrape_bg3wiki.py --phase all --rate 10 --workers 6

# validate the mirror
./.venv/bin/python check_mirror.py

# package as ZIM
./.venv/bin/python build_zim.py bg3wiki_$(date +%Y-%m).zim
```

A full run downloads ~12 GB across ~100k requests and takes a few hours at the default polite rate. Please don't raise the rate limit; bg3.wiki is a donation-funded community site.

## Licensing

The scraper code is provided as-is. The wiki content itself is © its contributors under [CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/) — personal/offline use is fine; redistribution of content must keep attribution, the same license, and be non-commercial.
