#!/usr/bin/env python3
"""Validate the offline mirror: relative refs resolve to files on disk,
and count what still points at the network."""
import os
import re
import sys
from urllib.parse import unquote, urlsplit
from bs4 import BeautifulSoup

ROOT = os.path.dirname(os.path.abspath(__file__))
PAGES = os.path.join(ROOT, "mirror", "wiki")

missing = {}
external = {}
checked = 0
files = sorted(f for f in os.listdir(PAGES) if f.endswith(".html"))
if len(sys.argv) > 1:
    files = files[:int(sys.argv[1])]

for fname in files:
    path = os.path.join(PAGES, fname)
    with open(path, "rb") as f:
        data = f.read()
    if len(data) < 2048:  # redirect stub
        continue
    soup = BeautifulSoup(data, "lxml")
    checked += 1
    refs = []
    for tag in soup.find_all(["a", "img", "link", "source", "area"]):
        for attr in ("href", "src", "poster"):
            v = tag.get(attr)
            if v:
                refs.append(v)
        if tag.get("srcset"):
            for cand in tag["srcset"].split(","):
                refs.append(cand.strip().split(None, 1)[0])
    for r in refs:
        if r.startswith(("data:", "mailto:", "#", "javascript:")):
            continue
        parts = urlsplit(r)
        if parts.scheme:
            host = parts.netloc
            external[host] = external.get(host, 0) + 1
            continue
        rel = unquote(parts.path)
        if not rel:
            continue
        target = os.path.normpath(os.path.join(PAGES, rel))
        if not os.path.exists(target):
            missing.setdefault(rel, []).append(fname)

print("pages checked: %d" % checked)
print("external refs by host:")
for h, n in sorted(external.items(), key=lambda x: -x[1]):
    print("  %6d  %s" % (n, h))
print("missing local files: %d" % len(missing))
for rel, pages in sorted(missing.items())[:20]:
    print("  %s  (e.g. in %s)" % (rel, pages[0]))
