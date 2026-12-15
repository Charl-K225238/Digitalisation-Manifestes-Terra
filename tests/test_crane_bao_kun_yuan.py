"""Manifeste à grue mixte (BAO KUN YUAN, Tianjin -> Abidjan, 15/12) : colonne « BL Number »,
marchandises diverses, tableaux châssis/moteur/modèle/année, engins CAT par n° de série.
Données anonymisées reproduisant la structure du fichier réel."""
import io
import os
import sys

import pandas as pd
from openpyxl import Workbook

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crane_manifest_parser as c  # noqa: E402
import premasque_ipaki as pi  # noqa: E402

ENTETE = [None, "BL Number", "BL Date", "Quantity: Unit", "Weight: KGS", "Measurement",
          "Cargo Description(Name)", "Shipping Mark", "Shipper", "Consignee", "Notify", None]
BLS = [
    ("TJ201", 1, 16500, 117.81, "Truck mounted crane\nMODELS CL5250JSQ6CG  MFG.DATE 20260802\n"
     "VIN:L16L4VB73TCK00632\nENGINE No.:A10S7T30006\nEngine Model： YC6A260-33\nFREIGHT PREPAID",
     "ACME CI\nABIDJAN", "SAME AS CONSIGNEE"),
    ("TJ211", 14, 52022, 212.12, "1 UNIT ZOOMLION CRAWLER CRANE WITH ACCESSORIES\nMODEL:ZCC600V-1\n"
     "VIN:ZCC60B-0129\nENGINE NO.:6P26C007917\nYEAR:2026", "ZL CI\nABIDJAN", ""),
    ("TJ214", 520, 651560, 650, "AMMONIUM SULPHATE GRANULAR \nPACKING:IN 1250KGS JUMBO BAG \n"
     "FREIGHT PREPAID", "ENGRAIS CI\nVRIDI", ""),
    ("TJ216", 112, 592461, 210, "Cold rolled black annealed coil\nNET WEIGHT:591341KGS", "ACIER CI", ""),
    ("TJ220", 13, 147000, 384.263, "HS CODE:8429521200\nUsed excavator CAT345GC  2024\n"
     "Serial Number：CAT00345CKEF00400\nEngine No.: TXF05517\nUsed excavator CAT336D  2023\n"
     "Serial Number：CAT0336DLBT03828\nEngine No.: THX12319\nHS CODE:8429510000\n"
     "Used Loader CAT966H  2021\nSerial Number：CAT0966HHBJ602431\nEngine No.:TXE14718",
     "COOP CI\nKORHOGO", "SAME AS CONSIGNEE"),
    ("TJ289-291", 4, 36600, 352.35, "2 UNITS HOWO  TRACTOR \n"
     "CHASSIS NO.:       ENGINE NO.:       MODEL.:       YEAR.:\n"
     "LZZPCLWB6MJ196980    210117256777     ZZ4255V3446E1   2021 \n"
     "LZZ1CLWB4MD797633   7621C038893     ZZ4257V324GE1   2021\n2 UNITS OIL TANK SEMI -TRAILER\n"
     "VIN  NO.:           MODEL.:      YEAR.:\nLA99FRG30T0MXH281   MXH9400GSY   2026\n"
     "LA99FRG30T0MXH278   MXH9400GSY   2026\nCARGO IN TRANSIT TO   MALI \n"
     "CARRIER’S/OWNER’S RESPONSBILITY WHATSOEVER SHALL BE CEASED AT THE PORT OF ABIDJAN",
     "CLIENT MALI\nBAMAKO MALI", "SAME AS CONSIGNEE"),
    ("TJ298/99", 2, 25000, 120, "1UNIT USED TRACTOR TRUCK\nCHASSIS NO.:  ENGINE NO.:  MODEL.:  YEAR.:\n"
     "LZZPCLSB8GJ076530   161117027847      ZZ4255N3246E1   2016\nLZZ1ELSF6HM302213    171107030987  "
     "ZZ3257N4647E1    2017", "Client \nTRANSIT SARL\nABIDJAN", "SAME AS CONSIGNEE"),
    ("TJ406/407", 1, 10000, 60, "DUMP TRAILER\nVIN NO.:            MODEL.:                YEAR.:\n"
     "LECK14325TACZ0366    ECK9405               2026\nSHIPPER FURTHER DECLARES\n"
     "CARGO IN TRANSIT TO BAMAKO MALI ON-CARRIAGE ARRANGED BY MERCHANTS", "NAME: CLIENT BAMAKO\nBAMAKO", ""),
    ("TJ279/280", 6, 66430, 223.882, "2 UNITS FR215F EXCAVATOR\nVIN NO:                                  "
     "ENGINE NO:\nFTC003RHKTW556681       6P26F022576\nFTC003RHJTW556696        6P26F023626\n"
     "MADE OF YERA:2026\nSHANTUI SPARE PARTS\nIN TRANSIT TO BAMAKO MALI AT THE \nCONSIGNEE'S OWN ARRANGEMENT",
     "MOTORS SARL\nBAMAKO MALI", ""),
]


def _manifeste() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["MANIFEST-MV BAO KUN YUAN"])
    ws.append(["LOADING PORT: TIANJIN, CHINA   DISCHARGE PORT: ABIDJAN, COTE D'IVOIRE"])
    ws.append(ENTETE)
    for i, (bl, q, w, v, d, co, no) in enumerate(BLS, 1):
        ws.append([i, "106811" + bl, "2026-09-18", q, w, v, d, "N/M", "SHIPPER LTD\nCHINA", co, no, None])
    ws.append(["TOTAL:", None, None, sum(b[1] for b in BLS), sum(b[2] for b in BLS)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _df():
    return c.parse_crane_manifest(_manifeste(), "ABIDJAN MANIFEST BAO KUN YUAN.xlsx")


def _par_chassis(df):
    return {r["CHÂSSIS"]: r for _, r in df.iterrows() if r["CHÂSSIS"]}


def test_entete_et_rapprochement():
    df = _df()
    assert df.attrs["navire"] == "BAO KUN YUAN"
    assert set(df["POL TETRAX"]) == {"TIANJIN"} and set(df["POD TETRAX"]) == {"ABIDJAN"}
    assert df["BL"].nunique() == len(BLS)
    # poids : somme des lignes = TOTAL du manifeste ; poids de chaque B/L conservé
    assert int(df["POIDS TETRAX (KG)"].replace("", 0).astype(float).sum()) == sum(b[2] for b in BLS)
    veh = df[df["CATEGORIE"] != "Colis"]
    assert len(veh) == 1 + 1 + 3 + 4 + 2 + 1 + 2
    assert (veh["CHÂSSIS"] != "").all() and not veh["CHÂSSIS"].duplicated().any()


def test_marchandises_diverses_hors_premasque():
    df = _df()
    colis = df[df["CATEGORIE"] == "Colis"]
    assert set(colis["BL"]) == {"106811TJ214", "106811TJ216"}
    assert colis.set_index("BL").loc["106811TJ214", "POIDS TETRAX (KG)"] == 651560   # pas 1250 (jumbo bag)
    rows, points = pi.rows_from_premasque_df(df)
    assert len(rows) == 14
    assert not [p for p in points if p["colonne"] == "CHÂSSIS" and p["ligne"] is None]
    assert any("2 B/L de marchandises diverses" in p["texte"] for p in points)


def test_tableau_chassis_moteur_modele_annee():
    ch = _par_chassis(_df())
    assert (ch["LZZPCLWB6MJ196980"]["MODELE"], ch["LZZPCLWB6MJ196980"]["ANNEE DE FABRICATION"]) == ("ZZ4255V3446E1", "2021")
    assert (ch["LA99FRG30T0MXH281"]["MODELE"], ch["LA99FRG30T0MXH281"]["ANNEE DE FABRICATION"]) == ("MXH9400GSY", "2026")
    assert ch["LZZ1ELSF6HM302213"]["ANNEE DE FABRICATION"] == "2017"
    assert (ch["LECK14325TACZ0366"]["MODELE"], ch["LECK14325TACZ0366"]["ANNEE DE FABRICATION"]) == ("ECK9405", "2026")
    assert ch["LECK14325TACZ0366"]["FINAL DESTINATION TETRAX"] == "BAMAKO MALI"
    assert ch["LZZPCLWB6MJ196980"]["FINAL DESTINATION TETRAX"] == "MALI"


def test_engins_cat_par_numero_de_serie():
    ch = _par_chassis(_df())
    attendu = {"CAT00345CKEF00400": ("CAT345GC", "2024"), "CAT0336DLBT03828": ("CAT336D", "2023"),
               "CAT0966HHBJ602431": ("CAT966H", "2021")}
    for s, (mod, an) in attendu.items():
        assert (ch[s]["MODELE"], ch[s]["ANNEE DE FABRICATION"]) == (mod, an), s
        assert ch[s]["MARQUE"].upper() == "CATERPILLAR", s


def test_grues_et_pelles():
    ch = _par_chassis(_df())
    assert (ch["L16L4VB73TCK00632"]["MODELE"], ch["L16L4VB73TCK00632"]["ANNEE DE FABRICATION"]) == ("CL5250JSQ6CG", "2026")
    assert ch["ZCC60B-0129"]["MODELE"] == "ZCC600V-1"
    assert (ch["FTC003RHKTW556681"]["MARQUE"], ch["FTC003RHKTW556681"]["MODELE"]) == ("LOVOL", "FR215F")
    assert ch["FTC003RHKTW556681"]["ANNEE DE FABRICATION"] == "2026"
    rows, _ = pi.rows_from_premasque_df(_df())
    r = next(x for x in rows if x["CHÂSSIS"] == "L16L4VB73TCK00632")
    assert r["MARQUE "] == "CHENGLI" and r["POL IPAKI"] == "CNTXG"
    r = next(x for x in rows if x["CHÂSSIS"] == "LA99FRG30T0MXH281")
    assert r["MARQUE "] == "" and "MXH9400GSY" in r["MODELE"]   # libellé semi selon les règles de la branche
    assert r["TYPE D'ACTION"] == "TRANSIT" and r["FINAL DESTINATION IPAKI"] == "MALI"


def test_client_sans_etiquette():
    df = _df()
    cl = dict(zip(df["BL"], df["CLIENT"]))
    assert cl["106811TJ298/99"] == "TRANSIT SARL"
    assert cl["106811TJ406/407"] == "CLIENT BAMAKO"


def test_annee_plausible():
    assert c._YEAR_RE.search("Cold rolled black annealed coil NET WEIGHT:591341KGS") is None
    assert c._YEAR_RE.search("YEAR.:\nLECK14325TACZ0366") is None
    assert c._YEAR_RE.search("MFG.DATE 20260802").group(1) == "2026"
    assert c._YEAR_RE.search("YEAR:2024.11").group(1) == "2024"


def test_formats_existants_inchanges():
    d = c._parse_description("1 UNIT SANY TRUCK CRANE\nMODEL: STC250\nVIN NO.: LFCNB2DH2P1234567\n"
                             "ENGINE NO.: 12345678\nYEAR: 2025\nNEW\nCARGO IN TRANSIT TO MALI", 1)
    assert [(r["vin"], r["model"], r["year"], r["transit_dest"]) for r in d] == [("LFCNB2DH2P1234567", "STC250", "2025", "MALI")]
    d = c._parse_description("3 UNITS SINOTRUK HOWO DUMP TRUCK\nMODEL: ZZ3257N3847E1\nVIN NO.    ENGINE NO.\n"
                             "LZZ1BLSF1PW123456 230117000001\nLZZ1BLSF3PW123457 230117000002\nYEAR OF MANUFACTURE: 2025", 2)
    assert [(r["vin"], r["model"], r["year"]) for r in d] == [
        ("LZZ1BLSF1PW123456", "ZZ3257N3847E1", "2025"), ("LZZ1BLSF3PW123457", "ZZ3257N3847E1", "2025")]
    d = c._parse_description("1 UNIT/11520KGS/79.54CBM\nUSED CONCRETE MIXER TRUCK\nCHASSIS NO.: LZZ5BLSF1HW111111\nYEAR: 2017", 1)
    assert [(r["vin"], r["vehicle_type"], r["year"]) for r in d] == [("LZZ5BLSF1HW111111", "1 UNIT/11520KGS/79.54CBM", "2017")]
    # B/L véhicule sans châssis : reste un véhicule (point rouge), pas une marchandise
    d = c._parse_description("10 UNITS MOTORCYCLE SEE THE ATTACHMENT", 10)
    assert len(d) == 1 and d[0]["vin"] == ""


def test_marque_remorque_par_expediteur():
    f = pi.fabricant_remorque
    assert f("ECK9405", "DUMP TRAILER", "NAME: JINAN EAST CHINA CIMC SPECIAL VEHICLE CO., LTD") == "CIMC"
    assert f("MXH9400GSY", "", "SHANDONG LUYI DEDICATED VEHICLE MANUFACTURING CO., LTD.\nADD") == "LUYI"
    assert f("SDX60LB4E", "LOW BED TRAILER", "SODEXIM\n987 ROUTE DE LINSELLES") == "SODEXIM"
    # négociant ou engin qui n'est pas une remorque : rien
    assert f("ZZ9400TPB", "SEMI TRAILER", "LIANGSHAN YINGRUI TRADING CO.,LTD") == ""
    assert f("CAT345GC", "Used excavator", "ACME MACHINERY CO") == ""
    rows, points = pi.rows_from_premasque_df(_df())
    r = next(x for x in rows if x["CHÂSSIS"] == "LECK14325TACZ0366")
    assert r["MARQUE "] == ""      # expéditeur anonymisé « SHIPPER LTD » : pas de nom de constructeur


def test_etat_usage_si_annee_anterieure():
    import datetime
    an = datetime.date.today().year
    base = {"Chassis": "LZZ1CLVB8LW616358", "BL_Numero": "B1", "Poids_Unitaire_Kg": 9000, "Volume_CBM": 60,
            "Destinataire_Nom": "X", "Marque": "SINOTRUK", "Modele": "ZZ4257V324GE1"}
    for annee, etat_attendu, points_etat in [(an - 3, pi.ETAT_USAGE, 0), (an, pi.ETAT_NEUF, 1), ("", pi.ETAT_USAGE, 1)]:
        rows, points = pi.build_rows([{**base, "Annee_Fabrication": annee, "Chassis": "ABC123456789XYZ"}])
        assert rows[0]["ETAT"] == etat_attendu, annee
        assert sum(p["colonne"] == "ETAT" for p in points) == points_etat, annee


def test_volume_vide_si_types_melanges():
    df = _df()
    ch = _par_chassis(df)
    # TJ289-291 : 2 tracteurs + 2 semi-remorques -> volume non réparti
    assert pd.isna(ch["LZZPCLWB6MJ196980"]["VOLUME"]) and ch["LA99FRG30T0MXH281"]["BLItem YardItemCode"] == ""
    # TJ220 : engins seulement -> volume réparti comme avant
    assert ch["CAT00345CKEF00400"]["VOLUME"] == round(384.263 / 3, 3)
    rows, points = pi.rows_from_premasque_df(df)
    r = next(x for x in rows if x["CHÂSSIS"] == "LA99FRG30T0MXH281")
    assert r["VOLUME"] == "" and r["BLItem YardItemCode"] == ""
    assert sum(p["colonne"] == "VOLUME" and p["niveau"] == pi.ROUGE for p in points) == 4
    assert c._classe_unite("USED DUMP TRUCK", "ZZ3257N3647E1") == c._classe_unite("TRACTOR TRUCK", "ZZ4257V324GE1")
