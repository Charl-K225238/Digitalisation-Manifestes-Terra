"""Impression MOL native « Cargo Manifest (one BL per page) » : lecture, totaux,
modèles, colis, poids par VIN. PDF fictif construit en mémoire (aucune donnée réelle)."""
import io
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
reportlab = pytest.importorskip("reportlab")
from reportlab.pdfgen import canvas  # noqa: E402

import mol_manifest_parser as M  # noqa: E402

W, H = 937, 662


def _page(c, pno, pol, lignes):
    def t(x, top, s):
        c.drawString(x, H - top - 7, s)
    c.setFont("Helvetica", 7)
    t(380, 20, "Cargo Manifest (one BL per page)")
    t(18, 30, "MITSUI O.S.K. LINES")
    t(760, 30, f"Page: {pno} of 4 01-01-2026")
    t(18, 60, "Vessel : XX1 TEST ACE Voyage : 0001A TESTPCC Flag : TESTLAND")
    t(18, 90, f"Port of Loading : {pol} / 1 Port of Discharge : ABIDJAN Place of Delivery : ABIDJAN")
    t(291, 175, "Nos. & Kind of packages/Units")
    t(441, 175, "W...Weight (KGS)")
    t(18, 184, "B/L No.")
    t(304.8, 184, "Description of Goods")
    t(433.9, 184, "M...Measurement(M3)")
    top = 198
    for c0, left, desc, wm in lignes:
        if c0:
            t(18, top, c0)
        if left:
            t(83.5, top, left)
        if desc:
            t(268.5, top, desc)
        if wm:
            t(420.5, top, wm)
        top += 12
    c.showPage()


def _pdf():
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=(W, H))
    c.setFont("Helvetica", 7)
    c.drawString(380, H - 27, "Cargo Manifest (one BL per page)")
    c.drawString(18, H - 37, "MITSUI O.S.K. LINES")
    c.drawString(18, H - 80, "Parameter Value")
    c.showPage()
    _page(c, 2, "PORTA", [
        ("MOLU", "BN: 11110000001", "3 UNIT(S)", "W 3000.000"),
        ("TST0000001", "SH: TEST MOTORS LIMITED", "3 TESTCAR VEHICLES", "M 30.000"),
        ("", "CO: TO THE ORDER OF BANQUE", "2 AAA1B2C00011100 MT", ""),
        ("", "TEST", "1 BBB1C2D00011100 MT", ""),
        ("", "NF: SOCIETE TEST DE", "Chassis# Engine/Motor#", ""),
        ("", "DISTRIBUTION (STD) RUE X", "AAAAA111A00000001", ""),
        ("", "01 BP 1 ABIDJAN", "K10TEST0001", ""),
        ("", "T/S AT PORTA EX PORTZ BY", "AAAAA111A00000002", ""),
        ("", "TEST ACE/0001A SAIL", "K10TEST0002", ""),
    ])
    _page(c, 3, "PORTA", [
        ("", "* Continued from prev. page *", "", ""),
        ("MOLU", "", "BBBBB222B00000003", ""),
        ("TST0000001", "", "K10TEST0003", ""),
        ("", "", "3 **TOTAL** W", "3000.000"),
        ("", "", "M", "30.000"),
        ("MOLU", "BN: 11110000001", "", "W 3500"),
        ("TST0000002", "SH: TEST GLOVIS CO., LTD.", "ORIGINAL BL / MODEL / VIN", "M 40.000"),
        ("", "CO: TEST SHIPPING", "TEST HYUNDAI LTD", ""),
        ("", "", "NX9 EV - NEW TESTMODEL", ""),
        ("", "", "KMHAA000000000001 1 10.000", ""),
        ("", "", "1,000", ""),
        ("", "", "KMHAA000000000002 1 10.000", ""),
        ("", "", "1,000", ""),
        ("", "", "KMJBB000000000003 1 20.000", ""),
        ("", "", "1,500", ""),
        ("", "", "3 **TOTAL** W", "3500"),
        ("", "", "M", "40.000"),
    ])
    _page(c, 4, "PORTB", [
        ("MOLU", "BN: 11110000003", "2 UNIT(S)", "W 4000.000"),
        ("TST0000003", "SH: TEST FORD EXPORT", "1 X 2027 Double Cab Alpha", "M 20.000"),
        ("", "CO: TEST AUTO SARL", "#5 2.0L", ""),
        ("", "MN: UNITS FORD VEHICLES", "1 X 2027 Double Cab Beta #5", ""),
        ("", "", "2 **TOTAL** W", "4000.000"),
        ("", "", "M", "20.000"),
        ("MOLU", "BN: 11110000004", "3 PACKAGE(S)", "W 9000.000"),
        ("TST0000004", "SH: TEST KOMATSU N.V,", "1(ONE) UNIT CRAWLER DOZERS", "M 30.000"),
        ("", "CO: TEST MINING SARL", "USED MACHINE", ""),
        ("", "MN: MODEL D111A-1", "FULL VIN NUMBER OF MACHINE:", ""),
        ("", "", "KMTOD000ATC000001", ""),
        ("", "", "IN TRANSIT TO FINAL DESTINATION MALI", ""),
        ("", "", "1 STEEL PALLET- RIPPER", ""),
        ("", "", "1 CASE- PARTS", ""),
        ("", "", "3 **TOTAL** W", "9000.000"),
        ("", "", "M", "30.000"),
        ("GRAND TOTAL", ":", "11 **TOTAL** W", "19500.000"),
        ("", "", "M", "120.000"),
    ])
    c.save()
    return buf.getvalue()


@pytest.fixture(scope="module")
def lu():
    data = _pdf()
    assert M.is_mol_format(data)
    return M.parse_mol_manifest(data, "test.pdf")


def test_totaux_et_bl(lu):
    df, warns, meta = lu
    assert meta == {"navire": "TEST ACE", "voyage": "0001A"}
    assert df["BL"].nunique() == 4 and len(df) == 11          # le booking partagé n'est pas une clé
    assert df["POIDS TETRAX (KG)"].sum() == 19500             # GRAND TOTAL jamais rattaché au dernier B/L
    assert round(df["VOLUME TETRAX"].sum(), 3) == 120
    assert not [w for w in warns if "GRAND TOTAL" in w]


def test_bl_sur_deux_pages_codes_et_client(lu):
    df = lu[0]
    a = df[df.BL == "TST0000001"]
    assert len(a) == 3 and set(a["POL TETRAX"]) == {"PORTA"}
    assert dict(zip(a["CHÂSSIS"], a["MODELE"])) == {
        "AAAAA111A00000001": "AAA1B2C", "AAAAA111A00000002": "AAA1B2C", "BBBBB222B00000003": "BBB1C2D"}
    assert set(a["CLIENT"]) == {"STD"}                        # à ordre -> notify, sigle
    assert all("T/S Durban ex PORTZ" in o for o in a["OBSERVATION"])


def test_glovis_poids_par_vin_et_modele_absent(lu):
    b = lu[0][lu[0].BL == "TST0000002"].set_index("CHÂSSIS")
    assert b.loc["KMHAA000000000001", "MODELE"] == "TESTMODEL EV"
    assert b.loc["KMJBB000000000003", "MODELE"] == ""
    assert "modele absent" in b.loc["KMJBB000000000003", "OBSERVATION"]
    assert b.loc["KMJBB000000000003", "POIDS TETRAX (KG)"] == 1500
    assert b.loc["KMHAA000000000001", "VOLUME TETRAX"] == 10
    assert set(b["ETAT"]) == {""}                             # « NEW TESTMODEL » n'est pas un état


def test_sans_vin_une_ligne_par_vehicule(lu):
    c = lu[0][lu[0].BL == "TST0000003"]
    assert len(c) == 2 and set(c["CHÂSSIS"]) == {""} and set(c["MARQUE"]) == {"Ford"}
    assert list(c["MODELE"]) == ["DOUBLE CAB ALPHA", "DOUBLE CAB BETA"]
    assert set(c["ANNEE DE FABRICATION"]) == {2027}
    assert all("chassis absent" in o for o in c["OBSERVATION"])


def test_engin_colis_vin_o_transit(lu):
    d = lu[0][lu[0].BL == "TST0000004"]
    v = d[d.CATEGORIE == "Vehicule"].iloc[0]
    assert v["CHÂSSIS"] == "KMT0D000ATC000001" and "a verifier" in v["OBSERVATION"]
    assert v["MODELE"] == "D111A-1" and v["ETAT"] == "Usager"
    assert v["FINAL DESTINATION TETRAX"] == "MALI" and v["NATURE BL"] == "Import"
    assert sorted(d[d.CATEGORIE == "Colis"]["MODELE"]) == ["CASE PARTS", "STEEL PALLET RIPPER"]


def test_alis_inchange():
    assert not M._is_native_text("ALIS ABIDJAN PROD CARGO MANIFESTE MITSUI OSK LINES")
    assert M._is_alis_text("MITSUI OSK LINES MOL (CAR CARRIER)")


def test_repartition_volume_somme_exacte():
    lignes = [{"CATEGORIE": "Vehicule"} for _ in range(3)]
    M._repartir_bl(lignes, 1000, 10.0)
    assert sum(l["POIDS TETRAX (KG)"] for l in lignes) == 1000
    assert round(sum(l["VOLUME TETRAX"] for l in lignes), 3) == 10.0
