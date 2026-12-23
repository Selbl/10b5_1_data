"""Download the SEC fails-to-deliver files, whose PRICE field is the previous day's close.

    TENB51_USER_AGENT="Name, email" python validation/prices/fetch_sec_closes.py CACHE_DIR

Source: https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data
Keep CACHE_DIR outside the repository: the prices are for checking only.
"""
import os
import re
import sys
import time
import zipfile
from pathlib import Path

import requests

PAGE = "https://www.sec.gov/data-research/sec-markets-data/fails-deliver-data"
cache = Path(sys.argv[1])
cache.mkdir(parents=True, exist_ok=True)
s = requests.Session()
s.headers["User-Agent"] = os.environ["TENB51_USER_AGENT"]
page = s.get(PAGE, timeout=60)
page.raise_for_status()
links = sorted(set(re.findall(r'href="(/files/[^"]*fails[^"]*\.zip)"', page.text)))
failed = []
for link in links:
    dest = cache / link.rsplit("/", 1)[1]
    if dest.exists() and zipfile.is_zipfile(dest):
        continue
    r = s.get("https://www.sec.gov" + link, timeout=120)
    if r.ok:
        dest.write_bytes(r.content)
    if not r.ok or not zipfile.is_zipfile(dest):
        dest.unlink(missing_ok=True)
        failed.append((link, r.status_code))
        if r.status_code in (403, 429):
            break
    time.sleep(0.5)
print(len(links), "files listed,", len(list(cache.glob("*.zip"))), "in the cache, failed:", failed)
