# CLAUDE.md

Context for Claude Code sessions working in this repo.

## What this is

A pipeline that mirrors https://bg3.wiki/ (MediaWiki 1.43, ~13k content articles) into a static offline copy and packages it as a Kiwix ZIM archive. Built July 2026.

## Layout

- `scrape_bg3wiki.py` — the scraper. Four resumable phases (`--phase fetch|probe|rewrite|assets|all`). State lives in `work/` (raw HTML, `probe_cache.json`, `assets_wanted.json`, failure logs); output lives in `mirror/` (`wiki/*.html` + `_assets/`). Both directories are gitignored and reproducible.
- `build_zim.py` — packages `mirror/` into a ZIM via python-libzim. Articles are `FRONT_ARTICLE` + fulltext-indexed; wiki redirects (from `work/probe_cache.json`) become native ZIM redirection entries; redirect targets are resolved through the scraper's filename map (import from `scrape_bg3wiki`), never by recomputing names ad hoc.
- `check_mirror.py` — integrity checker: parses every mirrored page and asserts all relative hrefs/srcs/srcsets resolve to files on disk. Run it after any rewrite change; expect `missing local files: 0`.

## Hard constraints (do not relax)

- **Politeness**: global rate cap 10 req/s, contact User-Agent, retries honor `Retry-After`. bg3.wiki is donation-funded.
- **robots.txt**: `api.php` and `Special:` are disallowed — page enumeration comes from the sitemaps at `/sitemap.xml`, redirect resolution from `rel="canonical"` on regular `/wiki/` pages. Don't switch to the MediaWiki API.
- **Content-only**: mirrored namespaces are main + `Guide:`/`Modding:`/`Mods:` (sitemap NS_0/3000/3002/3004). Category/File/meta/talk pages intentionally stay as absolute links to the live site.

## Gotchas learned the hard way

- **APFS case-insensitivity**: article filenames that differ only by case collide on macOS. The filename map (`build_filename_map`) disambiguates with `~N` suffixes (e.g. `HELP.html` vs `Help~2.html`), and redirect-stub writing must never create a file whose lowercased name matches a real article's — a stub created before its case-colliding article once silently stole the article's filename casing and dropped 7 articles from the ZIM.
- Asset URLs carry cache-buster query strings (`foo.svg?f88ee`); strip queries before deriving local paths or `?` ends up in filenames.
- Python's `ThreadPoolExecutor` drains already-submitted futures even when the main thread raises — a "crashed" phase may actually have kept downloading for hours. Check file counts on disk before assuming work was lost.
- bs4 reorders tag attributes on serialization; don't grep mirrored HTML for exact attribute order.

## Environment

`./.venv/bin/python` (Python 3.9, system LibreSSL warning from urllib3 is harmless). Deps: requests, beautifulsoup4, lxml, libzim, pillow. `libzim-main/` (if present locally) is the upstream C++ libzim source kept for API reference only — not part of the build, not committed.
