#!/usr/bin/env python3
"""WePanel paper watch.

Finds papers posted in the last few days that match each WePanel subject,
using free public APIs only (no AI, no keys):
  - arXiv API            https://export.arxiv.org/api/query
  - bioRxiv API          https://api.biorxiv.org/details/biorxiv/...
  - Crossref API         https://api.crossref.org  (the journals the subject's
                         existing papers were published in)

Reads sources.json, writes candidates.json. Python 3 standard library only.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

HERE = os.path.dirname(os.path.abspath(__file__))
CONTACT = os.environ.get("CONTACT_EMAIL", "").strip()
UA = "WePanel-paper-watch/1.0" + (f" (mailto:{CONTACT})" if CONTACT else "")
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"


def get(url, tries=3, pause=3.0):
    """GET a URL and return the body as text, retrying on temporary errors."""
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (400, 404):
                break
        except Exception as e:  # network hiccup
            last = e
        time.sleep(pause * (i + 1))
    raise RuntimeError(f"{url} -> {last}")


def clean(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


# ---------------------------------------------------------------- sources

def arxiv_search(phrases, since):
    """Newest-first arXiv results for any of the phrases, back to `since`."""
    q = " OR ".join(f'ti:"{p}" OR abs:"{p}"' for p in phrases)
    out, start = [], 0
    while start < 600:
        url = ("https://export.arxiv.org/api/query?" + urllib.parse.urlencode({
            "search_query": q, "sortBy": "submittedDate", "sortOrder": "descending",
            "start": start, "max_results": 100}))
        root = ET.fromstring(get(url))
        entries = root.findall(ATOM + "entry")
        if not entries:
            break
        reached_old = False
        for e in entries:
            published = (e.findtext(ATOM + "published") or "")[:10]
            if published and published < since:
                reached_old = True
                continue
            abs_url = e.findtext(ATOM + "id") or ""
            m = re.search(r"abs/([^v\s]+)", abs_url)
            aid = m.group(1) if m else abs_url
            out.append({
                "title": clean(e.findtext(ATOM + "title")),
                "authors": [clean(a.findtext(ATOM + "name")) for a in e.findall(ATOM + "author")],
                "date": published,
                "arxiv": aid,
                "doi": (e.findtext(ARXIV_NS + "doi") or "").strip() or None,
                "venue": "arXiv",
                "link": f"https://arxiv.org/abs/{aid}",
                "abstract": clean(e.findtext(ATOM + "summary")),
                "source": "arXiv API",
            })
        if reached_old or len(entries) < 100:
            break
        start += 100
        time.sleep(3)  # arXiv asks for 3 s between calls
    return out


def biorxiv_range(since, until):
    out, cursor = [], 0
    while cursor < 5000:
        data = json.loads(get(f"https://api.biorxiv.org/details/biorxiv/{since}/{until}/{cursor}"))
        rows = data.get("collection") or []
        for r in rows:
            out.append({
                "title": clean(r.get("title")),
                "authors": [a.strip() for a in (r.get("authors") or "").split(";") if a.strip()],
                "date": r.get("date"),
                "arxiv": None,
                "doi": r.get("doi"),
                "venue": "bioRxiv" + (f" ({r['category']})" if r.get("category") else ""),
                "link": f"https://www.biorxiv.org/content/{r.get('doi')}v{r.get('version', 1)}",
                "abstract": clean(r.get("abstract")),
                "source": "bioRxiv API",
            })
        msg = (data.get("messages") or [{}])[0]
        total, count = int(msg.get("total", 0) or 0), int(msg.get("count", 0) or 0)
        if not rows or count == 0 or cursor + count >= total:
            break
        cursor += count
        time.sleep(1)
    return out


def crossref_journal_of(doi):
    """(ISSN, journal name) for a DOI, or None for non-journal items."""
    data = json.loads(get("https://api.crossref.org/works/" + urllib.parse.quote(doi)))["message"]
    issns = data.get("ISSN") or []
    if data.get("type") != "journal-article" or not issns:
        return None
    name = (data.get("container-title") or [""])[0]
    return issns[0], name


def crossref_new_in_journal(issn, name, since):
    out, cursor = [], "*"
    params = {"filter": f"from-created-date:{since},type:journal-article", "rows": 1000,
              "select": "DOI,title,author,created,container-title,abstract,URL"}
    if CONTACT:
        params["mailto"] = CONTACT
    for _ in range(10):
        params["cursor"] = cursor
        url = f"https://api.crossref.org/journals/{issn}/works?" + urllib.parse.urlencode(params)
        msg = json.loads(get(url))["message"]
        items = msg.get("items") or []
        for it in items:
            authors = [" ".join(x for x in (a.get("given"), a.get("family")) if x) for a in it.get("author") or []]
            parts = (it.get("created") or {}).get("date-parts") or [[None]]
            date = "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts[0]) if p)
            out.append({
                "title": clean((it.get("title") or [""])[0]),
                "authors": authors,
                "date": date,
                "arxiv": None,
                "doi": it.get("DOI"),
                "venue": (it.get("container-title") or [name])[0],
                "link": "https://doi.org/" + it.get("DOI", ""),
                "abstract": clean(it.get("abstract")),
                "source": "Crossref API",
            })
        cursor = msg.get("next-cursor")
        if not items or not cursor or len(items) < 1000:
            break
        time.sleep(1)
    return out


# ---------------------------------------------------------------- matching

def match(paper, families):
    """Return (score, family keys) for a paper against the subject's rules."""
    title = paper["title"].lower()
    text = title + " " + (paper.get("abstract") or "").lower()
    fams, score = [], 0
    for key, rule in families.items():
        hits = [t for t in rule.get("terms", []) if t.lower() in text]
        if not hits:
            continue
        req = rule.get("require")
        if req and not any(r.lower() in text for r in req):
            continue
        fams.append(key)
        score += sum(3 if t.lower() in title else 1 for t in hits)
    return score, fams


def main():
    cfg = json.load(open(os.path.join(HERE, "sources.json")))
    today = dt.datetime.now(dt.timezone.utc).date()
    since = (today - dt.timedelta(days=int(cfg.get("lookback_days", 8)))).isoformat()
    cap = int(cfg.get("max_candidates_per_subject", 10))
    result = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "since": since, "until": today.isoformat(), "subjects": {}}

    journal_cache, biorxiv_cache = {}, None
    for sid, s in cfg["subjects"].items():
        errors, pool, sources_used = [], [], []
        try:
            pool += arxiv_search(s.get("arxiv_query", []), since)
            sources_used.append("arXiv")
        except Exception as e:
            errors.append(f"arXiv: {e}")
        time.sleep(3)

        if s.get("biorxiv"):
            try:
                if biorxiv_cache is None:
                    biorxiv_cache = biorxiv_range(since, today.isoformat())
                pool += biorxiv_cache
                sources_used.append("bioRxiv")
            except Exception as e:
                errors.append(f"bioRxiv: {e}")

        journals = {}
        for doi in s.get("seed_dois", []):
            try:
                if doi not in journal_cache:
                    journal_cache[doi] = crossref_journal_of(doi)
                    time.sleep(1)
                j = journal_cache[doi]
                if j:
                    journals[j[0]] = j[1]
            except Exception as e:
                errors.append(f"Crossref lookup {doi}: {e}")
        for issn, name in journals.items():
            key = ("journal", issn)
            try:
                if key not in journal_cache:
                    journal_cache[key] = crossref_new_in_journal(issn, name, since)
                    time.sleep(1)
                pool += journal_cache[key]
                sources_used.append(f"{name} (ISSN {issn})")
            except Exception as e:
                errors.append(f"Crossref {name}: {e}")

        known = {k.lower() for k in s.get("known", [])}
        seen_ids, seen_titles, found = set(), set(), []
        for p in pool:
            ids = {x.lower() for x in (p.get("arxiv"), p.get("doi")) if x}
            nt = norm_title(p["title"])
            if not nt or ids & known or ids & seen_ids or nt in seen_titles:
                continue
            score, fams = match(p, s["families"])
            if not fams:
                continue
            seen_ids |= ids
            seen_titles.add(nt)
            p["families"], p["score"] = fams, score
            p["authors"] = p["authors"][:8] + (["et al."] if len(p["authors"]) > 8 else [])
            p["abstract"] = p["abstract"][:900] + ("..." if len(p["abstract"]) > 900 else "")
            found.append(p)
        found.sort(key=lambda p: (p["score"], p["date"] or ""), reverse=True)
        result["subjects"][sid] = {
            "title": s.get("title", sid),
            "matched": len(found),
            "candidates": found[:cap],
            "sources": sources_used,
            "errors": errors,
        }
        print(f"{sid}: {len(pool)} new items checked, {len(found)} matched, {len(errors)} errors")

    with open(os.path.join(HERE, "candidates.json"), "w") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
