"""
Parseur manifest MOL / MITSUI OSK LINES (format "ALIS ABIDJAN PROD CARGO
MANIFESTE") -> DataFrame au format pré-masque IPAKI (mêmes colonnes que
crane_manifest_parser.py, pour réutiliser generate_premasque_excel() tel quel).

Structure source : texte à colonnes pipe ("!"), comme PBREPORT Grimaldi mais
avec une sémantique de colonnes différente :
  col0 = N° B/L | col1 = SH/CO/NO (shipper/consignee/notify)
  col2 = Marks and Numbers (quasi toujours vide)
  col3 = Description of Goods | col4 = Gr Weight (Kg) | col5 = Measurement (m3)

4 sous-formats d'identification des unités observés dans un même manifeste
réel (voyage 0165A, EUPHONY ACE, 09/2026) :
  1. Label "CHASSIS NO:" / "CHASSIS NUMBER:" / "TRUCK CHASSIS NUMBER:" puis
     liste de VIN, une par ligne (majorité des B/L véhicules standards)
  2. Header "CHASSIS# ENGINE/MOTOR#" sans ":" puis paires VIN/moteur en
     alternance stricte, sans label par unité (Suzuki/Maruti)
  3. Tableau numéroté "S.NO. MACHINE NO. PIN NO." / "ENGINE NO." — ligne
     "<n> <machine_no> <pin_no>" puis ligne "<engine_no>" (Komatsu, engins)
  4. Listes séparées par label (PIN NUMBER: / UNIT SERIAL NUMBER /
     CHASSIS NUMBER: / ENGINE SERIAL NUMBER) — se ramène au cas 1 en ne
     retenant que le bloc CHASSIS NUMBER:, les autres identifiants
     (PIN/serial/engine) sont redondants pour notre usage (traçabilité
     châssis) et volontairement ignorés.
"""
from __future__ import annotations

import io
import re
import pdfplumber
import pandas as pd

import flux_rules
import vehicle_models as vm


def _as_stream(pdf_bytes_or_path):
    """Accepte indifféremment un chemin (str), des bytes bruts (ex.
    uploaded_file.getvalue() côté Streamlit) ou un objet déjà file-like —
    même souplesse d'appel que parse_crane_manifest(file_bytes, filename)."""
    if isinstance(pdf_bytes_or_path, (bytes, bytearray)):
        return io.BytesIO(pdf_bytes_or_path)
    return pdf_bytes_or_path

# ---------------------------------------------------------------------------
FORMAT_MARKERS = ("MITSUI OSK LINES", "MOL (CAR CARRIER)")
NATIVE_MARKERS = ("MITSUI O.S.K. LINES", "CARGO MANIFEST (ONE BL PER PAGE)")
# Même gabarit "ALIS ABIDJAN PROD CARGO MANIFESTE" imprimé pour d'autres
# armateurs (ex. NYK / NIPPON YUSEN, navire NEPTUNE LEADER v.154) : colonnes
# pipe identiques, seul le transporteur change. Un gabarit est reconnu s'il
# porte l'en-tête ALIS + un des transporteurs connus ci-dessous.
ALIS_HEADER = "ALIS ABIDJAN PROD"
CARRIER_MARKERS = ("NIPPON YUSEN", "K. LINE (CAR CARRIER)")

# Préfixe 3-6 lettres (constaté "MOLU" sur ce voyage, mais le préfixe B/L
# interne à un armateur peut varier d'un service/voyage à l'autre) + 6+
# chiffres — pas figé sur "MOLU" pour rester flexible, sans risque de faux
# positif : ce module n'est appelé qu'après confirmation is_mol_format().
# 8 : « EUKOSHIC2108159 » (ALIS Eukor) ; suffixe lettre toléré (« EUKOZACI2113897W ») :
# sans lui le B/L entier était sauté et ses lignes rattachées au B/L précédent.
BL_RE = re.compile(r'^([A-Z]{3,8}\d{6,}[A-Z]{0,2})$')
QTY_TYPE_RE = re.compile(r'^(\d+)\s+(VEHICULES?|PACKAGE)S?$', re.I)
TOTAL_BL_RE = re.compile(r'^Total\s+B/L\s*:\s*(\S+)\s*/\s*$', re.I)
TOTAL_QTY_RE = re.compile(r'^(\d+)\s+GW', re.I)
POL_RE = re.compile(r'Port of loading \.\.:\s*(.+)$', re.I)
POD_RE = re.compile(r'Port of discharge\s*:\s*(.+)$', re.I)
PLD_RE = re.compile(r'(?<!Total )Place of delivery\s*:\s*(.*)$', re.I)
VESSEL_RE = re.compile(r'^Vessel\s*:\s*\S+\s+(.+?)\s+Call date', re.I)
VOYAGE_RE = re.compile(r'Voyage\s*\.\.\.\s*:\s*(\S+)', re.I)

# Déclencheurs de sous-formats (col3). Tolère la coquille "CHASIS" (1 seul S)
# vue sur au moins 1 B/L réel (typo source, pas une variante à deviner : les
# deux graphies existent bel et bien dans ce manifeste).
_CHAS = r'CHAS{1,2}IS'
ALT_HEADER_RE = re.compile(
    rf'^{_CHAS}\s*(?:NO\.?|#)?\s*:?\s*/?\s*ENGINE\s*(?:NO\.?|#|/\s*MOTOR#?)?\s*:?$', re.I)
NUM_TABLE_HEADER_RE = re.compile(r'^S\.?\s*NO\.?\s+MACHINE\s+NO\.?\s+PIN\s+NO\.?$', re.I)
NUM_TABLE_ROW_RE = re.compile(r'^\d+\s+(\S+)\s+([A-Z0-9]{8,})$')
CHASSIS_LABEL_RE = re.compile(
    rf'^(?:TRUCK\s+)?{_CHAS}(?:\s+NO\.?|\s+NUMBER)\s*:?$|^{_CHAS}\s*NO\s*:?$', re.I)
# Non ancré en fin de ligne (pas de "$") : couvre aussi bien un label seul sur
# sa ligne ("ENGINE SERIAL NUMBER:") qu'un label suivi de sa valeur sur la
# même ligne ("ENGINE NO: JDEZ701298") — les deux cas existent dans ce
# manifeste. re.match() ancre déjà en début de ligne, donc pas de "^" requis
# en plus des motifs eux-mêmes.
STOP_LABEL_RE = re.compile(
    r'^(ENGINE\s+(NO\.?|NUMBER|SERIAL\s+NUMBER)\s*:?|HSN?\s*CODE|'
    r'MODEL\s*:|MODEL\s*/\s*AGE\s*:|YEAR\s+OF\s+MANUFACTUR\w*|'
    r'PIN\s+NUMBER\s*:?|UNIT\s+SERIAL\s+NUMBER\s*:?|S\.?\s*NO\.?\s+MACHINE)',
    re.I)
# Un vrai numéro de châssis/série contient toujours au moins un chiffre —
# exclut les mots de description purement alphabétiques ("VEHICLE-REFURNISHED")
# qui matchaient à tort le format "token" avant ce garde-fou.
TOKEN_RE = re.compile(r'^(?=.*\d)[A-Z0-9][A-Z0-9\-]{7,20}$')
# VIN standard ISO 3779 (17 car., sans I/O/Q) — utilisé en filet de sécurité
# quand aucun mode/label n'a permis de capter de châssis pour un B/L : capte
# aussi bien une liste de VIN sans label du tout (ex. Toyota) que des lignes
# "machine_no VIN" collées (ex. Komatsu) sans dépendre du bon déclenchement
# d'un mode. Ne remplace PAS le mode "labeled" (nécessaire quand le vrai
# identifiant n'est PAS un VIN 17 car., ex. n° châssis Caterpillar à 10 car.
# alors qu'un PIN NUMBER 17 car. non désiré coexiste dans le même B/L).
VIN_STRICT_RE = re.compile(r'\b([A-HJ-NPR-Z0-9]{17})\b')

YEAR_RE = re.compile(
    r'(?:YEAR\s+OF\s+MANUFACTUR\w*|MODEL\s*/\s*AGE|MODEL)\s*:?\s*(\d{4})', re.I)
HS_CODE_RE = re.compile(r'HSN?\s*CODE\.?\s*(?:NO)?\s*:\s*([\d\s]{4,12})', re.I)
ENGINE_NO_RE = re.compile(r'ENGINE\s+(?:NO\.?|NUMBER)\s*:\s*([A-Z0-9]{4,})', re.I)
NEW_RE = vm.NEW_ETAT_RE   # mot NEW écrit, hors noms propres (NEW HOLLAND, NEW YORK…)
USED_RE = re.compile(r'\bUSED\b|\bREFURBISHED\b', re.I)

_BRANDS = [
    "ASHOK LEYLAND", "MARUTI SUZUKI", "MERCEDES-BENZ", "LAND ROVER",
    "RANGE ROVER", "TOYOTA", "NISSAN", "SUZUKI", "MAZDA", "KOMATSU",
    "CATERPILLAR", "MITSUBISHI", "HONDA", "FORD", "HYUNDAI", "KIA",
    "ISUZU", "VOLVO", "SCANIA", "DAF", "IVECO", "MAN", "RENAULT",
    "PEUGEOT", "CHEVROLET", "JETOUR", "SINOTRUK", "FOTON",
    "CHANGAN", "SOUEAST",
]
_NON_MODEL = frozenset({"NEW", "USED", "UNITS", "UNIT", "OF", "VEHICLES",
                         "VEHICLE", "SUZUKI"})


# « 7 X 777 OFF HIGHWAY TRUCKS + BOX » (K LINE, B/L PACKAGE sans châssis)
ITEM_QTY_RE = re.compile(r"^(\d+)\s*X\s+(.+?)(?:\s*\+.*)?$", re.I)
VEHICLE_WORD_RE = re.compile(r"TRUCK|VEHICLE|LORRY|EXCAVATOR|LOADER|DOZER", re.I)


def _split_row(line: str):
    cols = [c.strip() for c in line.split("!")]
    if cols and cols[0] == "":
        cols = cols[1:]
    if cols and cols[-1] == "":
        cols = cols[:-1]
    return cols


def _is_separator(cols):
    if not cols:
        return True
    joined = "".join(cols).strip()
    return joined == "" or set(joined) <= {"-", "="}


class ManifestReadError(ValueError):
    """PDF illisible, corrompu, vide ou scanné (aucun texte exploitable)."""


class ManifestFormatError(ValueError):
    """PDF lisible mais qui n'est pas un manifeste ALIS MOL / NYK."""


def _first_page_text(pdf_bytes_or_path) -> str:
    """Texte de la 1re page. Lève ManifestReadError si le PDF est illisible,
    sans page, ou sans texte (scan image) — avec un message exploitable par
    l'agent (ce qu'il peut faire), jamais une trace technique."""
    try:
        with pdfplumber.open(_as_stream(pdf_bytes_or_path)) as pdf:
            if not pdf.pages:
                raise ManifestReadError(
                    "Le PDF ne contient aucune page. Rechargez le fichier d'origine.")
            text = pdf.pages[0].extract_text() or ""
    except ManifestReadError:
        raise
    except Exception as e:
        raise ManifestReadError(
            "Impossible d'ouvrir ce PDF (fichier corrompu, protégé ou incomplet). "
            "Ré-exportez-le depuis ALIS puis rechargez-le.") from e
    if not text.strip():
        raise ManifestReadError(
            "Ce PDF ne contient pas de texte exploitable (image ou scan). "
            "Chargez l'impression ALIS d'origine, pas une photo ou un scan.")
    return text


def _is_native_text(text: str) -> bool:
    """Impression MOL native « Cargo Manifest (one BL per page) » (17/12 :
    EMERALD ACE 0114A), lue par mol_native_reader."""
    up = text.upper()
    return all(m in up for m in NATIVE_MARKERS)


def _is_alis_text(text: str) -> bool:
    if _is_native_text(text):
        return True
    if all(m in text for m in FORMAT_MARKERS):
        return True
    return ALIS_HEADER in text and any(c in text for c in CARRIER_MARKERS)


def is_mol_format(pdf_bytes_or_path) -> bool:
    try:
        return _is_alis_text(_first_page_text(pdf_bytes_or_path))
    except ManifestReadError:
        # PDF illisible : pas un « mauvais format » à signaler ici, le
        # message précis est levé par parse_mol_manifest.
        return False


def _format_error_message(text: str) -> str:
    up = text.upper()
    if ALIS_HEADER in up and "EUKOR" in up:
        return ("Ce PDF est un manifeste ALIS EUKOR : utilisez l'onglet « EUKOR ».")
    if ALIS_HEADER in up:
        return ("Manifeste ALIS d'un armateur non encore pris en charge. "
                "Transmettez-le pour qu'il soit intégré (MOL / MITSUI, NYK et "
                "K LINE sont reconnus).")
    if "GENERAL CARGO MANIFEST" in up and "EUKO" in up:
        return ("Ce PDF est un manifeste EUKOR : utilisez l'onglet « EUKOR ».")
    if "CARGO MANIFEST" in up and ("B/L NO" in up or "MARKS & NOS" in up):
        return ("Ce PDF est le formulaire papier « CARGO MANIFEST » de "
                "l'armateur, pas l'impression ALIS. Chargez le fichier "
                "« ALIS ABIDJAN PROD CARGO MANIFESTE » du même voyage.")
    return ("Ce PDF n'est pas un manifeste ALIS MOL / NYK / K LINE. Vérifiez le "
            "fichier chargé, ou utilisez l'onglet du bon type de manifeste "
            "(Grimaldi, EUKOR, navire à grue, Hyundai Glovis).")


def _extract_brand_model(desc_text: str):
    up = desc_text.upper()
    # Mot entier uniquement : sans ça "MAN" matchait dans "MANUFACTURE"
    # (ex. "YEAR OF MANUFACTURE:2026" -> marque "Man", modèle "UFACTURE").
    for brand in _BRANDS:
        bm = re.search(rf'(?<![A-Z0-9]){re.escape(brand)}(?![A-Z0-9])', up)
        if bm:
            idx = bm.start()
            after = desc_text[idx + len(brand):].strip()
            modele = ""
            # Label explicite "MODEL:<marque> <modèle>" prioritaire (ex. NYK :
            # "MODEL:CHANGAN X5PLUS" alors que le texte libre dit "CHANGAN FUEL").
            lm = re.search(
                rf'MODEL\s*:\s*(?:{re.escape(brand)}\s+)?([A-Z][A-Z0-9\-]*\d[A-Z0-9\-]*)',
                up)
            if lm:
                return brand.title(), lm.group(1)
            for tok in after.replace("/", " ").replace(":", " ").split():
                t = tok.upper().strip(".,")
                if t and t[0].isalpha() and t not in _NON_MODEL:
                    modele = tok.strip(".,")
                    break
            return brand.title(), modele
    return "", ""


# Colonnes garanties en sortie, même si aucun B/L n'a été extrait (évite un
# KeyError côté UI, ex. df["BL"].nunique() sur un DataFrame sans colonnes).
OUTPUT_COLUMNS = [
    "NBRE", "NATURE BL", "POL TETRAX", "POD TETRAX", "FINAL DESTINATION TETRAX",
    "POIDS TETRAX (KG)", "TYPE / TAILLE", "VOLUME TETRAX", "BL", "MARQUE",
    "MODELE", "MARQUE & MODELE", "ETAT", "ANNEE DE FABRICATION",
    "TYPE D'ACTION", "OBSERVATION", "CHÂSSIS",
    "_qty_declaree", "_type_declare", "_ctrl_qty", "_ctrl_weight",
]


def parse_mol_manifest(pdf_bytes_or_path, source_label: str = "", progress_cb=None):
    """Lève ManifestReadError (PDF illisible/scan) ou ManifestFormatError
    (autre format) — toutes deux des ValueError au message destiné à
    l'agent (cohérent avec parse_crane_manifest)."""
    first_text = _first_page_text(pdf_bytes_or_path)   # ManifestReadError
    if not _is_alis_text(first_text):
        raise ManifestFormatError(_format_error_message(first_text))
    if _is_native_text(first_text):
        import mol_native_reader
        records, navire, voyage, ctrl = mol_native_reader.read_native_records(
            _as_stream(pdf_bytes_or_path), progress_cb)
        df, warnings, meta = _mol_rows(records, navire, voyage)
        warnings.extend(mol_native_reader.controle_totaux(df, records, ctrl))
        return df, warnings, meta
    records, navire, voyage, _lines = read_alis_records(pdf_bytes_or_path, progress_cb)
    return _mol_rows(records, navire, voyage)


# Client (colonne CLIENT) : destinataire, ou notify quand le destinataire est « à ordre ».
def _alis_party(lines: list[str]) -> str:
    lines = [l for l in lines if l]
    if not lines:
        return ""
    first = lines[0]
    if re.fullmatch(r"TO\s+(THE\s+)?ORDER\s+OF\s*:?", first, re.I) and len(lines) > 1:
        first = f"{first.rstrip(' :')} {lines[1]}"
    return first.rstrip(", ")


def _alis_client(parties: dict) -> str:
    co = _alis_party(parties.get("CO", []))
    no = _alis_party(parties.get("NO", []))
    if re.match(r"TO\s+(THE\s+)?ORDER", co, re.I) and no and not re.match(r"SAME\s+AS", no, re.I):
        return no
    return co


def read_alis_records(pdf_bytes_or_path, progress_cb=None):
    """Lecture brute d'une impression ALIS (gabarit commun MOL / NYK / EUKOR)
    -> (records, navire, voyage, lignes). Chaque record = un B/L avec ses
    lignes de description, châssis captés, poids/volume et blocs SH/CO/NO.
    Ne vérifie pas le transporteur : à faire par l'appelant."""
    try:
        with pdfplumber.open(_as_stream(pdf_bytes_or_path)) as pdf:
            lines = []
            _total = len(pdf.pages)
            for _pno, page in enumerate(pdf.pages, 1):
                text = page.extract_text() or ""
                lines.extend(text.split("\n"))
                page.flush_cache()
                if progress_cb:
                    progress_cb(_pno, _total)
    except Exception as e:
        raise ManifestReadError(
            "Lecture interrompue au milieu du PDF (fichier tronqué ou "
            "corrompu). Ré-exportez-le depuis ALIS puis rechargez-le.") from e

    navire, voyage, pol, pod, pld = "", "", "", "", ""
    records = []
    current = None
    state = None  # "SH" | "CO" | "NO"
    mode = None   # None | "alt" | "numtable" | "labeled"
    alt_toggle = 0
    warnings = []

    def flush():
        nonlocal current
        if current:
            records.append(current)
        current = None

    for raw in lines:
        vm = VESSEL_RE.search(raw)
        if vm:
            navire = vm.group(1).strip()
        vym = VOYAGE_RE.search(raw)
        if vym:
            voyage = vym.group(1).strip()
        pm = POL_RE.search(raw)
        if pm:
            pol = pm.group(1).strip()
        pdm = POD_RE.search(raw)
        if pdm:
            pod = pdm.group(1).strip()
        plm = PLD_RE.search(raw)
        if plm and not raw.lstrip().startswith("!"):
            pld = plm.group(1).strip().strip("!").strip()

        cols = _split_row(raw)
        if _is_separator(cols):
            continue
        if not raw.strip().startswith("!"):
            continue  # ligne hors tableau (en-tête page, adresses transporteur...)

        c0, c1, c2, c3 = (cols[i] if i < len(cols) else "" for i in range(4))
        if c1 in ("SH SHIPPER", "CO CONSIGNEE", "NO NOTIFY"):
            continue  # en-tête de colonnes répété à chaque page (pas un bloc SH/CO/NO)
        c4 = cols[4] if len(cols) > 4 else ""
        c5 = cols[5] if len(cols) > 5 else ""

        m = BL_RE.match(c0)
        if m and current is not None and m.group(1) == current["bl"]:
            # Répétition du n° de B/L en tête de page après "To be continued
            # ... / Continued ..." (pagination PDF) : PAS un nouveau B/L,
            # on poursuit l'accumulation du bloc déjà ouvert.
            m = None
        if m:
            flush()
            current = {
                "bl": m.group(1), "pol": pol, "pod": pod, "pld": pld,
                "qty_declared": None, "type_declared": "",
                "weight": None, "volume": None,
                "chassis": [], "desc_lines": [],
                "parties": {"SH": [], "CO": [], "NO": []},
            }
            state = "SH"
            mode = None
            alt_toggle = 0

        if current is None:
            continue

        if c1:
            if c1.startswith("SH "):
                state = "SH"
            elif c1.startswith("CO "):
                state = "CO"
            elif c1.startswith("NO "):
                state = "NO"
            if state and not (c0 and TOTAL_BL_RE.match(c0)):
                txt = c1[3:] if c1[:3] in ("SH ", "CO ", "NO ") else c1
                current["parties"][state].append(txt.strip())

        if c4:
            wv = c4.replace(",", "")
            try:
                if current["weight"] is None:
                    current["weight"] = float(wv)
            except ValueError:
                pass
        if c5:
            mv = c5.replace(",", "")
            try:
                if current["volume"] is None:
                    current["volume"] = float(mv)
            except ValueError:
                pass

        if c3:
            qm = QTY_TYPE_RE.match(c3)
            tbm = TOTAL_BL_RE.match(c0) if c0 else None
            if qm and current["qty_declared"] is None:
                current["qty_declared"] = int(qm.group(1))
                current["type_declared"] = qm.group(2).upper()
            elif ALT_HEADER_RE.match(c3):
                mode = "alt"
                alt_toggle = 0
            elif NUM_TABLE_HEADER_RE.match(c3):
                mode = "numtable"
            elif CHASSIS_LABEL_RE.match(c3):
                mode = "labeled"
            elif re.match(rf"^{_CHAS}\s*(?:NO\.?|NUMBER)?\s*:\s*([A-Z0-9]{{8,}})\s*$", c3, re.I):
                # « CHASSIS NO:JN1LB4E26Z0050052 » : étiquette et valeur collées (11/12)
                current["chassis"].append(re.split(r":\s*", c3, 1)[1].strip().upper())
                mode = "labeled"
            elif STOP_LABEL_RE.match(c3):
                if mode == "labeled":
                    mode = None
            elif mode == "numtable":
                ntm = NUM_TABLE_ROW_RE.match(c3)
                if ntm:
                    current["chassis"].append(ntm.group(2))
            elif mode == "alt":
                vin_l = VIN_STRICT_RE.search(c3)
                if vin_l and re.search(r"[A-Z]", vin_l.group(1)) and re.search(r"\d", vin_l.group(1)):
                    # « JM7DM2W7AV1351126 PE » : VIN suivi du début du n° moteur, dont la
                    # suite (« 22150635 ») est sur la ligne d'après — ce n'est pas un châssis.
                    current["chassis"].append(vin_l.group(1))
                    alt_toggle = 1
                elif TOKEN_RE.match(c3):
                    if alt_toggle == 0:
                        current["chassis"].append(c3)
                    alt_toggle = 1 - alt_toggle
            elif mode == "labeled":
                if TOKEN_RE.match(c3):
                    current["chassis"].append(c3)
            if not (c0 and TOTAL_BL_RE.match(c0)):
                current["desc_lines"].append(c3)

        # ligne "Total B/L : BREAKBULK /" -> qty/poids/volume de contrôle
        if c0 and TOTAL_BL_RE.match(c0):
            tqm = TOTAL_QTY_RE.match(c1) if c1 else None
            if tqm:
                current["_ctrl_qty"] = int(tqm.group(1))
            try:
                current["_ctrl_weight"] = float(c2.replace(",", "")) if c2 else None
                current["_ctrl_volume"] = float(c3.replace(",", "")) if c3 else None
            except (ValueError, AttributeError):
                pass
            # Fin du B/L : les lignes suivantes (totaux par lieu / port, CVL…)
            # ne doivent pas être absorbées dans sa description.
            flush()
            state = None

    flush()
    return records, navire, voyage, lines


def _repartir_bl(lignes: list, poids, volume) -> None:
    """Poids et volume du B/L répartis par véhicule (colonne unitaire, comme les
    autres onglets et le Reporting). Lignes Colis : vides, leur poids est compris
    dans celui du B/L, sauf B/L composé uniquement de colis."""
    cibles = [l for l in lignes if l.get("CATEGORIE") != "Colis"] or lignes
    if len(cibles) < len(lignes):
        for l in lignes:
            if l.get("CATEGORIE") == "Colis":
                l["POIDS TETRAX (KG)"], l["VOLUME TETRAX"] = None, None
    n = len(cibles)
    if poids:
        p = round(poids / n)
        for l in cibles:
            l["POIDS TETRAX (KG)"] = p
        cibles[-1]["POIDS TETRAX (KG)"] = round(poids) - p * (n - 1)
    if volume:
        v = round(volume / n, 3)
        for l in cibles:
            l["VOLUME TETRAX"] = v
        # reste d'arrondi sur la dernière ligne : somme des lignes = volume du B/L
        cibles[-1]["VOLUME TETRAX"] = round(volume - v * (n - 1), 3)


def _poids_par_unite(lignes: list, wv: dict, poids, volume) -> None:
    """Poids / volume écrits par VIN (tableaux Hyundai Glovis, Toyota LC79) au lieu
    de la répartition égale — seulement si chaque ligne en a un et que la somme
    retombe sur le total du B/L (sinon répartition égale gardée)."""
    vehic = [l for l in lignes if l.get("CATEGORIE") != "Colis"]
    if not vehic or any(l.get("CHÂSSIS") not in wv for l in vehic):
        return
    sw = sum(wv[l["CHÂSSIS"]][0] for l in vehic)
    sv = sum(wv[l["CHÂSSIS"]][1] for l in vehic)
    if not poids or abs(sw - poids) > 1 or (volume and abs(sv - volume) > 0.01):
        return
    for l in vehic:
        w, v = wv[l["CHÂSSIS"]]
        l["POIDS TETRAX (KG)"] = round(w)
        l["VOLUME TETRAX"] = round(v, 3)
    # écart d'arrondi (≤ 1 kg / 0,01 m³) sur la dernière ligne : somme = total du B/L
    vehic[-1]["POIDS TETRAX (KG)"] += round(poids) - sum(l["POIDS TETRAX (KG)"] for l in vehic)
    if volume:
        vehic[-1]["VOLUME TETRAX"] = round(vehic[-1]["VOLUME TETRAX"] + volume
                                           - sum(l["VOLUME TETRAX"] for l in vehic), 3)


def _mol_rows(records, navire, voyage):
    warnings = []
    rows = []
    for r in records:
        _debut = len(rows)
        if not r["chassis"]:
            # Filet de sécurité : aucun mode n'a capté de châssis (label non
            # reconnu, variante d'en-tête non prévue...) — recherche directe
            # de VIN 17 car. dans tout le texte descriptif du B/L. Ne
            # s'applique que si la liste est vide, pour ne jamais court-
            # circuiter une capture "labeled" déjà correcte (ex. Caterpillar,
            # où le vrai n° châssis fait 10 car. et coexiste avec un PIN
            # NUMBER de 17 car. qu'il ne faut pas confondre avec le châssis).
            found = VIN_STRICT_RE.findall(" ".join(r["desc_lines"]))
            r["chassis"] = list(dict.fromkeys(found))
        full_desc = " ".join(dict.fromkeys(r["desc_lines"]))
        _m_old, modele = _extract_brand_model(full_desc)
        shipper = (r.get("parties") or {}).get("SH", [""])[0] if (r.get("parties") or {}).get("SH") else ""
        marque = vm.find_brand(full_desc, shipper, r["chassis"]) or _m_old
        groups = vm.model_groups(" / ".join(r["desc_lines"]), marque)
        model_by_ch, obs_models = vm.assign_models(r["chassis"], groups)
        if groups and len({m for _, m in groups}) == 1:
            modele = groups[0][1]
        # « VEHICULES SUZUKI DONT CHASSIS » / « MERCEDES - BENZ » : pas des modèles
        modele = re.sub(r"^(?:-\s*)?BENZ\b|^DONT\b.*$", "", modele or "", flags=re.I).strip()
        ym = YEAR_RE.search(full_desc)
        annee = int(ym.group(1)) if ym else None
        etat = "Neuf" if NEW_RE.search(full_desc) else ("Usager" if USED_RE.search(full_desc) else "")
        # Impression MOL native : marque / modèles / état / année résolus par le lecteur
        nat = r.get("_nat") or {}
        if nat:
            marque = nat.get("marque") or marque
            modele = nat.get("modele", modele)
            model_by_ch, obs_models = nat.get("model_by_ch", {}), nat.get("obs_models", "")
            etat = nat.get("etat", etat)
            annee = nat.get("annee", annee)
        n_chassis = len(r["chassis"])
        n_declared = r["qty_declared"] or 0
        flag = ""
        if n_chassis == 0 and nat and n_declared:
            flag = "chassis absent du manifeste - a completer"
        elif n_chassis == 0:
            flag = "AUCUN CHASSIS EXTRAIT - a completer manuellement"
        elif r["type_declared"].startswith("VEHIC") and n_chassis != n_declared:
            flag = f"ecart quantite : {n_declared} declares vs {n_chassis} chassis extraits"

        # "Import" par défaut (POD = Abidjan, cas de ce manifeste) ; sinon
        # "Export"/"Transbo" possible sur un futur manifeste MOL — détecté
        # depuis le POD plutôt que figé, sans données pour calibrer plus
        # finement Export vs Transbo à ce stade (à affiner si un exemple réel
        # se présente, jamais deviné).
        if r.get("pld"):
            nature = flux_rules.nature_from_place_of_delivery(r["pld"])
            nature = "Transbo" if nature == "Transb." else nature
        else:
            nature = "Import" if re.search(r'ABIDJAN', r["pod"], re.I) else "Export/Transbo"
        # Place of delivery dans l'hinterland (« BAMAKO ») : transit routier depuis
        # Abidjan, donc nature Import et destination finale = ce lieu — pas un
        # transbordement maritime (11/11 : Komatsu K LINE classé TRANSBO à tort).
        dest = r["pod"]
        pays_pld = flux_rules.hinterland_country(r.get("pld") or "")
        if pays_pld:
            nature, dest = "Import", r["pld"]
        base = {
            # « PIPAVAV (VICTOR) P » : libellé tronqué par l'impression ALIS
            "NATURE BL": nature, "POL TETRAX": re.split(r"\s*\(", r["pol"])[0].strip(),
            "POD TETRAX": r["pod"],
            "FINAL DESTINATION TETRAX": dest, "CLIENT": _alis_client(r["parties"]),
            "POIDS TETRAX (KG)": r["weight"], "TYPE / TAILLE": "",
            "VOLUME TETRAX": r["volume"], "BL": r["bl"],
            "MARQUE": marque, "MODELE": modele,
            "MARQUE & MODELE": f"{marque} {modele}".strip(),
            "ETAT": etat, "ANNEE DE FABRICATION": annee,
            "TYPE D'ACTION": "", "OBSERVATION": flag,
            "_qty_declaree": n_declared, "_type_declare": r["type_declared"],
            "_ctrl_qty": r.get("_ctrl_qty"), "_ctrl_weight": r.get("_ctrl_weight"),
        }
        if r["chassis"]:
            for ch in r["chassis"]:
                row = dict(base)
                row["CHÂSSIS"] = ch
                if nat:
                    row["MODELE"] = model_by_ch.get(ch, modele)
                    row["MARQUE & MODELE"] = f"{marque} {row['MODELE']}".strip()
                    row["OBSERVATION"] = "; ".join(
                        x for x in (flag, obs_models, nat.get("obs_by_ch", {}).get(ch, ""), nat.get("obs", "")) if x)
                elif ch in model_by_ch and len({m for _, m in groups}) > 1:
                    row["MODELE"] = model_by_ch[ch]
                    row["MARQUE & MODELE"] = f"{marque} {model_by_ch[ch]}".strip()
                    if obs_models:
                        row["OBSERVATION"] = "; ".join(x for x in (flag, obs_models) if x)
                rows.append(row)
        else:
            # Lignes « 7 X 777 OFF HIGHWAY TRUCKS » : camions sans châssis, autres = colis
            items = [(int(m.group(1)), m.group(2).strip()) for m in map(ITEM_QTY_RE.match, r["desc_lines"]) if m]
            if r["type_declared"].startswith("PACK") and sum(q for q, _ in items) == n_declared:
                for q, label in items:
                    colis = not VEHICLE_WORD_RE.search(label)
                    for _ in range(q):
                        rows.append({**base, "CHÂSSIS": "", "MODELE": label,
                                     "MARQUE": "" if colis else marque,
                                     "MARQUE & MODELE": label if colis else f"{marque} {label}".strip(),
                                     "OBSERVATION": "colis sans chassis" if colis else
                                                    "chassis absent du manifeste - a completer",
                                     **({"CATEGORIE": "Colis"} if colis else {})})
            elif nat and n_declared and not r["type_declared"].startswith("PACK"):
                # Véhicules déclarés sans VIN (« AS PER ATTACHED SHEET ») : une ligne par véhicule
                modeles = nat.get("modeles_sans_ch") or []
                for k in range(n_declared):
                    m_k = modeles[k] if len(modeles) == n_declared else modele
                    rows.append({**base, "CHÂSSIS": "", "MODELE": m_k,
                                 "MARQUE & MODELE": f"{marque} {m_k}".strip(),
                                 "OBSERVATION": "; ".join(x for x in (flag, nat.get("obs", "")) if x)})
            else:
                row = dict(base)
                row["CHÂSSIS"] = ""
                rows.append(row)
        # VEHICULES annoncés au-delà des châssis listés : véhicules réels dont le châssis
        # manque au manifeste (Suzuki 7 déclarés / 6 VIN) — comptés, à compléter.
        n_manque = (n_declared - n_chassis
                    if (n_chassis and r["type_declared"].startswith("VEHIC") and n_declared > n_chassis) else 0)
        # … sauf si la description dit que le reste est du colis : « 1 (ONE) UNIT … 1 CARTON »
        _txt_bl = " ".join(r["desc_lines"]).upper()
        _u = re.search(r"\(\s*(\d+)\s*\)\s*UNITS?\b", _txt_bl)
        _reste_colis = bool((_u and int(_u.group(1)) <= n_chassis)
                            or re.search(r"\b\d+\s+(CARTONS?|BOX(ES)?|CASES?|PALLETS?|CRATES?)\b", _txt_bl))
        for _ in range(n_manque):
            rows.append({**base, "CHÂSSIS": "", **({"MARQUE": "", "MODELE": "Colis a identifier",
                                                    "MARQUE & MODELE": "Colis a identifier",
                                                    "OBSERVATION": "colis sans chassis", "CATEGORIE": "Colis"}
                                                   if _reste_colis else
                                                   {"OBSERVATION": "chassis absent du manifeste - a completer"})})
        if n_manque:
            warnings.append(f"B/L {r['bl']} : {n_declared} véhicules déclarés pour {n_chassis} châssis "
                            + (f"— {n_manque} colis annexe(s) ajouté(s)." if _reste_colis else
                               f"— {n_manque} ajouté(s) sans châssis, à compléter."))
        # PACKAGE avec moins de châssis que de colis : le reste part en lignes Colis
        n_sup = n_declared - n_chassis if (n_chassis and r["type_declared"].startswith("PACK")) else 0
        if n_sup > 0:
            libelles = nat.get("colis") or [l.strip(" -") for l in r["desc_lines"] if re.match(r"^-\s*[A-Z]", l) and "UNIT" not in l.upper()]
            warnings.append(f"B/L {r['bl']} : {n_declared} colis déclarés pour {n_chassis} châssis "
                            f"— {n_sup} ajoutés en lignes Colis.")
            for k in range(n_sup):
                lib = libelles[k] if len(libelles) == n_sup else "Colis a identifier"
                rows.append({**base, "CHÂSSIS": "", "MARQUE": "", "MODELE": lib, "MARQUE & MODELE": lib,
                             "OBSERVATION": "colis sans chassis", "CATEGORIE": "Colis"})
        _repartir_bl(rows[_debut:], r["weight"], r["volume"])
        if nat.get("wv"):
            _poids_par_unite(rows[_debut:], nat["wv"], r["weight"], r["volume"])

    if rows:
        df = pd.DataFrame(rows)
        df.insert(0, "NBRE", range(1, len(df) + 1))
        if "CATEGORIE" in df.columns:     # seulement si le manifeste a des colis
            cat = df.pop("CATEGORIE").fillna("Vehicule")
            df.insert(df.columns.get_loc("OBSERVATION"), "CATEGORIE", cat)
    else:
        # Aucun B/L extrait (PDF vide, format inattendu au-delà des
        # marqueurs de détection...) : DataFrame vide mais avec les
        # colonnes attendues, pour que le code appelant (df["BL"].nunique(),
        # etc.) ne plante pas sur un KeyError.
        df = pd.DataFrame(columns=OUTPUT_COLUMNS)
        warnings.append(
            "Aucun B/L extrait de ce PDF — vérifier qu'il s'agit bien d'un "
            "manifeste ALIS MOL / NYK / K LINE complet (pages non tronquées)."
        )
    meta = {"navire": navire, "voyage": voyage}
    return df, warnings, meta
