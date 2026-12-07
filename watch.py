#!/usr/bin/env python3
"""WePanel paper watch.

Finds papers posted in the last few days that match each WePanel subject,
using free public APIs only (no AI, no keys):
  - arXiv API            https://export.arxiv.org/api/query
  - bioRxiv API          https://api.biorxiv.org/details/biorxiv/...
  - Crossref API         https://api.crossref.org  (the journals the subject's
                         existing papers were published in)

It also watches authors: it looks up who wrote the papers already in each
subject (the arXiv IDs and DOIs in `known`), and searches arXiv and Crossref for
anything new by them, whatever words it uses. Crossref also indexes bioRxiv.

Reads sources.json, writes candidates.json. Python 3 standard library only.
Run `python3 watch.py --list-authors` to print the watched authors and stop.
"""
import datetime as dt
import html
import json
import os
import re
import sys
import time
import unicodedata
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


# ---------------------------------------------------------------- author names

def ascii_lower(s):
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def split_name(name):
    """'Federico Capasso' or 'Capasso, F.' -> ('capasso', 'federico' or 'f').

    The family part is the last word of the surname, so 'de Haan' and
    'Ruiz de Galarreta' compare on 'haan' and 'galarreta'. Returns None for
    things that are not a person's name (e.g. 'et al.')."""
    name = ascii_lower(name).strip()
    if not name or "et al" in name:
        return None
    if "," in name:
        family, given = (x.strip() for x in name.split(",", 1))
    else:
        parts = name.split()
        if len(parts) < 2:
            return None
        family, given = parts[-1], " ".join(parts[:-1])
    family = re.sub(r"[^a-z\-' ]", "", family).split()
    given = re.findall(r"[a-z]+", given)
    if not family or not given:
        return None
    return family[-1], given[0]


def same_person(a, b):
    """Two split names match when the family names are equal and the first given
    names are equal, or one of them is only an initial with the same letter."""
    if not a or not b or a[0] != b[0]:
        return False
    ga, gb = a[1], b[1]
    if len(ga) == 1 or len(gb) == 1:
        return ga[0] == gb[0]
    return ga == gb


def is_watched(w, s):
    """Strict match of a paper's author `s` against a watched person `w`.

    An initial on the paper ('Wu, Z.', as bioRxiv lists everyone) is not enough
    for a watched person whose full first name we know: common surnames would
    pull in unrelated papers. arXiv and Crossref give full first names."""
    if not w or not s or w[0] != s[0]:
        return False
    if len(s[1]) == 1 and len(w[1]) > 1:
        return False
    return same_person(w, s)


def watched_in(authors, watch):
    """Names from `watch` (list of (name, split)) that appear in `authors`."""
    splits = [split_name(a) for a in authors]
    return [name for name, w in watch if any(is_watched(w, s) for s in splits)]


def crossref_name(a):
    return " ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name", "")


def authors_of_known(ids):
    """Author lists of the papers in `known`, looked up on arXiv and Crossref."""
    arxiv_ids = [i for i in ids if not i.startswith("10.")]
    dois = [i for i in ids if i.startswith("10.")]
    lists, errors = [], []
    for k in range(0, len(arxiv_ids), 50):
        url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(
            {"id_list": ",".join(arxiv_ids[k:k + 50]), "max_results": 50})
        try:
            root = ET.fromstring(get(url))
            for e in root.findall(ATOM + "entry"):
                names = [clean(a.findtext(ATOM + "name")) for a in e.findall(ATOM + "author")]
                if names:
                    lists.append(names)
        except Exception as e:
            errors.append(f"arXiv author lookup: {e}")
        time.sleep(3)
    for doi in dois:
        try:
            data = json.loads(get("https://api.crossref.org/works/" + urllib.parse.quote(doi)))["message"]
            names = [crossref_name(a) for a in data.get("author") or []]
            if names:
                lists.append(names)
        except Exception as e:
            errors.append(f"Crossref author lookup {doi}: {e}")
        time.sleep(1)
    return lists, errors


def pick_authors(lists, mode):
    """First and last author of each paper ('first_last'), or everyone ('all')."""
    picked = []
    for names in lists:
        names = [n for n in names if split_name(n)]
        if not names:
            continue
        picked += names if mode == "all" else [names[0], names[-1]]
    seen = {}
    for n in picked:
        seen.setdefault(split_name(n), n)
    # 'F. Capasso' is dropped when 'Federico Capasso' is also there
    return [n for s, n in seen.items()
            if len(s[1]) > 1 or not any(t[0] == s[0] and len(t[1]) > 1 and t[1][0] == s[1]
                                        for t in seen)]


def arxiv_by_author(name, since, max_pages=3):
    """New arXiv papers whose author list contains this person."""
    family, given = split_name(name)
    q = f"au:{family}_{given[0]}"
    out = []
    for page in range(max_pages):
        url = ("https://export.arxiv.org/api/query?" + urllib.parse.urlencode({
            "search_query": q, "sortBy": "submittedDate", "sortOrder": "descending",
            "start": page * 100, "max_results": 100}))
        root = ET.fromstring(get(url))
        entries = root.findall(ATOM + "entry")
        out += arxiv_entries(entries, since)
        time.sleep(3)
        if len(entries) < 100 or any((e.findtext(ATOM + "published") or "")[:10] < since for e in entries):
            break
    return [p for p in out if watched_in(p["authors"], [(name, (family, given))])]


def crossref_by_author(name, since):
    """New Crossref works (journals, proceedings, bioRxiv and other preprints) by this person."""
    params = {"query.author": name, "rows": 50,
              "filter": f"from-created-date:{since}",
              "select": "DOI,title,author,created,container-title,abstract,URL,type,publisher"}
    if CONTACT:
        params["mailto"] = CONTACT
    msg = json.loads(get("https://api.crossref.org/works?" + urllib.parse.urlencode(params)))["message"]
    out = []
    for it in msg.get("items") or []:
        if it.get("type") not in ("journal-article", "proceedings-article", "posted-content"):
            continue
        p = crossref_item(it, "")
        if it.get("type") == "posted-content":
            doi = (it.get("DOI") or "").lower()
            p["venue"] = ("bioRxiv/medRxiv" if doi.startswith(("10.1101/", "10.64898/"))
                          else "Preprint" + (f" ({it['publisher']})" if it.get("publisher") else ""))
        if watched_in(p["authors"], [(name, split_name(name))]):
            out.append(p)
    return out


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
        out += arxiv_entries(entries, since)
        reached_old = any((e.findtext(ATOM + "published") or "")[:10] < since for e in entries)
        if reached_old or len(entries) < 100:
            break
        start += 100
        time.sleep(3)  # arXiv asks for 3 s between calls
    return out


def arxiv_entries(entries, since):
    out = []
    for e in entries:
        published = (e.findtext(ATOM + "published") or "")[:10]
        if not published or published < since:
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


def crossref_item(it, journal_name):
    parts = (it.get("created") or {}).get("date-parts") or [[None]]
    date = "-".join(f"{p:02d}" if i else str(p) for i, p in enumerate(parts[0]) if p)
    return {
        "title": clean((it.get("title") or [""])[0]),
        "authors": [crossref_name(a) for a in it.get("author") or []],
        "date": date,
        "arxiv": None,
        "doi": it.get("DOI"),
        "venue": (it.get("container-title") or [journal_name])[0],
        "link": "https://doi.org/" + it.get("DOI", ""),
        "abstract": clean(it.get("abstract")),
        "source": "Crossref API",
    }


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
        out += [crossref_item(it, name) for it in items]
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


def watch_list(s, mode):
    """(names, errors): the authors watched for one subject."""
    names, errors = list(s.get("authors", [])), []
    if mode in ("first_last", "all"):
        lists, errors = authors_of_known(s.get("known", []))
        names += pick_authors(lists, mode)
    names = pick_authors([[n] for n in names], "all")  # drop repeats
    for n in s.get("ignore_authors", []):
        names = [m for m in names if not same_person(split_name(m), split_name(n))]
    return names, errors


def in_field(paper, terms):
    """True when the title or abstract mentions one of the subject's field words
    (each matched at the start of a word). No list means no check."""
    if not terms:
        return True
    text = ascii_lower(paper["title"] + " " + (paper.get("abstract") or ""))
    return any(re.search(r"\b" + re.escape(t.lower()), text) for t in terms)


def main():
    cfg = json.load(open(os.path.join(HERE, "sources.json")))
    today = dt.datetime.now(dt.timezone.utc).date()
    since = (today - dt.timedelta(days=int(cfg.get("lookback_days", 8)))).isoformat()
    cap = int(cfg.get("max_candidates_per_subject", 10))
    author_cap = int(cfg.get("max_author_candidates_per_subject", 5))
    mode = cfg.get("watch_paper_authors", "first_last")
    result = {"generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
              "since": since, "until": today.isoformat(), "subjects": {}}

    if "--list-authors" in sys.argv:
        for sid, s in cfg["subjects"].items():
            names, errors = watch_list(s, mode)
            print(f"{sid} ({len(names)}): " + "; ".join(names))
            for e in errors:
                print("  error:", e)
        return 0

    journal_cache, biorxiv_cache, author_cache = {}, None, {}
    for sid, s in cfg["subjects"].items():
        errors, pool, sources_used = [], [], []

        watch, author_errors = watch_list(s, mode)
        errors += author_errors
        watch_split = [(n, split_name(n)) for n in watch]
        done, hits = {"arXiv": 0, "Crossref": 0}, {"arXiv": 0, "Crossref": 0}
        for name in watch:
            for src, fn in (("arXiv", arxiv_by_author), ("Crossref", crossref_by_author)):
                key = (src, split_name(name))
                try:
                    if key not in author_cache:
                        author_cache[key] = fn(name, since)
                        time.sleep(1)
                    pool += author_cache[key]
                    done[src] += 1
                    hits[src] += len(author_cache[key])
                except Exception as e:
                    errors.append(f"{src} author search {name}: {e}")
        if watch:
            sources_used.append(
                f"author watch: {len(watch)} authors; arXiv searched for {done['arXiv']} "
                f"({hits['arXiv']} papers), Crossref for {done['Crossref']} ({hits['Crossref']} papers)")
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
            by = watched_in(p["authors"], watch_split)
            if by and not fams and not in_field(p, s.get("author_context")):
                by = []  # same name, different field: almost always another person
            if not fams and not by:
                continue
            seen_ids |= ids
            seen_titles.add(nt)
            p = dict(p)  # the author cache is shared between subjects
            p["families"], p["score"] = fams, score
            p["watched_authors"] = by
            p["matched_by"] = "keywords and authors" if fams and by else ("authors" if by else "keywords")
            p["authors"] = p["authors"][:8] + (["et al."] if len(p["authors"]) > 8 else [])
            p["abstract"] = p["abstract"][:900] + ("..." if len(p["abstract"]) > 900 else "")
            found.append(p)
        rank = lambda p: (bool(p["families"]), p["score"], p["date"] or "")
        # Keyword matches fill their slots as before. Author matches that are left over
        # (mostly papers the keywords missed) get their own extra slots, so a noisy
        # name can never push out a keyword match.
        by_keyword = sorted((p for p in found if p["families"]), key=rank, reverse=True)[:cap]
        chosen = {id(p) for p in by_keyword}
        # Papers by two or more watched people come first: a strong sign it's the right group.
        by_author = sorted((p for p in found if p["watched_authors"] and id(p) not in chosen),
                           key=lambda p: (len(p["watched_authors"]),) + rank(p), reverse=True)[:author_cap]
        picked = sorted(by_keyword + by_author, key=lambda p: (p["score"], p["date"] or ""), reverse=True)
        result["subjects"][sid] = {
            "title": s.get("title", sid),
            "matched": len(found),
            "matched_by_authors": sum(1 for p in found if p["watched_authors"]),
            "candidates": picked,
            "watched_authors": watch,
            "sources": sources_used,
            "errors": errors,
        }
        print(f"{sid}: {len(pool)} new items checked, {len(found)} matched "
              f"({result['subjects'][sid]['matched_by_authors']} by watched authors), {len(errors)} errors")

    with open(os.path.join(HERE, "candidates.json"), "w") as f:
        json.dump(result, f, indent=1, ensure_ascii=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
