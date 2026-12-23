# -*- coding: utf-8 -*-
"""Rang von Web-Treffern nach Rechtsverbindlichkeit.

Kein harter Filter: amtliche Hosts und Rechtsprechung nach vorn, bekannte
Ratgeber nach hinten, unbekannte Seiten bleiben dazwischen.

Relevanz schlägt Stufe: Wer nicht zum Suchbegriff passt (relevance 0), rutscht
nach unten — auch wenn die Quelle amtlich ist. Die Stufe entscheidet nur bei
ähnlicher Relevanz (Gleichstand). `web.web_search` sortiert deshalb nach
`(-relevance, band)`.
"""

import re
import urllib.parse

# host → (stufe, rolle). Längere Hosts vor Suffix-Regeln prüfen.
_EXACT = {
    "gesetze-im-internet.de": (1, "gesetz"),
    "bgbl.de": (1, "gesetz"),
    "eur-lex.europa.eu": (1, "gesetz"),
    "rechtsprechung-im-internet.de": (1, "rechtsprechung"),
    "bundesarbeitsgericht.de": (1, "rechtsprechung"),
    "bundessozialgericht.de": (1, "rechtsprechung"),
    "bundesgerichtshof.de": (1, "rechtsprechung"),
    "bundesverfassungsgericht.de": (1, "rechtsprechung"),
    "bundesfinanzhof.de": (1, "rechtsprechung"),
    "bverwg.de": (1, "rechtsprechung"),
    "dejure.org": (1, "rechtsprechung"),
    "openjur.de": (1, "rechtsprechung"),
    "baua.de": (2, "behoerde"),
    "gmbl.de": (2, "behoerde"),
    "umweltbundesamt.de": (2, "behoerde"),
    "komnet.nrw.de": (2, "behoerde"),
    "dakks.de": (2, "behoerde"),
    "laga-online.de": (2, "behoerde"),
    "lawa.de": (2, "behoerde"),
    "echa.europa.eu": (2, "behoerde"),
    "recht.nrw.de": (2, "behoerde"),
    "gesetze-bayern.de": (2, "behoerde"),
    "landesrecht-bw.de": (2, "behoerde"),
    "gesetze.berlin.de": (2, "behoerde"),
    # Berufsgenossenschaften und Unfallkassen (Testbericht 2026-12-12, V1:
    # „Berufsgenossenschaften deutlich über kommerzielle Anbieter“).
    "vbg.de": (3, "erlaeuterung"),
    "bgn.de": (3, "erlaeuterung"),
    "bgn-branchenwissen.de": (3, "erlaeuterung"),
    "bghm.de": (3, "erlaeuterung"),
    "bgbau.de": (3, "erlaeuterung"),
    "bgetem.de": (3, "erlaeuterung"),
    "bgrci.de": (3, "erlaeuterung"),
    "bgw-online.de": (3, "erlaeuterung"),
    "bg-verkehr.de": (3, "erlaeuterung"),
    "bghw.de": (3, "erlaeuterung"),
    "bgq.de": (3, "erlaeuterung"),
    "svlfg.de": (3, "erlaeuterung"),
    "uv-bund-bahn.de": (3, "erlaeuterung"),
    "unfallkasse-nrw.de": (3, "erlaeuterung"),
    "ukbw.de": (3, "erlaeuterung"),
    "kuvb.de": (3, "erlaeuterung"),
    "din.de": (3, "norm"),
    "beuth.de": (3, "norm"),
    "iso.org": (3, "norm"),
    "vfdb.de": (3, "norm"),
    "vds.de": (3, "norm"),
    "verbraucherzentrale.de": (5, "ratgeber"),
    "wohnschutz.com": (5, "ratgeber"),
}

# Landes- und Bundesportale, wenn sie in der offenen Suche auftauchen.
_LAND_SUFFIXES = (
    "niedersachsen.de",
    "nrw.de",
    "bayern.de",
    "sachsen.de",
    "sachsen-anhalt.de",
    "thueringen.de",
    "hessen.de",
    "rlp.de",
    "saarland.de",
    "berlin.de",
    "hamburg.de",
    "bremen.de",
    "schleswig-holstein.de",
    "mecklenburg-vorpommern.de",
    "baden-wuerttemberg.de",
    "brandenburg.de",
    "bund.de",
)

def preferred_domains():
    """Hosts für die zusätzliche Amtssuche. Apex zieht Unterdomains mit."""
    hosts = [h for h, (stufe, _rolle) in _EXACT.items() if stufe <= 2]
    hosts.append("dguv.de")
    return hosts


def classify(url):
    """None, wenn der Host keine Stufe hat. Sonst {stufe, rolle}."""
    host = _host(url)
    if not host:
        return None
    path = _path(url)
    exact = _match_exact(host)
    if exact:
        return {"stufe": exact[0], "rolle": exact[1]}
    if host == "dguv.de" or host.endswith(".dguv.de"):
        return _dguv(path)
    for suffix in _LAND_SUFFIXES:
        if host == suffix or host.endswith("." + suffix):
            return {"stufe": 2, "rolle": "behoerde"}
    return None


def annotate(row):
    """Kopie der Zeile mit stufe/rolle, wenn bekannt."""
    if not isinstance(row, dict):
        return row
    info = classify(row.get("url"))
    if not info:
        return row
    item = dict(row)
    item["stufe"] = info["stufe"]
    item["rolle"] = info["rolle"]
    return item


def band(row):
    """Sortierband: 1–4 amtlich, dann offen, Ratgeber zuletzt."""
    if not isinstance(row, dict):
        return 4
    rolle = row.get("rolle")
    stufe = row.get("stufe")
    if rolle == "ratgeber" or stufe == 5:
        return 5
    if isinstance(stufe, int) and 1 <= stufe <= 4:
        return stufe - 1
    return 4


# --- Relevanz: passt der Treffer zum Suchbegriff? ---------------------------
# Füllwörter und Frage-/Bitte-Formen, die im Inhalt nichts sagen.
_STOPWORDS = frozenset(
    """
    der die das dem den des ein eine einen einer einem eines ist sind war waren
    und oder aber wie was wer wann wo welche welcher welches nicht ja nein auch
    nur noch dann wenn weil damit daher sowie gemäß laut mit ohne von vom zum zur
    im am an auf aus bei bis durch gegen um zu über unter nach vor für fuer
    the and or of for to in on at a an is are was were
    bitte such suche suchen ich mir mich dir dich uns sie ihr gerne mal
    zeig zeige zeigen kannst du einmal
    """.split()
)


# Deutsche Wortstämme: typische Endungen abtrennen („pruefen“/„pruefung“ →
# „pruf“), damit Formen desselben Stamms zusammenfinden. Nie unter 4 Zeichen.
_STEM_SUFFIXES = (
    "ungen", "ungen", "heit", "keit", "lich", "isch", "ung", "end", "ern",
    "ten", "em", "en", "er", "es", "st", "e", "n", "s", "t",
)


def _stem(word):
    for suf in _STEM_SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 4:
            return word[: -len(suf)]
    return word


def _fold(text):
    return (
        str(text or "")
        .lower()
        .replace("ä", "a")
        .replace("ö", "o")
        .replace("ü", "u")
        .replace("ß", "ss")
    )


def query_terms(query):
    """Bedeutsame Suchbegriffe (Stämme, Stoppwörter raus, ohne Duplikate)."""
    words = re.findall(r"[a-z0-9§]+", _fold(query))
    out = []
    seen = set()
    for w in words:
        if len(w) < 3 or w in _STOPWORDS:
            continue
        stem = _stem(w)
        if len(stem) < 3 or stem in _STOPWORDS or stem in seen:
            continue
        seen.add(stem)
        out.append(stem)
    return out


def _is_word_char(ch):
    # Bindestrich zählt mit: „coronavirus-testverordnung“ ist KEIN eigenes „test“.
    return ch.isalnum() or ch == "-"


def _word_hit(term, hay):
    """2 = eigenes Wort, 1 = Teil eines zusammengesetzten Worts, 0 = fehlt."""
    if not term or not hay:
        return 0
    for m in re.finditer(re.escape(term), hay):
        before = hay[m.start() - 1] if m.start() > 0 else " "
        after = hay[m.end()] if m.end() < len(hay) else " "
        if not _is_word_char(before) and not _is_word_char(after):
            return 2
    if term in hay:
        return 1
    return 0


def relevance(query, row):
    """0.0–1.0: wie sehr passt der Treffer zur Anfrage.

    Titel zählt doppelt, Snippet/URL einfach. Unbekanntes (0.0) wird nicht
    verworfen, aber von jedem relevanten Treffer überholt.
    """
    if not isinstance(row, dict):
        return 0.0
    terms = query_terms(query)
    if not terms:
        return 0.0
    title = _fold(row.get("title"))
    rest = _fold(f"{row.get('snippet') or ''} {row.get('url') or ''}")
    hits = 0
    for t in terms:
        in_title = _word_hit(t, title)
        if in_title:
            hits += in_title * 2
        else:
            hits += _word_hit(t, rest)
    return round(hits / (4.0 * len(terms)), 3)


# Vorsprung amtlicher Quellen (Testbericht 2026-12-12, V1): Bei passender
# Relevanz schlägt die Primärquelle den Ratgeber, statt nur den Gleichstand zu
# brechen. Unter RELEVANCE_FLOOR gibt es keinen Bonus — sonst stünden zu
# „test“ wieder die Testverordnung und DGUV-Testseiten oben.
RELEVANCE_FLOOR = 0.25
_BAND_BONUS = {0: 0.30, 1: 0.25, 2: 0.20, 3: 0.15, 4: 0.0, 5: -0.10}


def score(query, row):
    """Relevanz plus Vorsprung der Quellen-Stufe (nur ab RELEVANCE_FLOOR)."""
    rel = relevance(query, row)
    bonus = _BAND_BONUS.get(band(row), 0.0)
    if rel < RELEVANCE_FLOOR and bonus > 0:
        bonus = 0.0
    return round(rel + bonus, 3)


def rank_key(query, row):
    """Sortierschlüssel: Score (Relevanz + Stufen-Vorsprung), dann Stufe."""
    return (-score(query, row), band(row))


def source_kind(row):
    """„amtlich“ (Gesetz, Behörde, Norm, DGUV), „sekundär“ (alles andere)."""
    if not isinstance(row, dict):
        return "sekundär"
    stufe = row.get("stufe")
    if isinstance(stufe, int) and 1 <= stufe <= 4:
        return "amtlich"
    return "sekundär"


# --- Kanonische URL, Regelwerk, Fassung (V2) --------------------------------
_TRACKING_PARAMS = re.compile(
    r"^(utm_[a-z]+|gclid|fbclid|msclkid|mc_cid|mc_eid|_hs[a-z]+|ref|ref_src|"
    r"jsessionid|phpsessid|sid|sessionid|session_id|cid)$",
    re.I,
)
_PATH_SESSION = re.compile(r";(jsessionid|phpsessid|sid)=[^/?#]*", re.I)


def canonical_url(url):
    """Vergleichsschlüssel: https, ohne www., ohne Tracking/Session, ohne #."""
    raw = str(url or "").strip()
    if not raw:
        return ""
    try:
        p = urllib.parse.urlparse(raw)
    except Exception:
        return raw.lower()
    if not p.netloc:
        return raw.lower()
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = _PATH_SESSION.sub("", p.path or "").rstrip("/")
    params = [
        (k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if not _TRACKING_PARAMS.match(k)
    ]
    query = urllib.parse.urlencode(sorted(params))
    return f"https://{host}{path}" + (f"?{query}" if query else "")


_REG_RE = re.compile(
    r"\b(?P<kind>TRGS|TRBS|TRBA|TRLV|ASR|ASI|AMR|BGV|BGR|BGI|DGUV(?:[\s-]+"
    r"(?:Vorschrift|Regel|Information|Grundsatz|V|R|I|G))?)[\s\-]*"
    r"(?P<num>A?\d+(?:[.\-]\d+)*)",
    re.I,
)
_REG_KIND = {"v": "vorschrift", "r": "regel", "i": "information", "g": "grundsatz"}


def regulation_id(text):
    """Erstes Regelwerk im Text als Schlüssel („dguv-information-205-003“)."""
    found = list(_REG_RE.finditer(_fold(text).replace("_", " ")))
    if not found:
        return ""
    m = found[0]
    if m.group("kind").lower().startswith("bg"):
        # „BGI 847 (DGUV Information 205-003)“: alte Nummer, neue gilt.
        m = next((x for x in found if x.group("kind").lower().startswith("dguv")), m)
    kind = re.sub(r"[\s-]+", " ", m.group("kind").strip().lower())
    parts = kind.split(" ")
    if parts[0] == "dguv" and len(parts) > 1:
        parts[1] = _REG_KIND.get(parts[1], parts[1])
    num = m.group("num").lower().replace(".", "-")
    if parts == ["dguv"] and re.match(r"[123]\d\d-\d{3}$", num):
        # „DGUV 205-003“ ohne Art: die Hunderterstelle legt sie fest.
        parts.append({"1": "regel", "2": "information", "3": "grundsatz"}[num[0]])
    return "-".join(parts + [num])


_YEAR_RE = re.compile(r"(?<!\d)(19[89]\d|20[0-4]\d)(?!\d)")


def doc_year(row):
    """Jahr der Fassung, falls erkennbar (Datum, Titel „Stand 2020“, URL)."""
    if not isinstance(row, dict):
        return None
    pub = str(row.get("published") or "")
    m = _YEAR_RE.search(pub)
    if m:
        return int(m.group(1))
    for field in ("title", "url"):
        years = [int(y) for y in _YEAR_RE.findall(str(row.get(field) or ""))]
        if years:
            return max(years)
    return None


def dedupe_sources(rows):
    """Ein Dokument nur einmal (V2).

    1. Gleiche kanonische URL (www, Tracking, Session) → erster Treffer bleibt.
    2. Gleiches Regelwerk auf demselben Host (TRGS 400 dreifach, DGUV 205-003
       in Fassung 2014 und 2020) → die neueste Fassung bleibt, an der Stelle
       des ersten Treffers.
    3. Gleicher Titel auf demselben Host → erster Treffer bleibt.
    4. Dasselbe Regelwerk bei zwei amtlichen Herausgebern (DGUV Information
       205-003 bei BG Verkehr und VBG, TRGS 400 bei BAuA und BGN; Retest
       2026-12-12) → einmal, und zwar beim höherrangigen Herausgeber. Nur wenn
       das Regelwerk im Titel steht und beide Hosts eine Stufe haben —
       Ratgeber und Blogs über das Regelwerk sind eigener Inhalt und bleiben.
    """
    out = []
    by_url, by_reg, by_title, by_doc = {}, {}, {}, {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        key = canonical_url(row.get("url"))
        if not key or key in by_url:
            continue
        host = _host(row.get("url"))
        reg = regulation_id(f"{row.get('title') or ''} {row.get('url') or ''}")
        title = re.sub(r"\W+", " ", _fold(row.get("title"))).strip()
        rkey = (host, reg) if reg else None
        tkey = (host, title) if len(title) >= 12 else None
        info = classify(row.get("url"))
        title_reg = regulation_id(row.get("title") or "")
        dkey = title_reg if title_reg and info and info["stufe"] <= 4 else None
        hit = None
        cross = False
        if rkey and rkey in by_reg:
            hit = by_reg[rkey]
        elif tkey and tkey in by_title:
            hit = by_title[tkey]
        elif dkey and dkey in by_doc:
            hit = by_doc[dkey]
            cross = True
        by_url[key] = True
        if hit is not None:
            if cross:
                if _outranks(row, out[hit]):
                    out[hit] = dict(row)
            elif _newer(row, out[hit]):
                out[hit] = dict(row)
            continue
        idx = len(out)
        out.append(dict(row))
        if rkey:
            by_reg[rkey] = idx
        if tkey:
            by_title[tkey] = idx
        if dkey:
            by_doc[dkey] = idx
    return out


def _outranks(row, old):
    """True: `row` kommt vom höherrangigen Herausgeber (bei Gleichstand: neuer)."""
    new_s = (classify(row.get("url")) or {}).get("stufe", 9)
    old_s = (classify(old.get("url")) or {}).get("stufe", 9)
    if new_s != old_s:
        return new_s < old_s
    return _newer(row, old)


_AMENDMENT_RE = re.compile(r"\b(?:ae|a)nderung(?:en)?\b")


def _is_amendment(row):
    """Änderungsblatt statt Regelwerk („…/ASR-A2-2-Aenderungen-3.pdf“)."""
    return bool(_AMENDMENT_RE.search(_fold(f"{row.get('title') or ''} {row.get('url') or ''}")))


def _named_year(row):
    """Jahr im Titel oder Dateinamen — anders als `published` eine Fassungsangabe."""
    return doc_year({"title": row.get("title"), "url": row.get("url")})


def _newer(row, old):
    """True: `row` ist die aktuellere Fassung als `old`.

    Mit Jahr gegen älteres Jahr gewinnt das neuere. Ohne Jahr gegen eine
    datierte Fassung gewinnt die undatierte — das ist meist die aktuelle
    Übersichtsseite, die datierte das Archiv („205-003_2014.pdf“).
    Davor: Das Regelwerk schlägt sein Änderungsblatt („Dritte Änderung ASR
    A2.2“ verdrängte den Volltext, Nachtest 2026-12-23), und der Volltext die
    kurze Übersichtsseite, sofern er nicht als ältere Fassung datiert ist.
    """
    new_a, old_a = _is_amendment(row), _is_amendment(old)
    if new_a != old_a:
        return old_a
    new_t, old_t = len(str(row.get("_text") or "")), len(str(old.get("_text") or ""))
    if max(new_t, old_t) >= 5000:
        if new_t > 3 * old_t and not _named_year(row):
            return True
        if old_t > 3 * new_t and not _named_year(old):
            return False
    new_y, old_y = doc_year(row), doc_year(old)
    if new_y and old_y:
        return new_y > old_y
    return bool(old_y and not new_y)


# Alltagsfrage → Regelwerk, das sie beantwortet. Nur Einträge, deren Fundstelle
# geprüft ist: ASR A2.2 Nr. 7.4.2 regelt die Wartungsfrist für Feuerlöscher und
# wann der Hersteller sie verlängert (gelesen am 2026-12-23, baua.de).
_TOPIC_RULES = (
    (re.compile(r"feuerlosch(?=.*(?:pruf|wart|instandhalt|frist|intervall))|"
                r"(?:pruf|wart|instandhalt|frist|intervall).*feuerlosch"),
     "ASR A2.2 Instandhaltung Fristen Hersteller"),
)


def focus_query(query):
    """Frage plus zuständiges Regelwerk, wenn sie keines nennt — sonst unverändert."""
    q = str(query or "").strip()
    if regulation_id(q) or "§" in q:
        return q
    low = _fold(q)
    for pattern, extra in _TOPIC_RULES:
        if pattern.search(low):
            return f"{q} {extra}"
    return q


# Regelwerk → Primärdomain für die gezielte Zusatzsuche (V1).
def primary_domains_for(query):
    """Hosts, auf denen die in der Frage genannten Regelwerke amtlich stehen."""
    q = str(query or "")
    low = _fold(q)
    hosts = []

    def add(h):
        if h not in hosts:
            hosts.append(h)

    if re.search(r"\b(asr|trgs|trbs|trba|amr|trlv)\b", low):
        add("baua.de")
    if re.search(r"\b(dguv|bgv|bgr|bgi)\b", low):
        add("dguv.de")
    if "§" in q or re.search(
        r"\b(arbschg|asig|gefstoffv|betrsichv|arbstattv|arbstättv|chemg|bimschg|"
        r"krwg|whg|sgb|jarbschg|muschg|arbzg|baustellv|lasthandhabv|pskv|"
        r"lärmvibrationsarbschv|larmvibrationsarbschv|ostrv)\b", low
    ):
        add("gesetze-im-internet.de")
    return hosts



def _dguv(path):
    p = (path or "").lower()
    if "regel" in p or "information" in p or "publikation" in p:
        return {"stufe": 3, "rolle": "erlaeuterung"}
    return {"stufe": 4, "rolle": "uvv"}


def _match_exact(host):
    if host in _EXACT:
        return _EXACT[host]
    for known, info in _EXACT.items():
        if host.endswith("." + known):
            return info
    return None


def _host(url):
    try:
        host = (urllib.parse.urlparse(str(url or "")).hostname or "").lower()
    except Exception:
        return ""
    if host.startswith("www."):
        host = host[4:]
    return host


def _path(url):
    try:
        return urllib.parse.urlparse(str(url or "")).path or ""
    except Exception:
        return ""
