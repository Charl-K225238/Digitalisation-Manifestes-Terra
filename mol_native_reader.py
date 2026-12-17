"""
Lecteur de l'impression MOL native « Cargo Manifest (one BL per page) »
(MITSUI O.S.K. LINES, ex. EMERALD ACE 0114A, 12/2026) -> mêmes enregistrements
que read_alis_records(), pour réutiliser _mol_rows() et le pré-masque IPAKI.

Gabarit (positions fixes, page A4 paysage) :
  x < 80        n° B/L (« MOLU » puis le n° sur la ligne suivante)
  80 .. ~265    étiquettes BN/FD/SH/CO/NF/MN/RC/DL/BK/IS/RM + texte des parties,
                « T/S AT DURBAN EX KOBE BY … » (transbordement)
  ~265 .. ~416  Description of Goods (quantités, modèles, VIN…)
  >= ~416       W / M (poids, volume)
Bornes relues sur chaque page (« Nos. », « W...Weight »), valeurs ci-dessus
en secours.

Pièges vus sur le manifeste réel :
  - le n° de booking (BN) est partagé par plusieurs B/L : jamais une clé ;
  - un B/L peut courir sur plusieurs pages (« * Continued from prev. page * ») ;
  - la quantité de l'en-tête manque parfois : la ligne « n **TOTAL** W … / M … »
    de fin de B/L fait foi ; le « GRAND TOTAL » final sert au contrôle seulement ;
  - VIN avec la lettre O à la place d'un 0 : corrigé, signalé ;
  - poids / volume écrits par VIN (tableaux Hyundai Glovis, Toyota LC79).
"""
from __future__ import annotations

import re

import pdfplumber

import flux_rules
import vehicle_models as vm

VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
LABEL_RE = re.compile(r"^(BN|FD|SH|FW|CO|NF|AN|MN|RC|DL|BK|IS|RM):\s*(.*)$")
TS_RE = re.compile(r"^T/S\s+AT\s+(\S+)\s+EX\s+(.+?)(?:\s+BY\b.*)?$")
TOTAL_RE = re.compile(r"(\d+)\s+\*\*TOTAL\*\*")
HDR_QTY_RE = re.compile(r"(\d+)\s+(UNIT|PACKAGE)")
NUM_RE = re.compile(r"([\d][\d,]*\.?\d*)\s*$")
VESSEL_RE = re.compile(r"Vessel\s*:\s*\S+\s+(.+?)\s+Voyage\s*:\s*(\S+)")  # Vessel : JA7 EMERALD ACE Voyage : 0114A
POL_RE = re.compile(r"Port of Loading\s*:\s*(.+?)\s*/")
# Adresse : fin du nom d'une partie
ADDR_RE = re.compile(r"^\d|\bB\.?P\.?\b|\bRUE\b|\bTEL\b|EMAIL|@|\bLOT\b|\bIMM\b|BOULEVARD|FLOOR|TOWER|"
                     r"STREET|CONTACT|ROAD|ON BEHALF|\bATTN\b|/\s*RCI|\bCASIER\b", re.I)
# Mots jamais modèles (relevés sur le manifeste : « MARUTI SUZUKI INDIA'S INVOICE »…)
PARASITES = {"INDIA'S", "INDIA", "HS", "TSUSHO", "GLOVIS", "LIMITED", "LTD", "CHASSIS", "CHASIS",
             "INVOICE", "MOTOR", "CORPORATION", "SERIERS", "BRAND", "VEHICLE", "VEHICLES", "UNIT",
             "UNITS", "NO", "AS", "PER", "CO"}
COLIS_RE = re.compile(r"^1\s+(STEEL PALLET|PALLET|SKID|CASE|BARE|BOX|CARTON|CRATE)\b[-\s]*(.*)$", re.I)
SUZUKI_CODE_RE = re.compile(r"^(\d+)\s+([A-Z0-9]{7})[A-Z0-9]{8}\b(?:\s+(?:MT|AT))?(.*)$")
X_GROUP_RE = re.compile(r"^(\d+)\s+X\s+(?:(\d{4})\s+)?([A-Za-z].+?)(?:\s*#.*)?$")
USED_RE = re.compile(r"\bUSED\b|\bREFURNISHED\b|\bREFURBISHED\b", re.I)
NEUF_RE = re.compile(r"\bBRAND\s+NEW\b|\bNEW\s+(?:VEHICLES?|UNITS?)\b", re.I)
YEAR_RE = re.compile(r"(?:YEAR\s+OF\s+MANUFACTUR\w*|MODEL\s*/\s*AGE)\s*:?\s*(?:\d{1,2}/)?(\d{4})", re.I)
TRANSIT_RE = re.compile(r"IN\s+TRANSIT\s+TO\s+(?:FINAL\s+DESTINATION\s+)?([A-Z][A-Z ]{2,25})", re.I)


# ---------------------------------------------------------------------------
# Lecture page par page -> lignes (c0, gauche, description, poids/volume)
# ---------------------------------------------------------------------------
def _grouper(words):
    """Mots -> lignes : même ligne tant que l'écart vertical avec le mot précédent est faible."""
    lines, cur, last = [], [], None
    for w in sorted(words, key=lambda w: w["top"]):
        if last is not None and w["top"] - last > 3:
            lines.append(cur)
            cur = []
        cur.append(w)
        last = w["top"]
    if cur:
        lines.append(cur)
    return lines


def _page_lines(page):
    words = page.extract_words()
    hdr = [w for w in words if w["text"] == "Description"]
    nos = [w for w in words if w["text"] == "Nos."]
    wgt = [w for w in words if w["text"].startswith("W...Weight")]
    if not hdr or not nos:
        return None, []                     # page de paramètres (page 1)
    y_hdr = hdr[0]["top"] + 6
    x_desc = nos[0]["x0"] - 26
    x_wm = (wgt[0]["x0"] - 24) if wgt else 416
    head = "\n".join(" ".join(w["text"] for w in sorted(ln, key=lambda w: w["x0"]))
                     for ln in _grouper(w for w in words if w["top"] < y_hdr))
    lines = _grouper(w for w in words if w["top"] >= y_hdr)
    out = []
    for ln in lines:
        ln.sort(key=lambda w: w["x0"])
        zone = lambda a, b: " ".join(w["text"] for w in ln if a <= w["x0"] < b).strip()  # noqa: E731
        out.append((zone(0, 80), zone(80, x_desc), zone(x_desc, x_wm), zone(x_wm, 10_000),
                    " ".join(w["text"] for w in ln)))
    return head, out


def _num(txt):
    m = NUM_RE.search(txt or "")
    if not m:
        return None
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return None


def read_native_records(stream, progress_cb=None):
    """-> (records, navire, voyage, ctrl) ; ctrl = GRAND TOTAL {qty, weight, volume}."""
    navire = voyage = pol = ""
    records, cur = [], None
    ctrl = {}
    wait_bl = wait_vol = wait_gvol = False
    vol_rec = None
    state = None
    with pdfplumber.open(stream) as pdf:
        total = len(pdf.pages)
        for pno, page in enumerate(pdf.pages, 1):
            head, lines = _page_lines(page)
            page.flush_cache()
            if progress_cb:
                progress_cb(pno, total)
            if head is None:
                continue
            vm_ = VESSEL_RE.search(head)
            if vm_:
                navire, voyage = vm_.group(1).strip(), vm_.group(2).strip()
            pm = POL_RE.search(head)
            if pm:
                pol = pm.group(1).strip()
            for c0, left, desc, wm, full in lines:
                mv = re.fullmatch(r"M\s+([\d.,]+)", f"{desc} {wm}".strip())   # ligne volume « M 219.849 »
                mv = float(mv.group(1).replace(",", "")) if mv else None
                if "Continued from prev" in full:
                    continue
                if "GRAND TOTAL" in full:
                    t = TOTAL_RE.search(full)
                    ctrl = {"qty": int(t.group(1)) if t else None, "weight": _num(full)}
                    cur, wait_gvol = None, True
                    continue
                if wait_gvol and mv is not None:
                    ctrl["volume"] = mv
                    wait_gvol = False
                    continue
                if wait_vol and mv is not None and not (c0 or left):
                    vol_rec["volume"] = mv
                    wait_vol = False
                    continue
                if left.startswith("BN:") and c0:
                    wait_vol = False
                    q = HDR_QTY_RE.search(desc)
                    cur = {"bl": "", "bn": left[3:].strip(), "pol": pol, "pod": "ABIDJAN", "pld": "",
                           "qty_declared": None, "_qty_entete": int(q.group(1)) if q else None,
                           "type_declared": "PACKAGES" if q and q.group(2) == "PACKAGE" else "VEHICLES",
                           "weight": None, "volume": None, "chassis": [], "desc_lines": [],
                           "parties": {"SH": [], "CO": [], "NO": [], "MN": []}, "_ts": "",
                           "_closed": False}
                    records.append(cur)
                    wait_bl, state = True, None
                    continue
                if cur is None:
                    continue
                if wait_bl and c0:
                    cur["bl"] = c0.split()[0]
                    wait_bl = False
                    c0 = ""
                    if wm.startswith("M") or desc.endswith(" M"):
                        cur["_vol_entete"] = _num(wm)     # secours si la ligne M du total manque
                t = TOTAL_RE.search(full)
                if t and not cur["_closed"]:
                    cur["qty_declared"] = int(t.group(1))
                    cur["weight"] = _num(full)
                    cur["_closed"], wait_vol, vol_rec = True, True, cur
                    continue
                if cur["_closed"]:
                    continue
                if left:
                    lm = LABEL_RE.match(left)
                    tm = TS_RE.match(left)
                    if lm:
                        state, txt = lm.group(1), lm.group(2).strip()
                    elif tm:
                        state, txt = "TS", ""
                        cur["_ts"] = tm.group(2).strip()
                    else:
                        txt = left
                    if not lm and state is None and txt:
                        state = "SH"                 # expéditeur écrit avant l'étiquette SH:
                    key = {"NF": "NO"}.get(state, state)
                    if txt and key in ("SH", "CO", "NO", "MN"):
                        cur["parties"][key].append(txt)
                    if txt and state == "DL" and not cur["pld"]:
                        cur["pld"] = txt
                if desc:
                    cur["desc_lines"].append(desc)
    for r in records:
        if r["volume"] is None:
            r["volume"] = r.get("_vol_entete")
        _finaliser(r)
    _modeles_manifeste(records)
    return records, navire, voyage, ctrl


# ---------------------------------------------------------------------------
# Par B/L : parties, châssis, poids par VIN, état, année, destination
# ---------------------------------------------------------------------------
def _nom_partie(lines):
    """Nom sur plusieurs lignes, arrêté à l'adresse ; « … (ABC) » -> ABC."""
    out = []
    for i, l in enumerate(lines[:5]):
        m = ADDR_RE.search(l)
        if m and i:
            head = l[:m.start()].strip(" ,")
            if head and not re.match(r"^\d", l):
                out.append(head)
            break
        if m and not i and m.start() == 0:
            break
        out.append(l.strip(" ,"))
    nom = re.sub(r"\s+", " ", " ".join(out)).strip(" ,.")
    sigle = re.search(r"\(([A-Z]{3,})\)", nom)
    if sigle and not re.match(r"TO\s+(THE\s+)?ORDER", nom, re.I):
        return sigle.group(1)
    return nom


def _vin(tok, prev_line):
    tok = tok.strip(":.,;()")
    if VIN_RE.match(tok) and re.search(r"[A-Z]", tok) and re.search(r"\d", tok):
        return tok, ""
    # Lettre O tapée à la place de 0, après une étiquette châssis / VIN
    if (len(tok) == 17 and "O" in tok and re.search(r"CHAS|VIN", prev_line, re.I)
            and VIN_RE.match(tok.replace("O", "0")) and len(re.findall(r"\d", tok)) >= 4):
        return tok.replace("O", "0"), f"VIN corrige ({tok} -> lettre O remplacee par 0) - a verifier"
    return None, ""


def _finaliser(r):
    nat = {"obs_by_ch": {}, "wv": {}}
    prev, last_vin, wait_w = "", None, False
    for d in r["desc_lines"]:
        toks = d.split()
        found = None
        for t in toks:
            v, obs = _vin(t, prev)
            if v:
                found = v
                if v not in r["chassis"]:
                    r["chassis"].append(v)
                if obs:
                    nat["obs_by_ch"][v] = obs
        if found:
            last_vin, wait_w = found, False
            m = re.match(r"^\S+\s+1\s+(\d+\.\d{3})$", d)          # Glovis : « VIN 1 14.370 »
            if m:
                nat["wv"][found] = [None, float(m.group(1))]
                wait_w = True
        elif last_vin and wait_w and re.fullmatch(r"\d{1,3}(?:,\d{3})*", d):   # « 1,693 »
            nat["wv"][last_vin][0] = float(d.replace(",", ""))
            wait_w = False
        elif last_vin:
            m = re.fullmatch(r"(\d{1,3}(?: \d{3})*,\d{2})\s+(\d+,\d{3})", d)   # LC79 « 2 530,00 18,469 »
            if m:
                nat["wv"][last_vin] = [float(m.group(1).replace(" ", "").replace(",", ".")),
                                       float(m.group(2).replace(",", "."))]
        prev = d
    nat["wv"] = {k: tuple(v) for k, v in nat["wv"].items() if None not in v}
    if r["chassis"] and len(nat["wv"]) != len(r["chassis"]):
        nat["wv"] = {}
    texte = " ".join(r["desc_lines"])
    parties = r["parties"]
    r["parties"] = {k: [_nom_partie(parties.get(k, []))] if parties.get(k) else []
                    for k in ("SH", "CO", "NO")}
    r["_mn"] = " ".join(parties.get("MN", []))
    tr = TRANSIT_RE.search(texte)
    if tr and flux_rules.hinterland_country(tr.group(1).strip()):
        r["pld"] = flux_rules.hinterland_country(tr.group(1).strip()).upper()
    if USED_RE.search(texte):
        nat["etat"] = "Usager"
    elif NEUF_RE.search(texte):
        nat["etat"] = "Neuf"
    else:
        nat["etat"] = ""
    ym = YEAR_RE.search(texte)
    xg = [m for m in map(X_GROUP_RE.match, r["desc_lines"]) if m]
    nat["annee"] = int(ym.group(1)) if ym else (int(xg[0].group(2)) if xg and xg[0].group(2) else None)
    nat["obs"] = f"T/S Durban ex {r['_ts']}" if r["_ts"] else ""
    if r["type_declared"].startswith("PACK"):
        nat["colis"] = [" ".join(x for x in m.groups() if x).strip(" -")
                        for m in map(COLIS_RE.match, r["desc_lines"]) if m]
    r["_nat"] = nat


# ---------------------------------------------------------------------------
# Marque et modèles
# ---------------------------------------------------------------------------
def _nom_suzuki(txt):
    w = [x for x in re.split(r"\s+", txt.strip()) if x]
    if w and w[0] == "NEW":
        w = w[1:]
    if not w:
        return ""
    return "SUPER CARRY" if w[0] == "SUPER" else w[0]


def _codes_suzuki(records):
    """Code modèle Suzuki (7 car.) -> nom, appris des B/L qui l'écrivent
    (« 4 AWA3C2B00016800 - SUZUKI » / « NEW ALTO »)."""
    noms = {}
    for r in records:
        dl = r["desc_lines"]
        for i, d in enumerate(dl):
            m = SUZUKI_CODE_RE.match(d)
            if m and "SUZUKI" in m.group(3):
                reste = m.group(3).split("SUZUKI", 1)[1]
                nom = _nom_suzuki(reste) or (_nom_suzuki(dl[i + 1]) if i + 1 < len(dl) else "")
                if nom:
                    noms.setdefault(m.group(2), nom)
    return noms


def _groupes(r, noms):
    """[(qté, modèle, détail)] écrits dans la description."""
    g = {}
    for d in r["desc_lines"]:
        m = SUZUKI_CODE_RE.match(d)
        if m:
            code = m.group(2)
            g.setdefault(code, [0, noms.get(code, code), code])
            g[code][0] += int(m.group(1))
            continue
        m = X_GROUP_RE.match(d)
        if m:
            nom = re.sub(r"\s+", " ", m.group(3)).upper().strip()
            g.setdefault(nom, [0, nom, nom])
            g[nom][0] += int(m.group(1))
            continue
        m = re.match(r"^(\d+)\s+([A-Z]{3,}(?:\s+[A-Z]{3,})*)\b", d)
        if m and not re.search(r"VEHICLE|UNIT|PACKAGE|TOTAL|SUZUKI|TOYOTA|MAZDA|MARUTI|CASE|SKID|PALLET|BARE",
                               d, re.I) and int(m.group(1)) <= (r["qty_declared"] or 0):
            nom = m.group(2)
            cle = f"{nom}#{len(g)}"
            g[cle] = [int(m.group(1)), nom, d.split(None, 1)[1].strip()]
    return list(g.values())


def _modeles_glovis(r):
    """Tableau Hyundai Glovis : ligne modèle (« NX4 EV - NEW TUCSON ») puis ses VIN.
    Le modèle vaut pour les VIN de même préfixe que le 1er qui le suit."""
    par_ch, modele, prefixe = {}, None, None
    for d in r["desc_lines"]:
        tok = d.split()[0] if d.split() else ""
        if VIN_RE.match(tok):
            if modele and prefixe is None:
                prefixe = tok[:8]
            par_ch[tok] = modele if modele and tok[:8] == prefixe else ""
            continue
        if re.search(r"\d", d) and " " not in d:
            continue
        if re.search(r"LTD|CO\.|TOTAL|ORIGINAL|CBM|NO\. Units|^\(|Cargo|consignee|Glovis|issued|by Hyundai",
                     d, re.I) or re.fullmatch(r"[\d,. ]+", d) or re.match(r"^HDGL", d):
            continue
        txt = d.split(" - ", 1)
        nom = re.sub(r"\(.*?\)", "", txt[-1]).upper().split()
        nom = [w for w in nom if w != "NEW"]
        if nom:
            ev = " EV" if len(txt) > 1 and re.search(r"\bEV\b", txt[0]) else ""
            modele, prefixe = " ".join(nom) + ev, None
    return par_ch


def _modeles_manifeste(records):
    import mol_manifest_parser as M
    noms = _codes_suzuki(records)
    for r in records:
        nat = r["_nat"]
        texte = " ".join(r["desc_lines"])
        sh = (r["parties"].get("SH") or [""])[0]
        nat["marque"] = vm.find_brand(texte + " " + r["_mn"], sh, r["chassis"])
        modele, par_ch, obs = "", {}, ""
        if "GLOVIS" in sh.upper() or "ORIGINAL BL / MODEL / VIN" in texte:
            par_ch = _modeles_glovis(r)
            vus = {m for m in par_ch.values() if m}
            modele = vus.pop() if len(vus) == 1 else ""
            for ch, m in par_ch.items():
                if not m:
                    nat["obs_by_ch"][ch] = "modele absent du manifeste - a completer"
        else:
            groupes = _groupes(r, noms)
            if groupes:
                noms_g = {g[1] for g in groupes}
                if len(noms_g) == 1:
                    modele = noms_g.pop()
                    if len(groupes) > 1 and len({g[2] for g in groupes}) > 1:
                        obs = "versions : " + " / ".join(f"{g[0]} {g[2]}" for g in groupes)
                elif r["chassis"]:
                    par_nom = {}
                    for g in groupes:                    # 1 DZIRE + 1 DZIRE + 3 ERTIGA -> 2 / 3
                        par_nom[g[1]] = par_nom.get(g[1], 0) + g[0]
                    pm, _o = vm.assign_models(r["chassis"], [(q, n) for n, q in par_nom.items()])
                    if all(pm.values()):
                        par_ch = pm
                    else:
                        obs = "plusieurs modeles non separables par VIN : " + " / ".join(
                            f"{g[0]} {g[1]}" for g in groupes)
                        par_ch = {c: "" for c in r["chassis"]}
                else:
                    total = sum(g[0] for g in groupes)
                    if total == r["qty_declared"]:
                        nat["modeles_sans_ch"] = [g[1] for g in groupes for _ in range(g[0])]
            if not modele and not par_ch and not nat.get("modeles_sans_ch"):
                # « MODEL D275A-5R » (Marks & Nos) ; jamais le modèle d'un compresseur monté sur le camion
                lm = re.search(r"\bMODEL\s+([A-Z0-9][A-Z0-9\-]*\d[A-Z0-9\-]*)",
                               r["_mn"] + " " + re.sub(r"COMPRESSOR\s+MODEL", "", texte, flags=re.I))
                _m, cand = M._extract_brand_model(texte)
                pres = bool(cand) and bool(re.search(
                    rf"{re.escape(_m.upper())}\W+(?:\S+\W+){{0,2}}{re.escape(cand.upper())}", texte.upper()))
                if cand and pres and cand.upper() not in PARASITES and re.search(r"\d", cand):
                    modele = cand.upper()
                elif lm:
                    modele = lm.group(1)
        nat["modele"] = modele
        nat["model_by_ch"] = par_ch
        nat["obs_models"] = obs


# ---------------------------------------------------------------------------
# Contrôles (avertissements affichés à l'agent)
# ---------------------------------------------------------------------------
def controle_totaux(df, records, ctrl) -> list[str]:
    w = []
    sans_total = [r["bl"] for r in records if r["weight"] is None]
    if sans_total:
        w.append(f"B/L sans ligne **TOTAL** (poids non lu) : {', '.join(sans_total)}.")
    q = sum(r["qty_declared"] or 0 for r in records)
    p = sum(r["weight"] or 0 for r in records)
    v = sum(r["volume"] or 0 for r in records)
    if ctrl.get("qty") is not None and (q != ctrl["qty"] or abs(p - (ctrl.get("weight") or 0)) > 1
                                        or abs(v - (ctrl.get("volume") or 0)) > 0.01):
        w.append(f"Écart avec le GRAND TOTAL du manifeste : lu {q} unités / {p:,.0f} kg / {v:,.3f} m³, "
                 f"imprimé {ctrl['qty']} / {ctrl.get('weight') or 0:,.0f} / {ctrl.get('volume') or 0:,.3f}.")
    for r in records:
        if r["_qty_entete"] and r["qty_declared"] and r["_qty_entete"] != r["qty_declared"]:
            w.append(f"B/L {r['bl']} : {r['_qty_entete']} unités en en-tête, {r['qty_declared']} au total.")
    if len(df) and "CHÂSSIS" in df.columns:
        ch = df.loc[df["CHÂSSIS"].astype(str) != "", "CHÂSSIS"]
        dup = sorted(set(ch[ch.duplicated()]))
        if dup:
            w.append(f"Châssis en double : {', '.join(dup[:10])}.")
    return w
