"""
Parseur manifest navire à grue (format chinois Excel) → Pré-masque IPAKI.

Source : Excel multilingue (FR/EN/ZH) — 1 ligne = 1 B/L avec colonne DESCRIPTION
         contenant type véhicule, MODEL, N° VIN (un par ligne), ENGINE NO, YEAR, transit.
Sortie  : DataFrame 1 ligne par VIN/châssis, colonnes pré-masque IPAKI.
"""
from __future__ import annotations

import io
import re
from typing import Optional

import pandas as pd

import vehicle_models as vm

import flux_rules
from premasque_ipaki import _est_vide as _pi_est_vide

# ---------------------------------------------------------------------------
# Regex utilitaires
# ---------------------------------------------------------------------------
# Marqueurs YEAR (nombreuses variantes trouvées sur données réelles)
_YEAR_RE = re.compile(
    r"(?:YEAR\s+OF\s+MANUFACTURE|MANUFACTURE\s+YEAR|MADE\s+OF\s+YE(?:AR|RA)"
    r"|MADE\s+YEAR|DATE\s+OF\s+MANUFACTURE|MFG\.?\s*DATE|\bYEAR|\bANN[EÉ]E?\b)[^0-9]*"
    # 15/12 (BAO KUN YUAN) : année plausible seulement (« YEAR.: » d'en-tête de tableau
    # suivi de « LECK14325… » donnait 1432 ; « ANNEALED » donnait 5913) ;
    # « MFG.DATE 20260802 » (AAAAMMJJ) -> 2026.
    r"((?:19|20)\d{2})(?:(?!\d)|(?=[01]\d[0-3]\d(?!\d)))",
    re.I,
)

# MODEL (colonnes : et ： full-width) — capture la valeur sans ponctuation initiale
_MODEL_RE = re.compile(r"(?<!ENGINE\s)MOD(?:EL|LE)(?:\s+NO)?[^\w\n]*[:：]\s*"
                       r"([A-Z]{2,5}\s(?=[A-Z0-9\-]*\d)(?=[A-Z0-9\-]*[A-Z])[A-Z0-9\-]{2,}"   # « CAT 966H »
                       r"|[A-Z0-9][A-Z0-9_\-\.]{2,})", re.I)
# « MODELS CL5250JSQ6CG  MFG.DATE 20260802 » : code suivi d'autre chose sur la ligne
_MODELS_RE = re.compile(r"^\s*MODELS?\s+((?=[A-Z0-9\-]*[A-Z])(?=[A-Z0-9\-]*\d)[A-Z0-9\-]{4,})(?![A-Z0-9])", re.I)
# En-tête de tableau « CHASSIS NO.: ENGINE NO.: MODEL.: YEAR.: » (une ligne par véhicule
# ensuite : châssis, moteur, modèle, année) — 15/12, BAO KUN YUAN.
_TABLE_LABEL_RE = re.compile(r"(VIN|CHASSIS|ENGINE|MODEL|YEAR)\s*(?:NO|NUMBER)?\s*[.:：]*", re.I)
_TABLE_HDR_RE = re.compile(r"^\s*(?:(?:VIN|CHASSIS|ENGINE|MODEL|YEAR)\s*(?:NO|NUMBER)?\s*[.:：]*\s*){2,}$", re.I)
# « MODEL XMQ6140AYW » sans deux-points (lettres + chiffres : exclut « MODEL 2025 »)
_MODEL_BARE_RE = re.compile(r"^\s*MODEL\s+((?=[A-Z0-9\-]*[A-Z])(?=[A-Z0-9\-]*\d)[A-Z0-9\-]{4,})\s*$", re.I)
# Numéro de série court (« SERIAL NO.:7260701 ») : trop court pour la règle VIN
_SERIAL_SHORT_RE = re.compile(r"SERIAL\s+(?:NUMBER|NO)[^\w\n]*[:：.]\s*([A-Z0-9][A-Z0-9\-]{5,})", re.I)

# VIN / CHASSIS sur même ligne que le label
_VIN_INLINE_RE = re.compile(
    r"(?:VIN\s*NUMBER|VIN\s*NO|CHASSIS\s+(?:NUMBER|NO)|SERIAL\s+(?:NUMBER|NO)|PIN|VIN)"
    r"[^\w\n]*[:：.]\s*[<>&\s]*([A-Z0-9][A-Z0-9/\-]{8,})",
    re.I,
)

# Ligne contenant un label VIN/ENGINE (avec ou sans ENGINE NO en colonne)
# Accepte "VIN NO." seul ou "VIN NO.    ENGINE NO." (colonnes espacées)
_VIN_HEADER_RE = re.compile(
    r"^\s*(?:VIN(?:\s*(?:NO|\/ENGINE\s+NO)?)?|CHASSIS\s+(?:NUMBER|NO))"
    r"[\.：:\s]*(?:ENGINE\s+NO[\.：:\s]*)?$",
    re.I,
)

# Token VIN "seul" : alphanumériques majuscules, longueur 10–22
_VIN_TOKEN_RE = re.compile(r"\b([A-Z0-9]{10,22})\b")

# Destinations transit
_TRANSIT_RE = re.compile(
    r"(?:TRANSIT\s+TO|CARGO\s+IN\s+TRANSIT\s+TO|FINAL\s+DESTINATION\s*[:：]"
    r"|DESTINATION\s+FINALE?\s*[:：]|ABIDJAN\s+TRANSIT\s+TO|TRANSFERRED\s+BY\s+THE\s+CONSIGNEE\s+TO)\s*([A-Z][A-Z\s,À-Ü]+)",
    re.I,
)

# NEW / USED dans la description
_NEW_RE = re.compile(r"\b(?:NEW" + vm.NEW_NON_ETAT + r"|NEUF|NEUVE|NEUFS)\b", re.I)   # hors NEW HOLLAND, NEW YORK…
_USED_RE = re.compile(r"\b(USED|USAGE[DS]?|OCCASION|OLD|ANCIEN)\b", re.I)

# BSC / COC référence
# « BSC #CIIMP-1 », « BSC N°CIIMP-1 », « BSC no. CIIMP-1 », « BSC NO.: CIIMP-1 » (16/12, BAO MING :
# « NO.: » donnait « BSC#O ») ; COC idem (« COC NO.:  IVC-030997 » donnait « COC#: »).
_BSC_RE = re.compile(r"BSC\s*(?:NUMBER|NO\b|N°)?[\s#.:：]*([A-Z0-9][A-Z0-9\-]+)", re.I)
_COC_RE = re.compile(r"COC\s*(?:NUMBER|NO\b|N°)[\s#.:：]*([A-Z0-9][^\s]*)", re.I)
# Tableau à barres « MODEL: / VIN:/ENGINENO.:/YEAR OF MANUFACTURE: » ou
# « ITEM NO./MODEL/ENGINE NO./VIN NO. » puis une ligne « a/b/c/d » par véhicule (16/12, BAO MING).
_SLASH_LABEL_RE = re.compile(r"^\s*(ITEM|MODEL|VIN|CHASSIS|ENGINE|YEAR)\s*(?:NO|NUMBER|OF\s+MANUFACTURE)?\s*[.:：]*\s*$",
                             re.I)
# Étiquettes mal orthographiées vues sur manifestes réels
_FAUTES_ETIQUETTES = ((re.compile(r"\bE(?:IGINE|ENGINE)\b", re.I), "ENGINE"),
                      (re.compile(r"\bMODLE\b", re.I), "MODEL"),
                      (re.compile(r"\bVIN[ \t]*\n[ \t]*NO\b", re.I), "VIN NO"))     # « VIN \nNO.:LCF… »

# Mots-clés qui délimitent un nouveau groupe de véhicule dans la description
_GROUP_BOUNDARY_RE = re.compile(
    r"^\s*(?:\d+\s+)?(?:UNITS?\s+(?:OF\s+)?)?([A-Z][A-Z0-9 /\-&]*"
    r"(?:TRUCK|TRAILER|TRACTOR|BUS|VAN|EXCAVATOR|LOADER|CRANE|MIXER|TANKER"
    r"|VEHICLE|CAMION|DUMP|FENCE|SPRINKLER|TIPPER|FLATBED|REFRIGERATOR|AERIAL))\s*$",
    re.I,
)

# Marques connues (pour extraction MARQUE)
_BRANDS = [
    "SINOTRUK", "SHACMAN", "FOTON", "HOWO", "VOLVO", "LOVOL",
    "CATERPILLAR", "XCMG", "SANY", "LIUGONG", "XGMA", "SUNLION",
    "SUNFLOWER", "ZHONGTONG", "YUTONG", "DONGFENG", "JAC", "ISUZU",
    "MERCEDES", "MAN", "SCANIA", "DAF", "RENAULT", "HOMAN", "FAW",
]

# Marques extraites du premier modèle connu de la description
def _extract_brand(desc_text: str, model: str) -> str:
    """Tente d'extraire la marque depuis le texte ou le préfixe du modèle."""
    text_up = desc_text.upper()
    for brand in _BRANDS:
        # Mot entier : « MAN » ne doit pas sortir de « MANUFACTURE », ni de « SHACMAN »
        if re.search(rf"(?<![A-Z]){brand}(?![A-Z])", text_up):
            return brand
    # Fallback : premières lettres alphabétiques du modèle (ex. LZZ → inconnu, SX → SHACMAN)
    _model_brands = {
        "ZZ": "SINOTRUK", "LZZ": "SINOTRUK", "HLH": "SINOTRUK",
        "SX": "SHACMAN", "LZGJ": "SHACMAN",
        "LA9": "DIVERS", "LFY": "DIVERS",
        "YV2": "VOLVO",
        "LDY": "ZHONGTONG", "LCKS": "ZHONGTONG",
        "LEZ": "HOMAN", "LEZA": "HOMAN",
        "LCK": "ZHONGTONG",
        "DFH": "DONGFENG",
        "FTC": "LOVOL",
        "CAT": "CATERPILLAR",      # modèle « CAT336D » (15/12)
    }
    m = model.upper() if model else ""
    for prefix, brand in _model_brands.items():
        if m.startswith(prefix):
            return brand
    # Tentative depuis le VIN
    return ""


# ---------------------------------------------------------------------------
# Détection de la ligne d'en-tête dans le fichier source
# ---------------------------------------------------------------------------
_SOURCE_ALIASES = {
    "bl":          ["b/l no", "b/l", "bl no", "bill of lading", "提单号码", "bl number"],
    "marks":       ["marks", "唛", "mark"],
    "qty":         ["no. of package", "no of package", "number and kind", "quantity", "件数", "qty", "no."],
    "desc":        ["description", "货", "货名", "cargo"],
    "weight":      ["g.weight", "gross weight", "weight", "毛重", "poids"],
    "weight_unit": ["mt/kgs"],
    "loading":     ["loading port"],
    "volume":      ["measurement", "cbm", "尺码", "volume"],
    "shipper":     ["shipper", "货主", "expéditeur"],
    "consignee":   ["consignee", "收货人", "destinataire"],
    "notify":      ["notify", "通知人"],
    "term":        ["term", "备注"],
}


def _find_header(raw: pd.DataFrame) -> int:
    all_aliases = [a for aliases in _SOURCE_ALIASES.values() for a in aliases]
    best_row, best_score = 0, 0
    for i in range(min(10, len(raw))):
        row_text = " ".join(str(v).lower() for v in raw.iloc[i] if pd.notna(v))
        score = sum(1 for a in all_aliases if a in row_text)
        if score > best_score:
            best_score, best_row = score, i
    return best_row


def _find_col_idx(columns: list, key: str) -> Optional[int]:
    """Premier alias (par ordre de priorité) trouvé dans un en-tête de colonne.
    Priorité à l'alias, pas à la colonne : « no. » ne doit pas faire prendre
    la colonne « B/L NO. » / « Bill of Lading No. » pour la quantité."""
    aliases = _SOURCE_ALIASES.get(key, [key])
    cols_l = [str(c).lower().strip() for c in columns]
    for a in aliases:
        for i, col_l in enumerate(cols_l):
            if a in col_l:
                return i
    return None


def expand_bl_numbers(bl: str) -> list[str]:
    """Éclate une cellule multi-B/L en B/L individuels (sans toucher à la cellule source).

    'AY26296YABJ003/004'      -> ['AY26296YABJ003', 'AY26296YABJ004']
    '106764TJ154/155/169A'    -> ['106764TJ154', '106764TJ155', '106764TJ169A']
    '106764TJ184-186'         -> ['106764TJ184', '106764TJ185', '106764TJ186']
    'AY26296YABJ037/68/69'    -> ['AY26296YABJ037', 'AY26296YABJ068', 'AY26296YABJ069']
    Un suffixe lettre de scission (036A, 048B…) est conservé tel quel."""
    bl = (bl or "").strip()
    if not bl:
        return []
    if "/" not in bl and "-" not in bl:
        return [bl]
    parts = [p.strip() for p in bl.split("/") if p.strip()]
    first = parts[0]
    mf = re.match(r"^(.*?)(\d+)([A-Z]?)(?:-(\d+))?$", first, re.I)
    out: list[str] = []
    if mf:
        prefix, num, _sfx, end = mf.group(1), mf.group(2), mf.group(3), mf.group(4)
        if end:  # plage 184-186
            out.extend(f"{prefix}{n:0{len(num)}d}" for n in range(int(num), int(end) + 1))
        else:
            out.append(first)
    else:
        out.append(first)
    for p in parts[1:]:
        if re.match(r"^\d+[A-Z]?$", p, re.I) and mf:      # '68' -> préfixe du 1er B/L
            digits = re.match(r"^(\d+)([A-Z]?)$", p, re.I)
            n, sfx = digits.group(1), digits.group(2)
            out.append(f"{mf.group(1)}{n.zfill(len(mf.group(2)))}{sfx}")
        else:
            out.append(p)
    return list(dict.fromkeys(out))


# ---------------------------------------------------------------------------
# Parsing de la colonne DESCRIPTION → liste de véhicules
# ---------------------------------------------------------------------------

def _clean(s) -> str:
    """Normalise les espaces et caractères full-width courants."""
    if not isinstance(s, str):
        s = "" if (s is None or (isinstance(s, float) and pd.isna(s))) else str(s)
    # Full-width colon/equals → ASCII
    s = s.replace("：", ":").replace("＝", "=").replace("，", ",")
    return s.strip()


def _split_vin_engine_line(line: str) -> list[str]:
    """Extrait les tokens VIN d'une ligne type 'VIN ENG' ou 'VIN1/VIN2'.
    Retourne uniquement les tokens qui ressemblent à un N° châssis."""
    # Slash-séparés (ex. VIN1/VIN2 ou VIN/ENGINE avec /)
    tokens = re.split(r"[/\s&]+", line.strip())
    vins = []
    for t in tokens:
        t = t.strip().upper()
        # Un VIN/châssis : alphanum, 10-22 chars, pas que des chiffres
        if re.match(r'^[A-Z0-9]{10,22}$', t) and not t.isdigit() and re.search(r"\d", t):
            # Exclure les modèles (contiennent souvent des lettres ET chiffres en alternance
            # mais les modèles sont généralement < 15 chars avec patterns spéciaux)
            vins.append(t)
        elif (len(tokens) == 1 and re.match(r'^[A-Z0-9]{3,}-[A-Z0-9]{3,}$', t) and 10 <= len(t) <= 22
              and re.search(r"\d", t) and re.search(r"[A-Z]", t)):
            # n° de série d'engin avec tiret, seul après l'étiquette (« VIN:ZCC60B-0129 »)
            vins.append(t)
    return vins


def _code_token(t: str) -> bool:
    """Code de modèle plausible (« CAT345GC », « FR215F », « ECK9405 ») : lettres ET au
    moins 2 chiffres ; ni châssis (17), ni année, ni « 60TON », « 6X4 », « 4-AXLE »."""
    t = t.strip(".,;:()").upper()
    return (3 <= len(t) <= 15 and len(t) != 17 and re.fullmatch(r"[A-Z0-9\-]+", t) is not None
            and len(re.findall(r"\d", t)) >= 2 and re.search(r"[A-Z]", t) is not None
            and not re.fullmatch(r"\d+(?:TONS?|T|KGS?|CBM|M3|MT|HP|KW|FT)", t)
            and not re.fullmatch(r"\d+X\d+", t) and "AXLE" not in t)


def _label_unite(line: str) -> dict:
    """Ligne « Used excavator CAT345GC  2024 » / « 2 UNITS FR215F EXCAVATOR » ->
    {'type', 'model', 'year'} ; {} si la ligne ne porte pas de code de modèle."""
    t = re.sub(r"^\s*\d+\s*UNITS?\s+(?:OF\s+)?", "", line, flags=re.I).strip()
    toks = t.split()
    year = toks[-1] if toks and re.fullmatch(r"(?:19|20)\d{2}", toks[-1]) else ""
    codes = [x for x in (toks[:-1] if year else toks) if _code_token(x)]
    if len(codes) != 1:
        return {}
    return {"type": t, "model": codes[0].strip(".,;:()").upper(), "year": year}


def _parse_description(desc: str, total_qty: int) -> list[dict]:
    """
    Parse la colonne DESCRIPTION et retourne une liste de dicts, un par véhicule :
    {
      'vehicle_type': str,
      'model': str,
      'year': str,
      'vin': str,           # peut être vide si non trouvé
      'engine': str,
      'brand': str,
      'is_new': bool | None,
      'transit_dest': str,
      'bsc': str,
      'coc': str,
    }
    """
    desc = _clean(desc)
    for _faute, _juste in _FAUTES_ETIQUETTES:
        desc = _faute.sub(_juste, desc)
    # VIN coupé en fin de ligne dans une liste « VIN1/VIN2/LCF5DL » + « N51T0Z00759 » (16/12) :
    # recollé seulement si la ligne porte déjà un VIN complet et que le tout fait 17 caractères.
    def _recolle(m):
        a, b = m.group(2), m.group(3)
        v = a + b
        if (len(v) == 17 and re.fullmatch(r"[A-HJ-NPR-Z0-9]{17}", v.upper()) and re.search(r"\d", v)
                and re.search(r"[A-Z]", v.upper()) and re.search(r"(?<![A-Z0-9])[A-Z0-9]{17}/", m.group(1).upper())):
            return m.group(1) + v
        return m.group(0)
    desc = re.sub(r"(?m)^(.*/)([A-Z0-9]{2,15})\n([A-Z0-9]{2,15})(?=[ \t]*$)", _recolle, desc)
    lines = desc.splitlines()

    # ── Extraction globale (valeurs communes à tout le BL) ─────────────────
    transit_m = _TRANSIT_RE.search(re.sub(r"BURKINA\s*-\s*FASO", "BURKINA FASO", desc, flags=re.I))
    if transit_m:
        _raw_dest = transit_m.group(1).strip()
        # Conserver uniquement le nom du pays/ville : stop avant les mots parasites
        _dest_stop = re.split(
            r"[,،،\n]|(?:\s+(?:VIA|AT|CARRIER|CARGO|TRANSIT|AT\s+THE|BY\s+CONSIGNEE|ON|ONW\s*ARDS?))\b",
            _raw_dest, maxsplit=1, flags=re.I
        )
        transit_dest = _dest_stop[0].strip().rstrip("，,. ").strip()
        transit_dest = re.sub(r"\s+", " ", transit_dest).strip()
    else:
        transit_dest = ""

    is_new: Optional[bool] = None
    if _NEW_RE.search(desc):
        is_new = True
    if _USED_RE.search(desc):
        is_new = False

    bsc_m = _BSC_RE.search(desc)
    bsc = bsc_m.group(1).strip() if bsc_m else ""
    coc_m = _COC_RE.search(desc)
    coc = coc_m.group(1).strip() if coc_m else ""

    # ── Découpage en groupes de véhicules ───────────────────────────────────
    # Un groupe commence à chaque nouveau MODEL: ou après un type de véhicule
    groups: list[dict] = []

    def _new_group(vtype="") -> dict:
        return {
            "vehicle_type": vtype,
            "model": "",
            "year": "",
            "brand": "",
            "vins": [],
            "engines": [],
            "in_vin_block": False,  # flag: on lit des VINs ligne par ligne
            "vin_engine_paired": False,  # les VINs et ENGINEs sont sur la même ligne
        }

    cur = _new_group()
    in_vin_header = False  # True quand la ligne d'en-tête VIN/ENGINE vient d'être vue

    for line in lines:
        line_clean = _clean(line)
        line_up = line_clean.upper()

        if not line_clean:
            in_vin_header = False
            continue

        # ── TABLEAU À BARRES « MODEL / VIN / ENGINE NO. / YEAR » (16/12) ──────
        _parts = [p.strip() for p in line_clean.split("/")]
        if len(_parts) >= 3 and all(_SLASH_LABEL_RE.match(p) for p in _parts if p):
            _sc = [_SLASH_LABEL_RE.match(p).group(1).upper().replace("CHASSIS", "VIN") for p in _parts if p]
            if "VIN" in _sc and len(_sc) >= 3:
                cur["slash_cols"] = _sc
                _lab = cur.pop("pending_label", None) or {}
                cur["slash_type"] = _lab.get("type") or cur.get("slash_type") or ""
                in_vin_header = False
                cur["in_vin_block"] = False
                continue
        if cur.get("slash_cols"):
            _sc = cur["slash_cols"]
            _f = [p.strip().upper() for p in line_clean.split("/")]
            _val = dict(zip(_sc, _f)) if len(_f) == len(_sc) else {}
            _vin = _val.get("VIN", "")
            if _vin and re.fullmatch(r"[A-Z0-9\-]{8,22}", _vin) and re.search(r"\d", _vin) and re.search(r"[A-Z]", _vin):
                cur["vins"].append(_vin)
                if _val.get("ENGINE"):
                    cur.setdefault("vin_engines", {})[_vin] = _val["ENGINE"]
                if _val.get("MODEL"):
                    cur.setdefault("vin_models", {})[_vin] = _val["MODEL"]
                _yr = re.match(r"((?:19|20)\d{2})", _val.get("YEAR", ""))
                if _yr:
                    cur.setdefault("vin_years", {})[_vin] = _yr.group(1)
                if cur.get("slash_type"):
                    cur.setdefault("vin_types", {})[_vin] = cur["slash_type"]
                continue
            cur["slash_cols"] = None          # fin du tableau
            cur["slash_type"] = ""

        # ── TABLEAU « CHASSIS NO.: ENGINE NO.: MODEL.: YEAR.: » (15/12) ───────
        # Une ligne par véhicule ; modèle et année propres à chaque châssis.
        if _TABLE_HDR_RE.match(line_clean):
            _cols = [m.group(1).upper().replace("CHASSIS", "VIN")
                     for m in _TABLE_LABEL_RE.finditer(line_clean)]
            if "VIN" in _cols and ("MODEL" in _cols or "YEAR" in _cols):
                cur["table_cols"] = _cols
                cur["table_label"] = cur.pop("pending_label", None) or cur.get("table_label") or {}
                in_vin_header = False
                cur["in_vin_block"] = False
                continue
        if cur.get("table_cols"):
            _toks = line_clean.upper().split()
            _vin = next((t for t in _toks if len(t) == 17 and re.fullmatch(r"[A-Z0-9]{17}", t)
                         and re.search(r"\d", t) and re.search(r"[A-Z]", t)), None)
            if _vin:
                _cols = cur["table_cols"]
                if len(_toks) == len(_cols):
                    _val = dict(zip(_cols, _toks))
                else:
                    _yr = _toks[-1] if re.fullmatch(r"(?:19|20)\d{2}", _toks[-1]) else ""
                    _autres = [t for t in _toks if t != _vin and t != _yr]
                    _val = {"VIN": _vin, "YEAR": _yr}
                    if "ENGINE" in _cols and "MODEL" in _cols and len(_autres) >= 2:
                        _val.update(ENGINE=_autres[0], MODEL=_autres[1])
                    elif "MODEL" in _cols and _autres:
                        _val["MODEL"] = _autres[-1]
                    elif "ENGINE" in _cols and _autres:
                        _val["ENGINE"] = _autres[0]
                cur["vins"].append(_vin)
                if _val.get("ENGINE"):
                    cur.setdefault("vin_engines", {})[_vin] = _val["ENGINE"]
                if _val.get("MODEL"):
                    cur.setdefault("vin_models", {})[_vin] = _val["MODEL"]
                if re.fullmatch(r"(?:19|20)\d{2}", _val.get("YEAR", "")):
                    cur.setdefault("vin_years", {})[_vin] = _val["YEAR"]
                if cur["table_label"].get("type"):
                    cur.setdefault("vin_types", {})[_vin] = cur["table_label"]["type"]
                continue
            cur["table_cols"] = None          # fin du tableau
            cur["table_label"] = {}

        # ── MOTEURS EN LIGNE « ENGINE NO.:A/B/C/D » (16/12, BAO MING) ────────
        _m_eng = re.match(r"^\s*ENGINE\s*(?:NO|NUMBER)?[\s.:：]*([A-Z0-9][A-Z0-9\-]*(?:\s*/\s*[A-Z0-9][A-Z0-9\-]*)+)\s*$",
                          line_clean, re.I)
        if _m_eng:
            cur["engines_ligne"] = [e.strip().upper() for e in _m_eng.group(1).split("/")]
            continue

        # ── MODEL ────────────────────────────────────────────────────────────
        m_model = (_MODEL_RE.search(line_clean) or _MODEL_BARE_RE.match(line_clean)
                   or _MODELS_RE.match(line_clean))
        if m_model:
            new_model = m_model.group(1).strip()
            if cur["model"] and new_model != cur["model"]:
                # Nouveau modèle = nouveau groupe de véhicule
                groups.append(cur)
                cur = _new_group(cur["vehicle_type"])
            cur["model"] = new_model
            # « 1UNIT FAW CARGO TRUCK   MODEL:CA5040… » : texte avant MODEL = libellé du groupe (16/12)
            _tete = line_clean[:m_model.start()].strip()
            if len(_tete) > 3 and re.search(r"[A-Z]{3}", _tete.upper()):
                cur["tete"] = _tete
                if not cur["vehicle_type"]:
                    cur["vehicle_type"] = re.sub(r"^\d+\s*UNITS?\s+(?:OF\s+)?", "", _tete, flags=re.I).strip()
            # « MODELS CL5250JSQ6CG  MFG.DATE 20260802 » : année sur la même ligne
            _my = _YEAR_RE.search(line_clean[m_model.end():])
            if _my and not cur["year"]:
                cur["year"] = _my.group(1)
            cur.pop("pending_label", None)
            in_vin_header = False
            continue

        # ── YEAR ─────────────────────────────────────────────────────────────
        m_year = _YEAR_RE.search(line_clean)
        if m_year and not cur["year"]:
            cur["year"] = m_year.group(1)
            in_vin_header = False
            cur["in_vin_block"] = False
            continue

        # ── VIN INLINE (label + valeur sur la même ligne) ───────────────────
        m_vin_inline = _VIN_INLINE_RE.search(line_clean)
        if m_vin_inline:
            # Disposition « identifiant puis MODEL » (BRAND/PIN/MODEL/YEAR répétés) :
            # un nouvel identifiant après le MODEL d'un groupe = véhicule suivant.
            if cur["model"] and cur["vins"] and cur.get("vin_first"):
                groups.append(cur)
                cur = _new_group(cur.get("last_desc") or cur["vehicle_type"])
            raw_vins = re.split(r"-{2,}", m_vin_inline.group(1))[0].strip("-")
            _lbl = line_up.lstrip()[:3]
            # « PIN.: xxx » suivi de « CHASSIS NO.: yyy » = un seul véhicule (2 identifiants)
            if _lbl in ("PIN", "SER"):
                cur["pins"] = cur.get("pins", 0) + 1
            elif _lbl == "CHA" and cur.get("chassis_seen", 0) < cur.get("pins", 0):
                cur["chassis_seen"] = cur.get("chassis_seen", 0) + 1
                continue
            # Peut contenir VIN1/VIN2/VIN3
            extracted = _split_vin_engine_line(raw_vins)
            if extracted and not cur["model"]:
                cur["vin_first"] = True
            # « Used excavator CAT345GC  2024 » juste avant « Serial Number: … » (15/12) :
            # modèle/année/type propres à ce châssis (plusieurs engins sur un B/L).
            _lab = cur.pop("pending_label", None)
            if _lab and _lab.get("model") and not cur["model"]:
                for _v in extracted:
                    cur.setdefault("vin_models", {})[_v] = _lab["model"]
                    if _lab["type"].upper() != _lab["model"]:      # ligne = code seul : type gardé
                        cur.setdefault("vin_types", {})[_v] = _lab["type"]
                    if _lab["year"]:
                        cur.setdefault("vin_years", {})[_v] = _lab["year"]
            cur["vins"].extend(extracted)
            # Les VIN suivants peuvent être listés ligne par ligne juste après
            # (« VIN NO:XXX » puis un châssis par ligne) : le bloc reste ouvert.
            in_vin_header = True
            cur["in_vin_block"] = True
            cur["vin_engine_paired"] = False
            continue

        # ── EN-TÊTE VIN (label seul ou "VIN NO.    ENGINE NO." en colonnes) ──
        # Détecte aussi le format "VIN NO.                    ENGINE NO." avec espaces
        _vin_hdr_match = _VIN_HEADER_RE.match(line_clean)
        if not _vin_hdr_match:
            # Variante : ligne commençant par VIN NO et contenant ENGINE NO après des espaces
            _vin_hdr_match = re.match(
                r"^\s*VIN\s*NO[\.：:.]?\s{2,}ENGINE\s+NO[\.：:.]?\s*$", line_clean, re.I
            )
        if not _vin_hdr_match and len(line_up) < 45 and re.search(r"\b(?:VIN|CHASSIS)\b", line_up) \
                and not re.search(r"\b[A-Z0-9]{17}\b", line_up) and not _VIN_INLINE_RE.search(line_clean):
            # Variantes d'en-tête : « VIN NO./ENGINE NO: », « VIN: ENGINE NO.: », « CHASSIS NO. ENGINE NO. »…
            _vin_hdr_match = True
        if _vin_hdr_match:
            in_vin_header = True
            cur["in_vin_block"] = True
            cur["vin_engine_paired"] = bool(re.search(r"ENGINE", line_up))
            continue

        # ── LIGNE DE VIN (suite de l'en-tête VIN) ───────────────────────────
        if in_vin_header and cur["in_vin_block"]:
            # Ignorer les lignes qui ressemblent à d'autres labels
            if re.match(r"\s*(?:ENGINE|SERIAL|BRAND|BUS\s+NO)", line_up) or any(kw in line_up for kw in
                   ["YEAR", "MODEL", "ENGINE NO:", "VIN NO:", "TRANSIT", "UNIT",
                    "PACKAGE", "DECK", "CARGO", "CARRIER", "COST", "RISK"]):
                in_vin_header = False
                cur["in_vin_block"] = False
            else:
                # Extraire tous les tokens alphanumériques (VIN + éventuellement ENGINE)
                tokens = [t for t in re.split(r"[\s/]+", line_clean)
                          if re.match(r'^[A-Z0-9]{10,22}$', t.upper()) and not t.isdigit()
                          and re.search(r"\d", t)]
                if tokens:
                    up = [t.upper() for t in tokens]
                    vins_17 = [t for t in up if len(t) == 17]  # châssis standard
                    if len(vins_17) >= 2 and len(line_clean.split("/")) < 3:
                        # Plusieurs châssis sur la même ligne : véhicules distincts, même
                        # si les n° moteur tout en chiffres ont été écartés des tokens.
                        cur["vins"].extend(vins_17)
                        cur["engines"].extend(t for t in up if len(t) != 17)
                    elif len(vins_17) == 1 and len(line_clean.split("/")) == 3:
                        # « MODELE/VIN/MOTEUR » (ex. SCT6703TRB53L/LFMHS5813CS010048/8432884)
                        _f = [p.strip().upper() for p in line_clean.split("/")]
                        cur["vins"].append(vins_17[0])
                        if _f[2]:
                            cur["engines"].append(_f[2])
                        if _f[0] != vins_17[0]:
                            cur.setdefault("vin_models", {})[vins_17[0]] = _f[0]
                    elif cur["vin_engine_paired"] and len(up) >= 4 and len(up) % 2 == 0:
                        # Plusieurs paires « VIN ENGINE » sur la même ligne
                        cur["vins"].extend(up[0::2])
                        cur["engines"].extend(up[1::2])
                    elif cur["vin_engine_paired"] and len(up) >= 2:
                        # Premier token = VIN, deuxième = ENGINE
                        cur["vins"].append(up[0])
                        cur["engines"].append(up[1])
                    elif len(vins_17) >= 2:
                        # Plusieurs châssis sur la même ligne (séparés par espace ou « / ») :
                        # tous sont des véhicules distincts, pas des doublons ni un n° moteur.
                        cur["vins"].extend(vins_17)
                        cur["engines"].extend(t for t in up if len(t) != 17)
                    else:
                        cur["vins"].append(up[0])
                        if len(up) > 1:
                            cur["engines"].append(up[1])
                    continue
                # Identifiant « composé » (ex. « XR710-001 H5MA50201 ») : la ligne entière
                # (« 1 PKG TOOLS » n'en est pas un : au moins un jeton lettres + chiffres de 5 car., 16/12)
                if (re.fullmatch(r"[A-Z0-9][A-Z0-9\- ]{7,28}", line_up.strip()) and re.search(r"\d", line_up)
                        and re.search(r"[A-Z]", line_up)
                        and any(len(t) >= 5 and re.search(r"\d", t) and re.search(r"[A-Z]", t) for t in line_up.split())
                        and not re.search(r"\b(?:PKGS?|PACKAGES?|TOOLS?|BOX(?:ES)?|SPARE|PARTS?|PCS)\b", line_up)
                        and not any(k in line_up for k in ("BSC", "PRODUCTION", "DATE", "ENGINE", "FREIGHT", "SHIPPED"))):
                    cur["vins"].append(re.sub(r"\s+", " ", line_up.strip()))
                    continue
                # Si aucun token VIN sur cette ligne → fin du bloc VIN
                in_vin_header = False
                cur["in_vin_block"] = False

        # ── TYPE DE VÉHICULE (première ligne significative du groupe) ────────
        # Ignorer les lignes BSC/COC/TRANSIT/quantité
        skip_patterns = ["BSC", "COC", "TRANSIT", "CARGO IN", "CARRIER",
                         "FREIGHT", "ON DECK", "AT THE COST", "BY CONSIGNEE",
                         "ABIDJAN", "COTE D", "IVOIRE", "RISK AND", "HS CODE", "HS:"]
        if ":" not in line_clean and not any(p in line_up for p in skip_patterns):
            _lab = _label_unite(line_clean)
            if _lab:
                cur["pending_label"] = _lab
            elif re.match(r"^\s*\d+\s*UNITS?\b", line_clean, re.I) or _VEHICULE_RE.search(line_clean):
                # nouveau libellé d'unité sans code (« 2 UNITS OIL TANK SEMI -TRAILER »)
                _t = re.sub(r"^\s*\d+\s*UNITS?\s+(?:OF\s+)?", "", line_clean, flags=re.I).strip()
                if len(_t) > 3 and re.search(r"[A-Z]{3}", _t.upper()):
                    cur["pending_label"] = {"type": _t, "model": "", "year": ""}
        if not cur["vehicle_type"] and not any(p in line_up for p in skip_patterns):
            # Ligne descriptive = type de véhicule (exclure les chiffres seuls)
            candidate = re.sub(r"^\d+\s+UNITS?\s+(?:OF\s+)?", "", line_clean, flags=re.I).strip()
            candidate = re.sub(r"^\d+\s+PACKAGES?.*$", "", candidate, flags=re.I).strip()
            candidate = re.sub(r"BSC#.*", "", candidate, flags=re.I).strip()
            if candidate and len(candidate) > 3:
                cur["vehicle_type"] = candidate
        elif not any(p in line_up for p in skip_patterns):
            _cand = re.sub(r"^\d+\s*(?:UNITS?|PKGS?|PACKAGES?)\s+(?:OF\s+)?", "", line_clean, flags=re.I).strip()
            if _cand and len(_cand) > 3 and ":" not in _cand:
                cur["last_desc"] = _cand

    # Dernier groupe
    if cur["model"] or cur["vins"] or cur["vehicle_type"]:
        groups.append(cur)

    # ── Calcul global YEAR (fallback si non trouvé dans un groupe) ──────────
    global_year_m = _YEAR_RE.search(desc)
    global_year = global_year_m.group(1) if global_year_m else ""

    # ── Construction des lignes de sortie ────────────────────────────────────
    result: list[dict] = []
    for g in groups:
        model = g["model"]
        year = g["year"] or global_year
        vtype = g["vehicle_type"]
        if not model and not g.get("vin_models"):
            # « 2 UNITS FR215F EXCAVATOR » : seul code de modèle de la ligne de type (15/12)
            model = _label_unite(vtype).get("model", "")
        # marque écrite sur la ligne du groupe d'abord (« 1UNIT FAW CARGO TRUCK MODEL:… » à côté d'un HOWO)
        brand = _extract_brand(g.get("tete", ""), "") or _extract_brand(vtype + " " + desc[:300], model)
        vins = g["vins"] or [""]  # au moins une ligne même sans VIN
        engines = g["engines"]
        if not engines and g.get("engines_ligne") and len(g["engines_ligne"]) == len(g["vins"]):
            engines = g["engines_ligne"]

        for i, vin in enumerate(vins):
            engine = g.get("vin_engines", {}).get(vin) or (engines[i] if i < len(engines) else "")
            result.append({
                "vehicle_type": g.get("vin_types", {}).get(vin) or vtype,
                "model": g.get("vin_models", {}).get(vin) or model,
                "year": g.get("vin_years", {}).get(vin) or year,
                "vin": vin,
                "engine": engine,
                "brand": (brand or _extract_brand("", g.get("vin_models", {}).get(vin, ""))
                          # préfixe de châssis inconnu de vehicle_models seulement (« FTC » LOVOL) :
                          # sinon vm.find_brand décide, comme avant
                          or ((lambda b: "" if b == "DIVERS" else b)(_extract_brand("", vin))
                              if vin and not vm._wmi(vin) else "")),
                "is_new": is_new,
                "transit_dest": transit_dest,
                "bsc": bsc,
                "coc": coc,
            })

    # ── Filet de sécurité : châssis (17 car. ISO) présents dans la description mais
    # non lus par les règles ci-dessus (étiquette collée « VINNO: », tableau, « & »…).
    _used = ({r["vin"] for r in result} | {e.upper() for g in groups for e in g["engines"]}
             | {g["model"].upper() for g in groups if g["model"]})   # un modèle peut faire 17 caractères
    _missing = []
    for t in re.findall(r"(?<![A-Z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Z0-9])", desc.upper()):
        if t not in _used and t not in _missing and re.search(r"\d", t) and re.search(r"[A-Z]", t):
            _missing.append(t)
    if _missing:
        _empty = [i for i, r in enumerate(result) if not r["vin"]]
        for t in _missing:
            if _empty:
                result[_empty.pop(0)]["vin"] = t
            else:
                base = dict(result[-1]) if result else {
                    "vehicle_type": "", "model": "", "year": global_year, "engine": "", "brand": "",
                    "is_new": is_new, "transit_dest": transit_dest, "bsc": bsc, "coc": coc}
                base.update({"vin": t, "engine": ""})
                result.append(base)

    # Un même châssis cité deux fois (« VIN NO.: X » puis « DETAILED CHASSIS NO.: X ») est
    # UN véhicule : doublon retiré (11/11, YT-ABJ : 10 véhicules comptés en double).
    _vus = set()
    result = [r for r in result if not r["vin"] or not (r["vin"] in _vus or _vus.add(r["vin"]))]

    # Engin identifié par un n° de série court, quand aucun châssis n'a été lu
    if len(result) == 1 and not result[0]["vin"]:
        _ser = _SERIAL_SHORT_RE.search(desc)
        if _ser:
            result[0]["vin"] = _ser.group(1).upper()

    # Si rien extrait, créer des lignes vides basées sur la quantité
    if not result:
        for _ in range(max(1, total_qty)):
            result.append({
                "vehicle_type": "",
                "model": "",
                "year": global_year,
                "vin": "",
                "engine": "",
                "brand": "",
                "is_new": is_new,
                "transit_dest": transit_dest,
                "bsc": bsc,
                "coc": coc,
            })

    return result


# ---------------------------------------------------------------------------
# Lecture du fichier source
# ---------------------------------------------------------------------------

_UNITES_ANNONCEES_RE = re.compile(r"\d+\s*(?:PKGS?|PACKAGES?)\s*[=(]\s*(\d+)\s*UNITS?", re.I)
_VEHICULE_RE = re.compile(r"TRUCK|TRACTOR|TRAILER|VEHICLE|\bBUS\b|\bCAR\b|\bSUV\b|\bVAN\b|PICK.?UP|"
                          r"EXCAVATOR|LOADER|DOZER|CRANE|ROLLER|GRADER|MIXER", re.I)


_PKG_UNITS_RE = re.compile(r"(\d+)\s*(?:PACKAGES?|PKGS?)\s*[=(（]?\s*(\d+)\s*UNITS?\b|^\s*(\d+)\s*UNITS?\b",
                           re.I | re.M)


def _blocs_packages(desc: str, n_vehicules: int, n_packages: int) -> list[tuple[int, int]]:
    """[(packages, véhicules)] par bloc, dans l'ordre des lignes du B/L. Un bloc avec
    moins de packages que de véhicules est un groupe (« 7 PACKAGES=21 UNITS »)."""
    blocs = [(int(m[1]), int(m[2])) if m[1] else (int(m[3]), int(m[3])) for m in _PKG_UNITS_RE.finditer(desc)]
    # Total du B/L répété en tête ou en fin de description
    if len(blocs) > 1 and blocs[0][1] == sum(b[1] for b in blocs[1:]):
        blocs = blocs[1:]
    if len(blocs) > 1 and blocs[-1][1] == sum(b[1] for b in blocs[:-1]):
        blocs = blocs[:-1]
    if sum(b[1] for b in blocs) == n_vehicules:
        return blocs
    # Rien d'exploitable : seuls le nombre de VIN et de packages déclarés parlent
    return [(n_packages, n_vehicules)] if 0 < n_packages < n_vehicules else []


def _colis_label(desc: str, n: int) -> str:
    """Nature des colis : « 28PACKAGES (28UNITS) SPARE PARTS » -> SPARE PARTS,
    « WITH 2 BOXES TOOLS » -> BOX TOOLS ; sinon à identifier par l'agent."""
    up = _clean(desc).upper()
    if re.search(r"\bWAGONS?\b", up):
        return "WAGON"
    m = re.search(r"\d+\s*PACKAGES?\s*\(\s*\d+\s*UNITS?\s*\)\s*([A-Z][A-Z \-]+)", up)
    if m:
        return m.group(1).strip()
    if re.search(rf"WITH\s+{n}\s+BOX(?:ES)?\s+TOOLS", up):
        return "BOX TOOLS"
    # « 1 PKG TOOLS », « 1PACKAGE TOOLS » (16/12, BAO MING)
    if re.search(rf"(?<!\d){n}\s*(?:PKGS?|PACKAGES?)\s+TOOLS?\b", up):
        return "BOX TOOLS"
    return "Colis a identifier"


def _classe_unite(type_vehicule: str, modele: str) -> str:
    """Famille d'unité pour repérer un B/L mélangé : REMORQUE, ENGIN, BUS, PORTEUR (camion,
    tracteur) ou AUTRE. Deux familles différentes sur un B/L -> volume non réparti."""
    t = f"{type_vehicule} {modele}".upper()
    if re.search(r"TRAILER|SEMI|REMORQUE", t) or re.match(r"^[A-Z]{2,4}9\d{3}", str(modele or "").upper()):
        return "REMORQUE"
    if re.search(r"EXCAVAT|LOADER|CRANE|DOZER|GRADER|ROLLER|FORKLIFT|COMPACTOR|BACKHOE|DRILL", t):
        return "ENGIN"
    if re.search(r"\bBUS\b|COACH", t):
        return "BUS"
    if re.search(r"TRUCK|TRACTOR|TIPPER|MIXER|TANKER", t):
        return "PORTEUR"
    return "AUTRE"


def _nom_client(consignee: str) -> str:
    """1re ligne utile du destinataire, sans étiquette : « Client » seul sur sa ligne,
    « NAME: SEKOU DOUCOURE », « Company name : PROPOSE SARL » (15/12)."""
    for l in str(consignee or "").splitlines():
        l = re.sub(r"^\s*(?:COMPANY\s+NAME|NAME|CONSIGNEE|CLIENT)\s*[:：]\s*", "", l, flags=re.I).strip()
        if l and l.upper() not in ("CLIENT", "CONSIGNEE", "NAME"):
            return l
    return ""


# B/L de marchandises diverses (acier, engrais, résine…) dans un manifeste à grue mixte :
# ni châssis, ni mot de véhicule/engin, ni étiquette d'unité -> hors pré-masque véhicules.
_ENGIN_RE = re.compile(r"\bUNITS?\b|\b(?:VIN|CHASSIS|ENGINE|MODELS?|SERIAL|PIN|YEAR)\b|ATTACHMENT|"
                       r"MOTOR|CYCLE|FORKLIFT|TIPPER|TANKER|DOZER|COMPACTOR|BACKHOE|EXCAVAT|MACHINE|"
                       r"HARVESTER|AMBULANCE|SPRINKLER|FLATBED|AERIAL|DUMPER", re.I)


def _excel_engine(file_bytes: bytes) -> str:
    """Moteur selon le contenu, pas l'extension : des « .xls » sont en réalité
    des .xlsx renommés (signature zip « PK », ex. manifest ZHE HAI)."""
    return "openpyxl" if file_bytes[:2] == b"PK" else "xlrd"


def _party_tags(cell: str) -> dict:
    """Colonne unique « SHIPPER & CONSIGNEE & NOTIFY » balisée <SH:> <CO:> <NO:>
    -> {'SH': 1re ligne, 'CO': ..., 'NO': ...}. {} si la cellule n'est pas balisée."""
    out = {}
    for m in re.finditer(r"<\s*(SH|CO|NO)\s*:?\s*>\s*(.*?)(?=<\s*(?:SH|CO|NO)\s*:?\s*>|\Z)", cell or "", re.S | re.I):
        lignes = [l.strip() for l in m.group(2).splitlines() if l.strip()]
        out[m.group(1).upper()] = lignes[0] if lignes else ""
    return out


def _read_attachments(file_bytes: bytes, filename: str) -> dict:
    """Feuilles « ATTACHMENT… » (liste N° / MODEL / VIN / ENGINE, en blocs de 4 colonnes
    répétés) → {B/L: [{'model','vin','engine'}, …]}. Le B/L est lu dans la feuille
    (« BL NO.:AY26296YABJ053/054 »). Renvoie {} si le classeur n'en a pas."""
    try:
        eng = _excel_engine(file_bytes)
        sheets = pd.read_excel(io.BytesIO(file_bytes), header=None, engine=eng, sheet_name=None)
    except Exception:
        return {}
    out: dict = {}
    for name, sh in list(sheets.items())[1:]:
        # « ATTACHMENT… » ou « <B/L>附件 » (附件 = pièce jointe, manifestes chinois)
        if not ("attach" in str(name).lower() or "附件" in str(name)) or sh.empty:
            continue
        head = " ".join(str(v) for v in sh.iloc[:5].to_numpy().ravel() if pd.notna(v))
        m_bl = re.search(r"B/?L\s*NO\.?\s*:\s*([A-Z0-9/\-]+)", head, re.I)
        if not m_bl:
            continue
        items = []
        for _, row in sh.iterrows():
            vals = list(row)
            for k in range(0, len(vals) - 3, 4):
                n, model, vin, eng_no = vals[k:k + 4]
                # n° de ligne numérique OU texte (« 1 » : cellules texte dans certains .xls)
                n_ok = (isinstance(n, (int, float)) and pd.notna(n)) or str(n).strip().isdigit()
                if n_ok and pd.notna(vin) and str(vin).strip():
                    items.append({"model": "" if pd.isna(model) else str(model).strip(),
                                  "vin": str(vin).strip().upper(),
                                  "engine": "" if pd.isna(eng_no) else str(eng_no).strip().upper()})
        if items:
            out[m_bl.group(1).strip()] = items
    return out


# ---------------------------------------------------------------------------
# Liste de cargaison « 卸港货单 » (ABIDJAN CGO LIST, Tianjin, 11/2026)
#   LP | DP | BL | cargo name | PCS | WEIGHT (tonnes) | VOLUME (m3) | TERM | RT, ligne « TTL »
#   Pas de navire, voyage ni destinataire. Marchandises diverses et engins mêlés.
# ---------------------------------------------------------------------------
_CGO_ENTETES = {"LP", "DP", "BL", "CARGO NAME", "PCS"}
_CGO_ETIQUETTE_RE = re.compile(r"^\s*(?:HS\s*(?:CODE)?|SERIAL|VIN|ENGINE|FREIGHT|CLEAN|SHIPPED|CARRIER|CONSIGNEE|"
                               r"TOTAL|N\.?W|G\.?W|COLOR|COLOUR|YEAR|HOUR|MFG|BRAND|MODELS?)\b", re.I)
# valeur sur la même ligne et avec un chiffre (« VIN NO: ENGINE NO: » est un en-tête de liste)
_CGO_SERIE_RE = re.compile(r"(?:SERIAL[ \t]*(?:NUMBER|NO\.?)?|VIN(?:[ \t]*NO\.?)?|S/N)[ \t]*[:：][ \t]*(?=[A-Z\-]*\d)([A-Z0-9][A-Z0-9\-]{5,})", re.I)
_CGO_VIN_RE = re.compile(r"\b([A-HJ-NPR-Z0-9]{17})\b")
_CGO_MOTEUR_RE = re.compile(r"ENGINE[ \t]*(?:NUMBER|NO\.?)?[ \t]*[:：][ \t]*(?=[A-Z\-]*\d)([A-Z0-9][A-Z0-9\-]{4,})", re.I)
_CGO_MODELE_RE = re.compile(r"\bMODELS?\s*[:：]?\s*([A-Z0-9][A-Z0-9\-/.]{2,})", re.I)
_CGO_ANNEE_RE = re.compile(r"(?:\bYEAR\s*[:：]\s*|MFG\.?\s*DATE\s*[:：]?\s*)((?:19|20)\d{2})", re.I)
_CGO_QTE_RE = re.compile(r"^\s*(\d+)\s*UNITS?\b", re.I)
_CGO_CODE_RE = re.compile(r"^(?=.*\d)(?=.*[A-Z])[A-Z]{1,5}\d[A-Z0-9\-]{1,14}$")
_CGO_NON_CODE_RE = re.compile(r"TON|AXLE|UNITS?$", re.I)
_CGO_TRANSIT_RE = re.compile(r"TRANSIT\s+(?:FROM\s+ABIDJAN[^\n]*?\s)?TO\s+([A-Z][A-Z \-]+)", re.I)
_CGO_MARQUES = ["KOMATSU", "CATERPILLAR", "ZOOMLION", "SHANTUI", "LOVOL", "HOWO", "ZHONGTONG", "SINOTRUK",
                "SHACMAN", "SANY", "XCMG", "LIUGONG", "SDLG", "FOTON", "DONGFENG", "YUTONG", "CHENGLI"]


def _cgo_marque(texte: str, code: str, vin: str) -> str:
    up = texte.upper()
    for b in _CGO_MARQUES:
        if re.search(rf"(?<![A-Z]){b}(?![A-Z])", up):
            return b
    if re.match(r"CAT", code or "") or (vin or "").startswith("CAT"):
        return "CATERPILLAR"
    if (vin or "").startswith("KMT"):
        return "KOMATSU"
    return _extract_brand(texte, vin or code) or vm.find_brand(texte, "", [vin] if vin else None) or ""


def _cgo_unites(desc: str, pcs: int) -> list[dict]:
    """Engins d'un B/L : un bloc par ligne de type (« Used excavator CAT345GC »), avec ses séries,
    son modèle et son année. -> [{type, modele, vin, moteur, annee, marque, etat}] (une entrée par unité)."""
    lignes = [l.strip() for l in str(desc).split("\n") if l.strip()]
    blocs = []
    for l in lignes:
        if "SPARE PART" in l.upper():
            continue
        if _VEHICULE_RE.search(l) and not _CGO_ETIQUETTE_RE.match(l):
            blocs.append({"type": l, "txt": [l]})
        elif blocs:
            blocs[-1]["txt"].append(l)
    unites = []
    for b in blocs:
        txt = "\n".join(b["txt"])
        series = [m.group(1).upper() for m in _CGO_SERIE_RE.finditer(txt)]
        series += [v for v in _CGO_VIN_RE.findall(txt.upper()) if v not in series and re.search(r"\d", v)
                   and not re.fullmatch(r"\d+", v)]
        moteurs = [m.group(1).upper() for m in _CGO_MOTEUR_RE.finditer(txt)]
        if not moteurs:     # « FTC003RHKTW556681 6P26F022576 » : VIN puis n° moteur
            moteurs = [m.group(2) for m in re.finditer(r"\b([A-HJ-NPR-Z0-9]{17})\s+([A-Z0-9]{6,})\b", txt.upper())]
        m_mod = _CGO_MODELE_RE.search(txt)
        type_up = re.sub(r"^\s*\d+\s*UNITS?\s*", "", b["type"].upper())
        codes = [t for t in re.split(r"[\s/,]+", type_up) if _CGO_CODE_RE.match(t) and not _CGO_NON_CODE_RE.search(t)]
        if not codes and len(b["txt"]) > 1 and _CGO_CODE_RE.match(b["txt"][1].upper().strip()):
            codes = [b["txt"][1].upper().strip()]                     # « LOW BED TRAILER / SDX60LB4E »
        code = (m_mod.group(1).upper() if m_mod else (codes[0] if codes else ""))
        libelle = type_up
        for t in codes + ["USED", "NEW", "WITH ACCESSORIES"] + _CGO_MARQUES:
            libelle = re.sub(rf"(?<![A-Z0-9]){re.escape(t)}(?![A-Z0-9])", " ", libelle)
        libelle = re.sub(r"\bWITH\b.*$", "", libelle)
        libelle = re.sub(r"\s+", " ", libelle).strip(" -,.")
        marque = _cgo_marque(txt, code, series[0] if series else "")
        if not marque and re.match(r"CLW?\d", code):
            marque = "CHENGLI"                                          # code GB 9417 « CL5250JSQ6CG »
        modele_code = re.sub(r"^CAT(?=\d)", "", code) if marque == "CATERPILLAR" else code
        modele = f"{modele_code} {libelle}".strip()
        m_an = _CGO_ANNEE_RE.search(txt)
        etat = "Usager" if _USED_RE.search(txt) else ("Neuf" if _NEW_RE.search(txt) else "")
        m_q = _CGO_QTE_RE.match(b["type"])
        n = len(series) or (int(m_q.group(1)) if m_q else 1)
        for k in range(n):
            unites.append({"type": libelle, "modele": modele, "vin": series[k] if k < len(series) else "",
                           "moteur": moteurs[k] if k < len(moteurs) else "", "annee": m_an.group(1) if m_an else "",
                           "marque": marque, "etat": etat, "_explicite": bool(series or m_q)})
    # un seul type sans série ni quantité écrite : PCS unités (« USED DUMP TRUCK », 2 PCS)
    if len(blocs) == 1 and unites and not unites[0]["_explicite"] and pcs > 1:
        unites = [dict(unites[0]) for _ in range(pcs)]
    if unites and all(not u["etat"] for u in unites) and _USED_RE.search(desc):
        for u in unites:
            u["etat"] = "Usager"
    return unites


def _cgo_nature(desc: str) -> str:
    """Nature d'une marchandise diverse : « NAME OF GOODS: … » sinon 1re ligne utile,
    sans poids ni mentions (« NET WEIGHT:306.8MT », « FREIGHT PREPAID »)."""
    m = re.search(r"NAME\s+OF\s+GOODS\s*[:：]\s*([^\n|]+)", str(desc), re.I)
    lignes = [m.group(1)] if m else [l for l in str(desc).split("\n")
                                     if l.strip() and not _CGO_ETIQUETTE_RE.match(l)
                                     and not re.match(r"\s*NUMBER\s+OF\b", l, re.I)]
    lib = re.split(r"\b(?:TOTAL|NET\s+WEIGHT|N\.\s*W|G\.\s*W|FREIGHT|CLEAN|CARGO\s+IN\s+TRANSIT)\b|,",
                   lignes[0] if lignes else "", maxsplit=1, flags=re.I)[0]
    return re.sub(r"\s+", " ", lib).strip(" :-.").upper()[:60] or "Colis a identifier"


def _cgo_transit(desc: str) -> str:
    m = _CGO_TRANSIT_RE.search(str(desc))
    if not m:
        return ""
    dest = re.split(r"[,\n]|\s+(?:AT|CARRIER|BY|VIA)\b", m.group(1), maxsplit=1, flags=re.I)[0]
    return re.sub(r"\s+", " ", dest).strip(" -.").upper()


def _parse_cgo_list(df: pd.DataFrame, columns: list, header_global: dict) -> pd.DataFrame:
    """Une ligne par engin (châssis vide s'il n'est pas écrit) ; colis en plus des engins et
    marchandises diverses : une ligne Colis par colis (décision du 25/11), poids réparti."""
    idx = {str(c).strip().upper(): i for i, c in enumerate(columns)}

    def cell(row, nom):
        i = idx.get(nom)
        v = row.iloc[i] if i is not None and i < len(row) else None
        return "" if v is None or (isinstance(v, float) and pd.isna(v)) else str(v).strip()

    def num(v):
        try:
            return float(str(v).replace(",", "").replace(" ", ""))
        except (TypeError, ValueError):
            return None

    rows_out, avert, nbre = [], [], 0
    tot_pcs = tot_w = tot_v = 0.0
    ttl = None
    for _, row in df.iterrows():
        bl, desc = cell(row, "BL"), cell(row, "CARGO NAME")
        if not bl or bl.upper() in ("NONE", "NAN"):
            if desc.upper().startswith(("TTL", "TOTAL")):
                ttl = (num(cell(row, "PCS")), num(cell(row, "WEIGHT")), num(cell(row, "VOLUME")))
            continue
        pcs_f = num(cell(row, "PCS"))
        pcs = int(pcs_f) if pcs_f else 1
        w_t, vol = num(cell(row, "WEIGHT")), num(cell(row, "VOLUME"))
        tot_pcs += pcs
        tot_w += w_t or 0
        tot_v += vol or 0
        poids = round(w_t * 1000) if w_t else None          # WEIGHT en tonnes
        pol, pod = cell(row, "LP").upper(), (cell(row, "DP").upper() or "ABIDJAN")
        header_global.setdefault("pol", pol)
        transit = _cgo_transit(desc)
        nature_bl, a_verifier = flux_rules.nature_from_destination(transit)
        dest = transit or pod
        unites = _cgo_unites(desc, pcs)
        n_colis = max(pcs - len(unites), 0)
        if len(unites) > pcs:
            avert.append(f"B/L {bl} : {len(unites)} engins lus pour {pcs} PCS — vérifier.")
        base = {"MODE DE TRANSPORT": "", "ESCALE TETRAX": "", "NATURE BL": nature_bl, "POL TETRAX": pol,
                "POD TETRAX": pod, "FINAL DESTINATION TETRAX": dest, "BL": bl, "ESCALE IPAKI": "",
                "POL IPAKI": "", "POD IPAKI": "", "FINAL DESTINATION IPAKI": dest,
                "TYPE D'ACTION": "IMPORT" if nature_bl == "Import" else "TRANSBO", "CLIENT": "",
                "_BL_SOURCE": bl, "_SHIPPER": ""}
        obs0 = [f"TRANSIT VERS {transit}"] if transit else []
        if a_verifier:
            obs0.append("TRANSBO A VERIFIER")
        # Poids et volume du B/L répartis sur les engins (s'il y en a), sinon sur les colis
        porteurs = len(unites) or pcs
        pw = [round(poids / porteurs) if poids else None] * porteurs
        if poids and porteurs > 1:
            pw[-1] = poids - sum(pw[:-1])
        pv = round(vol / porteurs, 3) if vol else None
        for k, u in enumerate(unites):
            nbre += 1
            size = "" if not pv else ("C" if pv < 15 else ("V" if pv <= 50 else "T"))
            obs = list(obs0)
            if n_colis:
                obs.append(f"poids du B/L incluant {n_colis} colis, a detailler")
            if not u["vin"]:
                obs.append("chassis absent du manifeste - a completer")
            marque = u["marque"]
            rows_out.append({**base, "NBRE": nbre, "POIDS TETRAX (KG)": pw[k] or "", "TYPE / TAILLE": size,
                             "VOLUME TETRAX": pv or "", "MARQUE": marque, "MODELE": u["modele"],
                             "MARQUE & MODELE": f"{marque} {u['modele']}".strip(),
                             "ETAT": {"Neuf": "VEHICULES NEUFS, VOITURES NEUVES, CAMION",
                                      "Usager": "VEHICULES USAGES,VOITURES OCCASIONS"}.get(u["etat"], ""),
                             "ANNEE DE FABRICATION": u["annee"], "CHÂSSIS": u["vin"],
                             "POIDS IPAKI (TON)": round(pw[k] / 1000, 3) if pw[k] else "", "VOLUME": pv,
                             "BLItem YardItemCode": f"VEH {'< 15m3' if size == 'C' else '> 15m3'}",
                             "CATEGORIE": "Vehicule", "OBSERVATION": " | ".join(obs),
                             "_VEHICLE_TYPE": u["type"], "_ENGINE_NO": u["moteur"]})
        if n_colis:
            # colis en plus des engins : sans poids (compris dans le B/L) ; marchandises diverses :
            # poids et volume du B/L répartis
            lib = _colis_label(desc, n_colis) if unites else _cgo_nature(desc)
            if unites and lib.lower().startswith("colis"):
                # PCS en plus des engins (godets, outils, pièces) : accessoires des engins -> EPM/ACCESSORIES
                lib = "ACCESSORIES"
            for k in range(n_colis):
                nbre += 1
                pk = None if unites else pw[k]
                rows_out.append({**base, "NBRE": nbre, "POIDS TETRAX (KG)": pk or "", "TYPE / TAILLE": "",
                                 "VOLUME TETRAX": "" if unites else (pv or ""), "MARQUE": "", "MODELE": lib,
                                 "MARQUE & MODELE": lib, "ETAT": "", "ANNEE DE FABRICATION": "", "CHÂSSIS": "",
                                 "POIDS IPAKI (TON)": round(pk / 1000, 3) if pk else "",
                                 "VOLUME": "" if unites else (pv or ""), "BLItem YardItemCode": "", "CATEGORIE": "Colis",
                                 "OBSERVATION": " | ".join(obs0 + ["colis sans chassis - poids compris dans le B/L"
                                                                   if unites else "colis sans chassis"]),
                                 "_VEHICLE_TYPE": "", "_ENGINE_NO": ""})
    if ttl:
        for lib, lu, annonce in (("colis", tot_pcs, ttl[0]), ("poids (t)", tot_w, ttl[1]), ("volume (m3)", tot_v, ttl[2])):
            if annonce is not None and abs(lu - annonce) > 0.01:
                avert.append(f"Total {lib} annoncé {annonce:,.3f}, {lu:,.3f} lu sur les lignes : ligne manquante ?")
    avert.insert(0, "Liste de cargaison sans navire, voyage ni destinataire : à compléter (navire et voyage "
                    "à saisir, colonne Client vide). Poids lus en tonnes.")
    out = pd.DataFrame(rows_out)
    if not out.empty:
        cat = out.pop("CATEGORIE")
        out.insert(out.columns.get_loc("CLIENT"), "CATEGORIE", cat)
    out.attrs["navire"] = header_global.get("navire", "")
    out.attrs["voyage"] = header_global.get("voyage", "")
    out.attrs["avertissements"] = avert
    out.attrs["format"] = "cgo"
    return out


def parse_crane_manifest(file_bytes: bytes, filename: str) -> pd.DataFrame:
    """Lit un manifest navire à grue Excel et retourne un DataFrame normalisé."""
    try:
        raw = pd.read_excel(io.BytesIO(file_bytes), header=None, engine=_excel_engine(file_bytes))
    except Exception as e:
        raise ValueError(f"Impossible de lire '{filename}' : fichier illisible ou format non reconnu.") from e

    if raw.empty:
        raise ValueError(f"Fichier vide : {filename}")

    # Infos de l'en-tête globale (navire, voyage, POL, POD)
    header_global = {}
    for i in range(min(5, len(raw))):
        row_text = " ".join(str(v) for v in raw.iloc[i] if pd.notna(v))
        m_ship = re.search(r"SHIP'?S?\s+NAME[^:]*:\s*(.+?)(?=\s+LOADING\s+PORT|\s{2,}|$)", row_text, re.I)
        if m_ship:
            # Ex : "21 Coral V.26140" → navire = "21 Coral", voyage = "V.26140"
            parts = m_ship.group(1).strip().split()
            # Le code voyage contient souvent un point ou une lettre suivie de chiffres
            voyage_tokens = [p for p in parts if re.search(r'[A-Z]\.\d+|\d{4,}', p, re.I)]
            header_global["voyage"] = voyage_tokens[-1] if voyage_tokens else parts[-1]
            _v = voyage_tokens[-1] if voyage_tokens else None
            # Navire = mots latins hors code voyage (le nom chinois est ignoré)
            header_global["navire"] = " ".join(
                p for p in parts if p != _v and p.isascii()) or " ".join(parts)

        # Variante « NAME OF SHIP & VOYAGE: ZHE HAI 526/26371 »
        m_ship2 = re.search(r"NAME\s+OF\s+SHIP\s*&\s*VOYAGE\s*:\s*(.+?)\s*/\s*(\S+)", row_text, re.I)
        if m_ship2:
            header_global["navire"] = m_ship2.group(1).strip().upper()
            header_global["voyage"] = m_ship2.group(2).strip()
        m_pol2 = re.search(r"PORT\s+OF\s+LOADING\s*:\s*(.+?)(?=\s+PORT\s+OF|\s{2,}|$)", row_text, re.I)
        if m_pol2:
            header_global["pol"] = m_pol2.group(1).strip().upper()
        m_pod2 = re.search(r"PORT\s+OF\s+DISCHARGE(?:\s*PORT)?\s*:\s*(.+?)(?=\s+PORT\s+OF|\s{2,}|$)", row_text, re.I)
        if m_pod2:
            header_global["pod"] = m_pod2.group(1).strip().upper()

        m_pol = re.search(r"LOADING\s+PORT\s*:\s*(.+?)(?=\s+DISCHARGE\s+PORT|\s{2,}|$)", row_text, re.I)
        if m_pol:
            # « TIANJIN, CHINA » -> TIANJIN (le pays n'est pas un port) — 15/12
            header_global["pol"] = m_pol.group(1).split(",")[0].strip()

        m_pod = re.search(r"DISCHARGE\s+PORT[^:]*:\s*(.+?)(?:\s{2,}|$)", row_text, re.I)
        if m_pod:
            header_global["pod"] = m_pod.group(1).split(",")[0].strip()

        # « MANIFEST-MV BAO KUN YUAN » (titre seul, sans voyage) — 15/12
        m_mv = re.match(r"^\s*MANIFEST\s*[-–:]?\s*M\.?/?V\.?\s+([A-Z][A-Z0-9 .'-]+?)\s*$", row_text, re.I)
        if m_mv and "navire" not in header_global:
            header_global["navire"] = m_mv.group(1).strip().upper()
            header_global.setdefault("voyage", "")

    if "navire" not in header_global:
        # Nouveau format (sans ligne « SHIP'S NAME ») : navire/voyage tirés du nom
        # du fichier, ex. « MANIFEST__EASTERN_EDELWEISS_V.106764_VEHICULES.XLSX »
        m_fn = re.search(r"MANIFEST\w*?[_\s]+(.+?)[_\s]+(V\.?\s?\d+)", filename, re.I)
        if m_fn:
            header_global["navire"] = re.sub(r"[_\s]+", " ", m_fn.group(1)).strip().upper()
            header_global["voyage"] = m_fn.group(2).upper().replace(" ", "")

    # Détection de la ligne d'en-tête des données
    header_row = _find_header(raw)
    columns = [str(v).strip() if pd.notna(v) else f"_c{i}"
               for i, v in enumerate(raw.iloc[header_row])]
    df = raw.iloc[header_row + 1:].copy()
    df.columns = columns
    df = df.dropna(how="all").reset_index(drop=True)

    # Liste de cargaison chinoise « 卸港货单 » (LP / DP / BL / cargo name / PCS / WEIGHT t)
    if _CGO_ENTETES <= {str(c).strip().upper() for c in columns}:
        return _parse_cgo_list(df, columns, header_global)

    # Index des colonnes utiles
    col_bl = _find_col_idx(columns, "bl")
    if col_bl is None:
        # sans colonne B/L, toutes les lignes seraient ignorées sans message (0 ligne)
        raise ValueError(f"colonne N° de B/L introuvable dans '{filename}' "
                         f"(en-têtes lus : {', '.join(c for c in columns if not c.startswith('_c'))[:200]}).")
    col_qty = _find_col_idx(columns, "qty")
    col_desc = _find_col_idx(columns, "desc")
    col_weight = _find_col_idx(columns, "weight")
    col_volume = _find_col_idx(columns, "volume")
    col_consignee = _find_col_idx(columns, "consignee")
    col_shipper = _find_col_idx(columns, "shipper")
    col_wunit = _find_col_idx(columns, "weight_unit")   # « MT/KGS » (nouveau format)
    col_loading = _find_col_idx(columns, "loading")      # « Loading Port » par ligne (nouveau format)
    # Format « Bill of Lading No. / Gross Weight » SANS unité ni colonne MT/KGS
    # (ex. EASTERN EDELWEISS) : le poids est en TONNES (7.33 pour un camion,
    # 628.725 pour 39 wagons). Les autres formats gardent leur unité d'origine
    # (ex. Metsovo « G.WEIGHT IN KGS » = kg) : règle limitée à cet en-tête exact.
    _wcol_l = str(columns[col_weight]).lower().strip() if col_weight is not None else ""
    weight_in_tonnes = (col_wunit is None and _wcol_l.startswith("gross weight")
                        and "kg" not in _wcol_l and "公斤" not in _wcol_l)

    def _get_cell(row, col_idx):
        if col_idx is None or col_idx >= len(row):
            return ""
        v = row.iloc[col_idx]
        return "" if (v is None or (isinstance(v, float) and pd.isna(v))) else str(v).strip()

    rows_out = []
    nbre = 0
    attachments = _read_attachments(file_bytes, filename)

    for _, row in df.iterrows():
        bl = _get_cell(row, col_bl)
        if not bl or bl.lower() in ("nan", "total:", "total", "") or bl.lower().startswith("sub total"):
            continue

        qty_raw = _get_cell(row, col_qty)
        try:
            total_qty = int(float(qty_raw)) if qty_raw else 1
        except (ValueError, TypeError):
            total_qty = 1

        desc = _get_cell(row, col_desc)
        total_weight_str = _get_cell(row, col_weight)
        total_volume_str = _get_cell(row, col_volume)
        consignee_raw = _get_cell(row, col_consignee)
        shipper_raw = _get_cell(row, col_shipper)

        if "pol" not in header_global and col_loading is not None:
            _pol_row = _get_cell(row, col_loading)
            if _pol_row:
                header_global["pol"] = _pol_row

        # Poids / volume bruts — None si absent (évite les 0.0 fictifs dans l'export)
        try:
            _w = float(str(total_weight_str).replace(",", "").replace(" ", ""))
            # Nouveau format : colonne « MT/KGS » = unité du poids (MT → kg)
            if (col_wunit is not None and _get_cell(row, col_wunit).upper() == "MT") or weight_in_tonnes:
                _w *= 1000
            total_weight = _w if _w > 0 else None
        except (ValueError, TypeError):
            total_weight = None
        try:
            _v = float(str(total_volume_str).replace(",", "").replace(" ", ""))
            total_volume = _v if _v > 0 else None
        except (ValueError, TypeError):
            total_volume = None

        # Client = première ligne du consignee (avant le retour à la ligne)
        _tags = _party_tags(consignee_raw)
        client = _tags.get("CO") or _nom_client(consignee_raw)
        if _tags:
            shipper_raw = _tags.get("SH", "")

        # Parse la DESCRIPTION
        vehicles = _parse_description(desc, total_qty)
        # Marque écrite « BRAND: BOLI » (une seule sur le B/L) : prime sur toute déduction (16/12)
        _brands_ecrites = {b.upper() for b in re.findall(r"\bBRAND\s*[:：]\s*([A-Z][A-Z0-9\-]{1,20})", _clean(desc), re.I)}
        _marque_ecrite = next(iter(_brands_ecrites)) if len(_brands_ecrites) == 1 else ""
        # Châssis listés dans une feuille ATTACHMENT (« SEE THE ATTACHMENT ») : 1 véhicule par ligne
        _att = attachments.get(bl)
        if _att and "ATTACHMENT" in desc.upper():
            _tpl = vehicles[0] if vehicles else {}
            vehicles = [{**{"vehicle_type": "", "year": "", "brand": "", "is_new": None,
                            "transit_dest": "", "bsc": "", "coc": ""}, **_tpl,
                         "model": a_["model"], "vin": a_["vin"], "engine": a_["engine"]}
                        for a_ in _att]
        n_vehicles = len(vehicles)
        _shipper_nom = shipper_raw.split("\n")[0].strip() if shipper_raw else ""
        # Colis en plus des véhicules (« 29 PACKAGES » : 1 camion + 28 pièces) : signalés
        _unite = _get_cell(row, col_qty + 1).upper() if col_qty is not None else ""
        _en_colis = _unite.startswith(("PACKAGE", "PKG"))
        _n_colis = total_qty - n_vehicles if _en_colis else 0
        _obs_colis = (f"poids du B/L incluant {_n_colis} colis, a detailler" if _n_colis > 0 else "")
        _debut_bl = len(rows_out)

        for v in vehicles:
            nbre += 1

            # Poids et volume par unité — chercher d'abord dans la desc
            # Pattern : "1 UNIT/11520KGS/79.54CBM" ou "11520 KGS"
            unit_weight: float | None = None
            unit_volume: float | None = None
            w_in_desc = re.search(r"(\d[\d,\.]+)\s*KGS?", v["vehicle_type"] + desc[:500], re.I)
            vol_in_desc = re.search(r"(\d[\d\.]+)\s*CBM", v["vehicle_type"] + desc[:500], re.I)
            if w_in_desc and n_vehicles == 1:
                try:
                    _wv = float(w_in_desc.group(1).replace(",", ""))
                    if _wv > 0:
                        unit_weight = _wv
                except ValueError:
                    pass
            if vol_in_desc and n_vehicles == 1:
                try:
                    _vv = float(vol_in_desc.group(1).replace(",", ""))
                    if _vv > 0:
                        unit_volume = _vv
                except ValueError:
                    pass

            # Fallback : division équitable du total BL
            if unit_weight is None and total_weight is not None and n_vehicles > 0:
                unit_weight = round(total_weight / n_vehicles, 1)
            if unit_volume is None and total_volume is not None and n_vehicles > 0:
                unit_volume = round(total_volume / n_vehicles, 3)

            # TYPE/TAILLE : C < 15m³, V 15-50m³, T > 50m³
            # "" si volume inconnu (ne pas classifier arbitrairement en T)
            if unit_volume is not None and unit_volume > 0:
                if unit_volume < 15:
                    size_type = "C"
                elif unit_volume <= 50:
                    size_type = "V"
                else:
                    size_type = "T"
            else:
                size_type = ""  # volume inconnu → à compléter manuellement

            # ETAT
            if v["is_new"] is True:
                etat = "VEHICULES NEUFS, VOITURES NEUVES, CAMION"
            elif v["is_new"] is False:
                etat = "VEHICULES USAGES,VOITURES OCCASIONS"
            else:
                etat = ""

            # NATURE BL : Import si destination = POD, Transbo si autre pays
            pod_city = (header_global.get("pod") or "ABIDJAN").upper()
            transit = v["transit_dest"].upper()
            # Règles centrales (flux_rules) : pays enclavé = Import (hinterland
            # routier) ; autre pays étranger = Transbo « à vérifier ».
            nature_bl, a_verifier = flux_rules.nature_from_destination(transit)

            # DESTINATION FINALE
            dest_finale = v["transit_dest"] if v["transit_dest"] else (header_global.get("pod") or "ABIDJAN")

            # MARQUE & MODELE
            marque = v["brand"] or vm.find_brand(desc, _shipper_nom, [v["vin"]] if v["vin"] else None)
            modele = v["model"]
            marque_modele = f"{marque} {modele}".strip() if marque else modele

            # OBSERVATION
            obs_parts = []
            if v["bsc"]:
                obs_parts.append(f"BSC#{v['bsc']}")
            if v["coc"]:
                obs_parts.append(f"COC#{v['coc']}")
            if v["transit_dest"]:
                obs_parts.append(f"TRANSIT VERS {v['transit_dest']}")
            if a_verifier:
                obs_parts.append("TRANSBO A VERIFIER")
            if _obs_colis:
                obs_parts.append(_obs_colis)
            observation = " | ".join(obs_parts)

            # Poids IPAKI en tonnes
            poids_ton = round(unit_weight / 1000, 3) if unit_weight else ""

            rows_out.append({
                "NBRE":                         nbre,
                "MODE DE TRANSPORT":            "",
                "ESCALE TETRAX":                "",
                "NATURE BL":                    nature_bl,
                "POL TETRAX":                   header_global.get("pol", ""),
                "POD TETRAX":                   pod_city,
                "FINAL DESTINATION TETRAX":     dest_finale,
                "POIDS TETRAX (KG)":            int(round(unit_weight)) if unit_weight else "",
                "TYPE / TAILLE":                size_type,
                "VOLUME TETRAX":                unit_volume if unit_volume else "",
                "BL":                           bl,
                "ESCALE IPAKI":                 "",
                "POL IPAKI":                    "",
                "POD IPAKI":                    "",
                "FINAL DESTINATION IPAKI":      dest_finale,
                "MARQUE":                       marque,
                "MODELE":                       modele,
                "MARQUE & MODELE":              marque_modele,
                "ETAT":                         etat,
                "ANNEE DE FABRICATION":         v["year"],
                "CHÂSSIS":                      v["vin"],
                "TYPE D'ACTION":               "IMPORT" if nature_bl == "Import" else "TRANSBO",
                "POIDS IPAKI (TON)":            poids_ton,
                "VOLUME":                       unit_volume,
                "BLItem YardItemCode":          f"VEH {'< 15m3' if size_type == 'C' else '> 15m3'}",
                "CLIENT":                       client,
                "OBSERVATION":                  observation,
                # Colonnes d'aide (masquables)
                "_BL_SOURCE":                   bl,
                "_VEHICLE_TYPE":                v["vehicle_type"],
                "_ENGINE_NO":                   v["engine"],
                "_SHIPPER":                     _shipper_nom,
                "_MARQUE_ECRITE":               _marque_ecrite,
            })

        _bl_rows = rows_out[_debut_bl:]
        _a_vin = any(r["CHÂSSIS"] for r in _bl_rows)
        # « 45 PKGS (90 UNITS) », « 7 PACKAGES=21 UNITS » : unités réelles annoncées
        _cible = sum(int(u) for u in _UNITES_ANNONCEES_RE.findall(desc)) or total_qty
        if _en_colis and _a_vin:
            # B/L avec VIN : un groupe sans VIN ni mot de véhicule est un colis
            # (« 1PKG BREAKER » à côté d'une pelle), pas un véhicule.
            for r in _bl_rows:
                if not r["CHÂSSIS"] and not _VEHICULE_RE.search(f'{r["_VEHICLE_TYPE"]} {r["MODELE"]}'):
                    r.update({"CATEGORIE": "Colis", "MARQUE": "", "ETAT": "", "ANNEE DE FABRICATION": "",
                              "POIDS TETRAX (KG)": "", "POIDS IPAKI (TON)": "", "VOLUME TETRAX": "",
                              "VOLUME": "", "TYPE / TAILLE": "", "BLItem YardItemCode": "",
                              "OBSERVATION": "colis sans chassis - poids compris dans le B/L"})
        elif not _en_colis and not _a_vin and not _VEHICULE_RE.search(desc) and not _ENGIN_RE.search(desc):
            # Marchandise diverse (15/12, BAO KUN YUAN : 31 B/L acier/engrais/résine) :
            # une ligne Colis par B/L, poids du B/L, hors pré-masque véhicules.
            _lib0 = next((l for l in (re.sub(r"^\s*NAME\s+OF\s+GOODS\s*:\s*", "", x, flags=re.I).strip()
                                      for x in _clean(desc).splitlines()) if l), "Marchandise")[:60]
            del rows_out[_debut_bl + 1:]
            _bl_rows = rows_out[_debut_bl:]
            nbre = _bl_rows[0]["NBRE"] if _bl_rows else nbre
            for r in _bl_rows:
                r.update({"CATEGORIE": "Colis", "MARQUE": "", "ETAT": "", "MODELE": _lib0,
                          "MARQUE & MODELE": _lib0, "ANNEE DE FABRICATION": "", "CHÂSSIS": "",
                          "POIDS TETRAX (KG)": int(round(total_weight)) if total_weight else "",
                          "POIDS IPAKI (TON)": round(total_weight / 1000, 3) if total_weight else "",
                          "VOLUME TETRAX": total_volume or "", "VOLUME": total_volume or "",
                          "TYPE / TAILLE": "", "BLItem YardItemCode": "",
                          "OBSERVATION": "marchandise diverse (hors vehicules)"})
        elif _en_colis and not _a_vin and not _VEHICULE_RE.search(desc):
            # B/L sans VIN ni véhicule décrit (wagons, pièces...) : tout est colis
            _lib0 = _colis_label(desc, total_qty)
            for r in _bl_rows:
                r.update({"CATEGORIE": "Colis", "MARQUE": "", "ETAT": "", "MODELE": _lib0,
                          "MARQUE & MODELE": _lib0, "OBSERVATION": "colis sans chassis"})
        elif _en_colis and not _a_vin and len(_bl_rows) < _cible:
            # VIN absents (« SEE ATTACHMENT ») : les colis déclarés sont bien des
            # véhicules, à compléter, pas des colis.
            for r in _bl_rows:
                r["OBSERVATION"] = "chassis absent du manifeste (piece jointe ?) - a completer"
            while len(rows_out) - _debut_bl < _cible:
                nbre += 1
                rows_out.append({**rows_out[-1], "NBRE": nbre})
            _bl_rows = rows_out[_debut_bl:]
            _kg = round(total_weight / _cible) if total_weight else ""
            _vol = round(total_volume / _cible, 3) if total_volume else ""
            for r in _bl_rows:
                r.update({"POIDS TETRAX (KG)": _kg, "VOLUME": _vol})
            _n_colis = 0

        # Colis en plus des véhicules : leurs lignes, sans poids (compris dans le B/L)
        if _n_colis > 0 and rows_out[_debut_bl:]:
            _lib = _colis_label(desc, _n_colis)
            for _ in range(_n_colis):
                nbre += 1
                rows_out.append({**rows_out[-1], "NBRE": nbre, "CATEGORIE": "Colis", "CHÂSSIS": "",
                                 "MARQUE": "", "MODELE": _lib, "MARQUE & MODELE": _lib, "ETAT": "",
                                 "ANNEE DE FABRICATION": "", "POIDS TETRAX (KG)": "", "POIDS IPAKI (TON)": "",
                                 "VOLUME TETRAX": "", "VOLUME": "", "TYPE / TAILLE": "",
                                 "BLItem YardItemCode": "", "OBSERVATION": "colis sans chassis - poids compris dans le B/L",
                                 "_ENGINE_NO": ""})

        # Véhicules groupés dans moins de packages : repérés pour la fiche de dépouillement
        _vehs = [r for r in rows_out[_debut_bl:] if r.get("CATEGORIE") != "Colis"]
        _n_col = len(rows_out) - _debut_bl - len(_vehs)
        _pos = 0
        for _k, (_np, _nv) in enumerate(_blocs_packages(desc, len(_vehs), total_qty - _n_col if _en_colis else 0)):
            if _np < _nv:
                for r in _vehs[_pos:_pos + _nv]:
                    r.update({"_PKG_GROUPE": f"{bl}#{_debut_bl}#{_k}", "_PKG_NB": _np})
            _pos += _nv

        # Volume du B/L partagé entre des types d'unités différents (tracteurs + remorques…) :
        # la part égale n'a pas de sens -> volume et classe laissés vides, à saisir par l'agent
        # (règle validée par Charles le 15/12, BAO KUN YUAN B/L 289-291 et 406/407).
        _vehs_bl = [r for r in rows_out[_debut_bl:] if r.get("CATEGORIE") != "Colis"]
        if total_volume and len({_classe_unite(r["_VEHICLE_TYPE"], r["MODELE"]) for r in _vehs_bl}) > 1:
            for r in _vehs_bl:
                r.update({"VOLUME": "", "VOLUME TETRAX": "", "TYPE / TAILLE": "", "BLItem YardItemCode": "",
                          "_VOL_MIXTE": total_volume})

        # Reste d'arrondi sur la dernière ligne : la somme = poids du B/L
        _lignes = [r for r in rows_out[_debut_bl:] if r.get("CATEGORIE") != "Colis"]
        if total_weight and len(_lignes) > 1 and all(r["POIDS TETRAX (KG)"] != "" for r in _lignes):
            _lignes[-1]["POIDS TETRAX (KG)"] += round(total_weight) - sum(r["POIDS TETRAX (KG)"] for r in _lignes)

    out = pd.DataFrame(rows_out)
    if "CATEGORIE" in out.columns:      # seulement si le manifeste a des colis
        _cat = out.pop("CATEGORIE").fillna("Vehicule")
        out.insert(out.columns.get_loc("CLIENT"), "CATEGORIE", _cat)
    out.attrs["navire"] = header_global.get("navire", "")
    out.attrs["voyage"] = header_global.get("voyage", "")
    return out


# ---------------------------------------------------------------------------
# Export Excel pré-masque
# ---------------------------------------------------------------------------

_COLS_NUMERIQUES = {"NBRE", "POIDS TETRAX (KG)", "VOLUME TETRAX", "POIDS IPAKI (TON)", "VOLUME"}


def _nombre_ou_texte(v: str):
    """« 18400 » -> 18400, « 62.1 » -> 62.1, « » -> None ; autre texte gardé tel quel."""
    t = v.strip()
    if not t:
        return None
    try:
        f = float(t)
    except ValueError:
        return v
    return int(f) if f.is_integer() else f


def generate_premasque_excel(df: pd.DataFrame, navire: str = "", voyage: str = "") -> bytes:
    """Génère un Excel au format pré-masque IPAKI depuis le DataFrame normalisé.

    - En-tête gris clair, colonnes ajustées
    - Colonnes d'aide (préfixées _) dans un onglet séparé
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    # Colonnes à exporter (sans les colonnes _)
    export_cols = [c for c in df.columns if not c.startswith("_")]
    df_export = df[export_cols]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Pré-Masque IPAKI"

    # Style en-tête
    hdr_fill = PatternFill("solid", fgColor="4472C4")
    hdr_font = Font(bold=True, color="FFFFFF", size=9)
    hdr_align = Alignment(horizontal="center", vertical="center", wrap_text=True)
    thin = Side(style="thin", color="BFBFBF")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    # En-têtes
    for col_idx, col_name in enumerate(export_cols, 1):
        cell = ws.cell(row=1, column=col_idx, value=col_name)
        cell.font = hdr_font
        cell.fill = hdr_fill
        cell.alignment = hdr_align
        cell.border = border

    # Données
    data_align = Alignment(vertical="center")
    for row_idx, (_, row) in enumerate(df_export.iterrows(), 2):
        for col_idx, col_name in enumerate(export_cols, 1):
            val = row[col_name]
            # Convertir numpy types ; cellule vidée dans la grille (<NA>, NaN) -> vide
            if hasattr(val, "item"):
                val = val.item()
            if _pi_est_vide(val):
                val = None
            elif col_name in _COLS_NUMERIQUES and isinstance(val, str):
                # la grille de l'app rend « 18400 » en texte (colonne mêlant nombres et vides)
                val = _nombre_ou_texte(val)
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.alignment = data_align
            cell.border = border
            # Coloration alternée par BL
            if row_idx % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="F2F2F2")

    # Largeurs de colonnes
    col_widths = {
        "NBRE": 6, "MODE DE TRANSPORT": 14, "ESCALE TETRAX": 14,
        "NATURE BL": 10, "POL TETRAX": 12, "POD TETRAX": 12,
        "FINAL DESTINATION TETRAX": 18, "POIDS TETRAX (KG)": 14,
        "TYPE / TAILLE": 10, "VOLUME TETRAX": 12, "BL": 20,
        "ESCALE IPAKI": 14, "POL IPAKI": 12, "POD IPAKI": 12,
        "FINAL DESTINATION IPAKI": 18, "MARQUE": 14, "MODELE": 16,
        "MARQUE & MODELE": 22, "ETAT": 28, "ANNEE DE FABRICATION": 12,
        "CHÂSSIS": 20, "TYPE D'ACTION": 10, "POIDS IPAKI (TON)": 14,
        "VOLUME": 12, "BLItem YardItemCode": 16, "CLIENT": 28,
        "OBSERVATION": 30,
    }
    for col_idx, col_name in enumerate(export_cols, 1):
        ws.column_dimensions[get_column_letter(col_idx)].width = col_widths.get(col_name, 14)

    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 40

    # Onglet aide (colonnes _)
    helper_cols = [c for c in df.columns if c.startswith("_")]
    if helper_cols:
        ws2 = wb.create_sheet("Données brutes")
        helper_hdr_fill = PatternFill("solid", fgColor="70AD47")
        for col_idx, col_name in enumerate(helper_cols, 1):
            cell = ws2.cell(row=1, column=col_idx, value=col_name.lstrip("_"))
            cell.font = Font(bold=True, color="FFFFFF", size=9)
            cell.fill = helper_hdr_fill
        for row_idx, (_, row) in enumerate(df[helper_cols].iterrows(), 2):
            for col_idx, col_name in enumerate(helper_cols, 1):
                val = row[col_name]
                if hasattr(val, "item"):
                    val = val.item()
                cell = ws2.cell(row=row_idx, column=col_idx, value=val)
                cell.alignment = Alignment(wrap_text=True, vertical="top")
        for col_idx, col_name in enumerate(helper_cols, 1):
            ws2.column_dimensions[get_column_letter(col_idx)].width = 25
            ws2.row_dimensions[1].height = 25

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()
