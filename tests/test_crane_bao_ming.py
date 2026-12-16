"""Manifeste « EXPORT MANIFEST » (BAO MING, Lianyungang -> Abidjan, 16/12) : tableaux à barres
MODEL/VIN/ENGINE/YEAR, « 1 PKG TOOLS », VIN coupé en fin de ligne, étiquettes mal écrites,
marque écrite BRAND:, BSC/COC « NO.: », marchandises sans cubage (plantage <NA> à l'export).
Données anonymisées reproduisant la structure du fichier réel."""
import io
import os
import sys

import pandas as pd
from openpyxl import Workbook, load_workbook

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import crane_manifest_parser as c  # noqa: E402
import premasque_ipaki as pi  # noqa: E402

ENTETE = ["B/L NO.", "MARKS CONTAINER NO & SEAL NO & SIZE", "NUMBER AND KIND OF PACKAGES", None,
          "DESCRIPTION OF GOOD", "GROSSWEIGHT(KGS)", "MEASUREMENT(CBM)", "SHIPPER & CONSIGNEE & NOTIFY", "REMARKS"]
PARTIES = "<SH:>{sh}\nCHINA\n<CO:>CLIENT {n} SARL\nABIDJAN\n<NF:>SAME AS CONSIGNEE"
BLS = [
    ("XX001", 11, "BUNDLES", "HOT ROLLED STEEL PROFILES BEAMS\nTOTAL QUANTITY: 46.900 MT NET/GROSS", 46900, "",
     "STEEL NV"),
    ("XX002/003", 5, "UNITS", "3UNITS BRAND NEW SINOTRUK HOWO-TX 6×4 TRACTOR TRUCK\n"
     "MODEL: / VIN:/ENGINENO.:/YEAR OF MANUFACTURE:\n"
     "ZZ4257V384GB1/LZZ5CLVD6TA000001/1426S000001/2026\nZZ4257V384GB1/LZZ5CLVD4TA000002/1426S000002/2026\n"
     "ZZ4257V384GB1/LZZ5CLVD8TA000003/1426S000003 /2026\n\n2 UNITS BRAND NEW 4 AXLES SEMI-TIPPER\n"
     "MODEL: / VIN:/YEAR OF MANUFACTURE:\nYFZ9400ZHX100/LA9940Z32T0000004/2026\nYFZ9400ZHX100/LA9940Z34T0000005/2026",
     57600, 310.5, "TRUCK TRADING CO"),
    ("XX004", 2, "UNITS", "+YUTONG BUS\nITEM NO./MODEL/ENGINE NO./VIN NO.\n1/ZK6129D/12440001/LZYTATE25T1000006\n"
     "2/ZK6129D/12440002/LZYTATE27T1000007", 28600, 246.48, "BUS HONGKONG LIMITED"),
    ("XX005", 3, "PACKAGES", "2 UNITS SINOTRUK HOWO 5 TONS VAN\nMODEL: ZZ5048XXYD3814C1\nVIN NO.:    ENGINE NO.:\n"
     "LEZAB1DB2TF000008   AGCF0000001\nLEZAB1DB4TF000009   AGCF0000002\n1 PKG TOOLS\n3 PACKAGES ON DECK",
     8001, 100.1, "SINOTRUK INTERNATIONAL"),
    ("XX006", 2, "UNITS", "TWO (2) UNITS OF BUSES\nMODEL: SYC6140ED3\nEIGINE NO.:ME20RT00011/ME20RT00012\nVIN \n"
     "NO.:LCF5DLN56T0000010/LCF5DL\nN58T0000011\nYEAR:2026", 47300, 278.9, "BUS AUTOMOBILE CO., LTD."),
    ("XX007", 1, "UNIT", "TRACTOR TRUCK\nYEAR: 2026\nMODLE: SX4255HV324\nVIN NO.: LZGJLHV46TX000012", 9000.7, 58.2,
     "SODEXIM"),
    ("XX008", 2, "PACKAGES", "2PACKAGES=2UNITS\nDUMP SEMI-TRAILER WITH FOUR AXLES\n"
     "BRAND:BOLI   MODEL:BL9700ZHX  YEAR OF MANUFACTURE:2026\nVIN NO:\nLA9940Z38T0000013\nLA9940Z3XT0000014\n"
     "COC NO.:  IVC-000001 \nBSC NO.: CIIMP-000002", 22000, 76.8, "SUQIAN ACME SALES SERVICE CO.,LTD."),
    ("XX009", 1, "PACKAGE", "1 PACKAGE=2 UNITS\n3AXLE VAN BOX TRAILER\nMODEL:LXP9380XXY\nVIN NUMBER:\n"
     "LA996RDC5T1000015\nLA996RDC7T1000016", 19000, 96.6, "CHINA NATIONAL HEAVY DUTY HOWO TRUCK GROUP CO.,LIMITED"),
    ("XX010", 2, "UNITS", "1UNIT FAW CARGO TRUCK       MODEL:CA5040XXYP40K50L1E5A84\n"
     "VIN NO.:LFNA4LBA8LA000017   ENGINE NO.:BF00000001\nYEAR:2020\n"
     "1UNIT HOWO CARGO TRUCK     MODEL:ZZ5047XXYC3314E145-2\nVIN NO.:LZZ1BAEB9MP000018   ENGINE NO.:BG00000002\n"
     "YEAR:2021", 7100, 94.8, "TRUCK YIMENG CO"),
]


def _manifeste() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["EXPORT MANIFEST"])
    ws.append([""] * 9)
    ws.append(["Shipping Agency Co.,Ltd", None, None, None, "NAME OF SHIP & VOYAGE: BAO MING/26397"])
    ws.append(["PORT OF LOADING: LIANYUNGANG", None, "PORT OF DISCHARGEPORT: ABIDJAN", None,
               "PORT OF DELIVERY: ABIDJAN"])
    ws.append(ENTETE)
    for i, (bl, q, u, d, w, v, sh) in enumerate(BLS, 1):
        ws.append(["BM26397LABJ" + bl, "N/M", q, u, d, w, v, PARTIES.format(sh=sh, n=i), ""])
    ws.append(["SUB TOTAL", None, sum(b[1] for b in BLS), None, None, sum(b[4] for b in BLS)])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _df():
    df = c.parse_crane_manifest(_manifeste(), "CARGO MANIFEST TEST.xlsx")
    df["MARQUE & MODELE"] = df.apply(lambda r: f"{r['MARQUE']} {r['MODELE']}".strip() if r["MARQUE"] else r["MODELE"],
                                     axis=1)
    return df


def _ch(df):
    return {r["CHÂSSIS"]: r for _, r in df.iterrows() if r["CHÂSSIS"]}


def test_lecture_et_rapprochement():
    df = _df()
    assert df["BL"].nunique() == len(BLS)
    poids = pd.to_numeric(df["POIDS TETRAX (KG)"].replace("", None), errors="coerce").sum()
    assert abs(poids - sum(b[4] for b in BLS)) <= 1                  # arrondis au kg seulement
    vins = df.loc[df["CHÂSSIS"] != "", "CHÂSSIS"]
    assert not vins.duplicated().any() and (vins.str.len() == 17).all()
    assert (df["CATEGORIE"] == "Vehicule").sum() == 18


def test_marchandise_sans_cubage_exportable():
    df = _df()
    r = df[df["BL"] == "BM26397LABJXX001"].iloc[0]
    assert r["CATEGORIE"] == "Colis" and r["VOLUME"] == ""
    assert not df["VOLUME"].map(lambda v: v is None).any()
    # la grille de l'app rend <NA> pour une cellule vidée : export et pré-masque ne plantent plus
    d = df.copy()
    d["VOLUME"] = d["VOLUME"].astype("string").replace("", pd.NA)
    d["MODELE"] = d["MODELE"].astype("string")
    d.loc[d.index[1], "MODELE"] = pd.NA
    d["POIDS TETRAX (KG)"] = d["POIDS TETRAX (KG)"].astype("string")
    xls = c.generate_premasque_excel(d)
    ws = load_workbook(io.BytesIO(xls)).active
    entetes = [x.value for x in ws[1]]
    assert isinstance(ws.cell(row=3, column=entetes.index("POIDS TETRAX (KG)") + 1).value, int)
    rows, _pts = pi.rows_from_premasque_df(d)
    assert all("<NA>" not in str(v) for r in rows for v in r.values())
    pi.verification_from_premasque_df(xls, d)


def test_tableau_a_barres():
    ch = _ch(_df())
    t = ch["LZZ5CLVD6TA000001"]
    assert (t["MODELE"], t["_ENGINE_NO"], t["ANNEE DE FABRICATION"]) == ("ZZ4257V384GB1", "1426S000001", "2026")
    s = ch["LA9940Z32T0000004"]
    assert (s["MODELE"], s["_ENGINE_NO"], s["ANNEE DE FABRICATION"]) == ("YFZ9400ZHX100", "", "2026")
    assert "SEMI-TIPPER" in s["_VEHICLE_TYPE"]
    b = ch["LZYTATE27T1000007"]
    assert (b["MODELE"], b["_ENGINE_NO"]) == ("ZK6129D", "12440002")


def test_pkg_tools_est_un_colis():
    df = _df()
    d = df[df["BL"] == "BM26397LABJXX005"]
    assert list(d["CATEGORIE"]) == ["Vehicule", "Vehicule", "Colis"]
    assert d.iloc[2]["MODELE"] == "BOX TOOLS" and d.iloc[2]["CHÂSSIS"] == ""
    assert sorted(d.iloc[:2]["POIDS TETRAX (KG)"]) == [4000, 4001]


def test_vin_coupe_et_fautes_etiquettes():
    ch = _ch(_df())
    assert "LCF5DLN58T0000011" in ch and ch["LCF5DLN58T0000011"]["_ENGINE_NO"] == "ME20RT00012"
    assert ch["LZGJLHV46TX000012"]["MODELE"] == "SX4255HV324"
    assert ch["LZGJLHV46TX000012"]["POIDS TETRAX (KG)"] == 9001          # 9000,7 arrondi, pas tronqué


def test_bsc_coc_et_marques():
    df = _df()
    ch = _ch(df)
    assert "BSC#CIIMP-000002" in ch["LA9940Z38T0000013"]["OBSERVATION"]
    assert "COC#IVC-000001" in ch["LA9940Z38T0000013"]["OBSERVATION"]
    assert ch["LFNA4LBA8LA000017"]["MARQUE"] == "FAW" and ch["LZZ1BAEB9MP000018"]["MARQUE"] == "HOWO"
    rows, _pts = pi.rows_from_premasque_df(df)
    m = {r["CHÂSSIS"]: r["MARQUE "] for r in rows}
    assert m["LA9940Z38T0000013"] == "BOLI"            # écrite, pas la ville de l'expéditeur
    assert m["LA996RDC5T1000015"] == "SINOTRUK"        # CHINA NATIONAL HEAVY DUTY HOWO TRUCK GROUP
    assert pi.fabricant_remorque("CTD9402DP", "TRAILER", "MECHANICAL ENGINEERING CO., LIMITED") == ""


def test_vin_coupe_non_recolle_hors_liste():
    # un code modèle en fin de ligne + une année ne font pas un VIN
    v = c._parse_description("MODEL:ZZ4257V384GB1\n2026\nVIN NO.: LZZ5CLVD6TA000001", 1)
    assert [x["vin"] for x in v] == ["LZZ5CLVD6TA000001"]
