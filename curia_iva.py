#!/usr/bin/env python3
"""
Feed RSS della giurisprudenza IVA della Corte di giustizia UE (InfoCuria).

Ogni esecuzione:
  1. interroga il servizio di ricerca di InfoCuria (lo stesso usato dal sito)
     con i filtri: Corte di giustizia + materia "Imposta sul valore aggiunto",
     ordinati per data del documento, piu' recenti per primi;
  2. aggiunge all'archivio docs/curia-stato.json i documenti non ancora visti
     (sentenze, conclusioni degli Avvocati generali, ordinanze, decisioni);
  3. scrive il feed docs/curia-iva.xml.

Dipendenze: requests
"""

import json
import sys
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from xml.sax.saxutils import escape

import requests

API = "https://infocuriaws.curia.europa.eu/elastic-connector/search"
OUT = Path(__file__).resolve().parent / "docs"
STATO = OUT / "curia-stato.json"
FEED = OUT / "curia-iva.xml"
QUANTI = 60          # documenti piu' recenti letti a ogni controllo
MAX_VOCI = 200       # voci tenute nel feed

# Materie: solo IVA. Per tutta la fiscalita' usare
#   MATERIE = (["FISC", "FISC.TVA"], ["FISC", "FISC_FISC.TVA"])
MATERIE = (["FISC.TVA"], ["FISC_FISC.TVA"])

TIPI = {
    "ARRET": "Sentenza",
    "CONCL": "Conclusioni dell'Avvocato generale",
    "DECISION": "Decisione di riesame",
    "AVIS": "Parere",
    "PRISE": "Presa di posizione dell'Avvocato generale",
}

HEADERS = {
    "Accept": "application/json",
    "Content-Type": "application/json; charset=utf-8",
    "Origin": "https://infocuria.curia.europa.eu",
    "Referer": "https://infocuria.curia.europa.eu/",
    "User-Agent": "Mozilla/5.0 (feed personale giurisprudenza IVA; NetNewsWire)",
}


def richiesta(quanti: int) -> dict:
    valori, gerarchia = MATERIE
    return {
        "searchTerm": "",
        "multiSearchTerms": [],
        "sortTermList": [{"sortDirection": "DESC", "sortTerm": "DOC_DATE",
                          "sortSourceTab": "jurisprudence"}],
        "pagination": {"pageNumber": 0, "pageSize": quanti, "from": 0, "to": quanti},
        "language": "IT",
        "tabName": "jurisprudence",
        "isAllTabsRequest": False,
        "ecli": "", "publishedId": "", "usualName": "", "logicDocId": "",
        "repJurExpand": True,
        "filtersValue": [
            {"field": "affairJurisdiction", "values": ["C"],
             "valuesWithFullHierarchy": ["C"]},
            {"field": "matCode", "values": valori,
             "valuesWithFullHierarchy": gerarchia},
        ],
        "advancedFiltersValue": [],
        "isSearchExact": True,
        "searchSources": ["document", "metadata"],
    }


# ------------------------------------------------------------------ lettura
def nome_causa(hit: dict) -> str:
    try:
        proc = hit["innerHits"]["procedure"]["searchHits"][0]["content"]
    except (KeyError, IndexError, TypeError):
        return ""
    nomi = proc.get("usualNameML") or []
    for lingua in ("it", "fr", "en"):
        for voce in nomi:
            if isinstance(voce, dict) and voce.get(lingua):
                return " ".join(voce[lingua].split())
    return ""


def stato_causa(hit: dict) -> str:
    try:
        codice = hit["innerHits"]["procedure"]["searchHits"][0]["content"].get("affairStateCode", "")
    except (KeyError, IndexError, TypeError):
        return ""
    return {"ENC": "Causa pendente", "CLOTPUB": "Causa conclusa"}.get(codice, "")


def tipo_documento(c: dict) -> str:
    codice = c.get("docTypeCode", "")
    if codice in TIPI:
        return TIPI[codice]
    if codice.startswith("ORD"):
        return "Ordinanza"
    return c.get("docType", "Documento")


def converti(hit: dict) -> dict | None:
    c = hit.get("content") or {}
    if not c.get("id") or not c.get("docDate"):
        return None
    return {
        "id": c["id"],
        "data": c["docDate"],
        "tipo": tipo_documento(c),
        "causa": c.get("idPublished", ""),
        "nome": nome_causa(hit),
        "ecli": c.get("ecli", ""),
        "celex": c.get("celex", ""),
        "stato": stato_causa(hit),
        "norme_naz": " ".join((c.get("dispNatVisRef") or "").split()),
        "raccolta": "recueil" in c,
    }


# ------------------------------------------------------------------ archivio
def carica_stato() -> dict:
    if STATO.exists():
        return json.loads(STATO.read_text(encoding="utf-8"))
    return {"documenti": {}}


def aggiorna(stato: dict, hits: list, adesso: str) -> int:
    nuovi = 0
    for hit in hits:
        d = converti(hit)
        if d is None:
            continue
        vecchio = stato["documenti"].get(d["id"])
        d["visto"] = vecchio["visto"] if vecchio else adesso
        if vecchio is None:
            nuovi += 1
        stato["documenti"][d["id"]] = d
    return nuovi


# ------------------------------------------------------------------ RSS
def data_rss(iso: str) -> str:
    y, m, g = map(int, iso[:10].split("-"))
    return format_datetime(datetime(y, m, g, 12, 0, tzinfo=timezone.utc))


def data_it(iso: str) -> str:
    y, m, g = iso[:10].split("-")
    return f"{g}/{m}/{y}"


def link_eurlex(d: dict) -> str:
    if d["celex"]:
        return f"https://eur-lex.europa.eu/legal-content/IT/TXT/?uri=CELEX:{d['celex']}"
    if d["ecli"]:
        return f"https://eur-lex.europa.eu/legal-content/IT/TXT/?uri=ecli:{d['ecli']}"
    return "https://infocuria.curia.europa.eu/"


def link_curia(d: dict) -> str:
    numero = d["causa"].split()[0] if d["causa"] else ""
    return f"https://curia.europa.eu/juris/liste.jsf?num={numero}&language=it"


def scrivi_feed(stato: dict):
    documenti = sorted(stato["documenti"].values(),
                       key=lambda d: (d["data"], d["visto"], d["id"]), reverse=True)[:MAX_VOCI]
    voci = []
    for d in documenti:
        nome = f" – {d['nome']}" if d["nome"] else ""
        titolo = f"{d['tipo']} {d['causa']}{nome} ({data_it(d['data'])})"
        righe = [f"<p><b>{escape(d['tipo'])}</b> del {data_it(d['data'])}</p>",
                 f"<p>Causa <b>{escape(d['causa'])}</b>{escape(nome)}</p>"]
        if d["ecli"]:
            righe.append(f"<p>{escape(d['ecli'])}</p>")
        if d["stato"]:
            righe.append(f"<p>{escape(d['stato'])}</p>")
        if d["norme_naz"]:
            righe.append(f"<p>Normativa nazionale richiamata: {escape(d['norme_naz'])}</p>")
        righe.append(
            f'<p><a href="{link_eurlex(d)}">Testo su EUR-Lex</a> · '
            f'<a href="{link_curia(d)}">Scheda della causa su curia.europa.eu</a></p>'
            "<p><i>La versione italiana può essere pubblicata alcuni giorni dopo "
            "quella nella lingua processuale.</i></p>"
        )
        voci.append(
            "<item>\n"
            f"<title>{escape(titolo)}</title>\n"
            f"<link>{escape(link_eurlex(d))}</link>\n"
            f'<guid isPermaLink="false">{escape(d["id"])}</guid>\n'
            f"<pubDate>{data_rss(d['data'])}</pubDate>\n"
            f"<description>{escape(''.join(righe))}</description>\n"
            "</item>\n"
        )

    ultimo = max((d["visto"] for d in stato["documenti"].values()), default="")
    try:
        build = format_datetime(datetime.fromisoformat(ultimo))
    except ValueError:
        build = format_datetime(datetime.now(timezone.utc))

    FEED.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0">\n<channel>\n'
        "<title>Corte di giustizia UE – IVA</title>\n"
        "<link>https://infocuria.curia.europa.eu/tabs/jurisprudence?lang=it&amp;sort=DOC_DATE-DESC&amp;matiere=FISC.TVA&amp;juridiction=C</link>\n"
        "<description>Sentenze, conclusioni degli Avvocati generali e ordinanze della Corte di giustizia in materia di IVA</description>\n"
        "<language>it-it</language>\n"
        f"<lastBuildDate>{build}</lastBuildDate>\n<ttl>360</ttl>\n"
        + "".join(voci)
        + "</channel>\n</rss>\n",
        encoding="utf-8",
    )


# ------------------------------------------------------------------ main
def main():
    OUT.mkdir(exist_ok=True)
    try:
        r = requests.post(API, json=richiesta(QUANTI), headers=HEADERS, timeout=90)
        r.raise_for_status()
        hits = r.json().get("searchHits", [])
    except Exception as e:
        sys.exit(f"ERRORE nel leggere InfoCuria: {e}")
    if not hits:
        sys.exit("InfoCuria non ha restituito documenti: il feed non viene modificato.")

    stato = carica_stato()
    adesso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    nuovi = aggiorna(stato, hits, adesso)
    STATO.write_text(json.dumps(stato, ensure_ascii=False, indent=1), encoding="utf-8")
    scrivi_feed(stato)
    print(f"InfoCuria: {len(hits)} documenti letti, {nuovi} nuovi.")


if __name__ == "__main__":
    main()
