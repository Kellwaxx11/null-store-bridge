import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import app as bridge

name = sys.argv[1] if len(sys.argv) > 1 else next(iter(bridge.SITES))
max_pages = int(sys.argv[2]) if len(sys.argv) > 2 else 20
workers = int(sys.argv[3]) if len(sys.argv) > 3 else 2
delay = float(sys.argv[4]) if len(sys.argv) > 4 else 0.3
mode = sys.argv[5] if len(sys.argv) > 5 else "full"

site = bridge.SITES[name]


def one(iid):
    time.sleep(delay)
    try:
        bridge.ensure_meta(name, site, iid, flush=False)
    except Exception as exc:
        print(f"  meta fail {iid}: {exc}", flush=True)
    base = bridge.cover_base(name, iid)
    none = base + ".none"
    have = bridge.cover_file(base)
    if os.path.exists(none) and bridge.age(none) < bridge.NONE_RETRY:
        return "skip"
    if have and bridge.age(have) < bridge.COVER_MAX_AGE:
        return "skip"
    try:
        return "ok" if bridge.get_cover(name, site, iid) else "none"
    except Exception as exc:
        print(f"  fail {iid}: {exc}", flush=True)
        return "fail"


total = 0
for page in range(1, max_pages + 1):
    try:
        items = bridge.listing(name, site, page)
    except Exception as exc:
        print(f"page {page}: listing failed: {exc}", flush=True)
        break
    if not items:
        print(f"page {page}: empty, stopping", flush=True)
        break
    total += len(items)
    if mode == "index":
        print(f"page {page}: {len(items)} topics indexed ({total} total)", flush=True)
        time.sleep(2)
        continue
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(one, [i[0] for i in items]))
    bridge.flush_meta(name)
    print(
        f"page {page}: {len(items)} topics, {results.count('ok')} new covers, "
        f"{results.count('none')} no cover, {results.count('skip')} cached, "
        f"{results.count('fail')} failed",
        flush=True,
    )
    if results.count("fail") > len(items) // 2:
        print("too many failures, cookies expired or blocked; stopping", flush=True)
        break

print("finished", flush=True)
