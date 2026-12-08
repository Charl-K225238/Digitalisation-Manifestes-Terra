"""Loading Report Grimaldi (GRT0526, 08/12) : .xls légèrement corrompu illisible
par xlrd (repli calamine), lignes « Non Embarqué », type 9700 et port FRSET."""
import io
import os
import sys
from datetime import datetime

import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import loading_report_parser as lr  # noqa: E402

_HEAD = ["Ordre", "Navire", "Voyage", "Arrivée", "Consignataire", "Quai", "Embarquement",
         "Prévision", "Validation", "Conteneur", "ISO", "Type", "Poids en Kg", "Armt B/L",
         "Mouvt", "V/P", "POL", "POD", "Dest. Fin", "N° Booking", "Libellé CLIENT"]


def _ligne(i, validation, ctn, iso, typ, poids, vp, pod, booking=None):
    return [i, "GRANDE TOGO", "GRANDE TOGO GRT0526", datetime(2026, 9, 7), "GRIMALDI", "R2",
            "EMBARQUEMENT", "Prévu", validation, ctn, iso, typ, poids, "GRIMALDI", "LOAD", vp,
            "CIABJ", pod, pod, booking, "CLIENT TEST"]


def _fichier():
    rows = [[None] * len(_HEAD), [None] * len(_HEAD), _HEAD,
            _ligne(1, "Non Embarqué", "FRGC1202150", 40, "9900", 6000, "V", "FROPT"),
            [None] * len(_HEAD),
            _ligne(1, "Embarqué", "GCNU1404967", 20, "22G1", 19300, "P", "ITLIV", "S329903247"),
            _ligne(2, "Embarqué", "ELIN8200212", 40, "9900", 20650, "P", "FRSET", "S330082768"),
            _ligne(3, "Embarqué", "FRGC2600311", "MAFI", "9700", 3000, "V", "FRMRS")]
    b = io.BytesIO()
    pd.DataFrame(rows).to_excel(b, header=False, index=False)
    return b.getvalue()


def test_parse_statut_type_port():
    df = lr.parse_loading_report(_fichier(), "lr.xlsx")
    assert len(df) == 4 and df["n_conteneur"].is_unique
    assert df["poids_kgs"].sum() == 6000 + 19300 + 20650 + 3000
    assert df["embarque"].tolist() == [False, True, True, True]
    assert (df["voyage"] == "GRT0526").all() and (df["date_arrivee"] == "07/09/2026").all()
    frset = df[df["n_conteneur"] == "ELIN8200212"].iloc[0]
    assert frset["pod"] == "SÈTE" and frset["pod_resolved"]
    mafi = df[df["n_conteneur"] == "FRGC2600311"].iloc[0]
    assert mafi["iso_num"] == "40"
    assert "FRGC2600311;9700;40' MAFI;" in lr.generate_type_iso(df)


def test_sans_colonne_validation_tout_embarque():
    rows = [["Navire", "Voyage", "Conteneur", "ISO", "Type", "Poids"],
            ["X", "X V1", "ABCU1234567", 20, "22G1", 1000]]
    b = io.BytesIO()
    pd.DataFrame(rows).to_excel(b, header=False, index=False)
    assert lr.parse_loading_report(b.getvalue(), "x.xlsx")["embarque"].all()


def test_xls_repli_calamine(monkeypatch):
    """xlrd plante (SST corrompue) -> le parseur relit avec calamine."""
    vrai = pd.read_excel
    moteurs = []

    def faux(buf, *a, engine=None, **k):
        moteurs.append(engine)
        if engine == "xlrd":
            raise AssertionError("unpack_SST_table")
        return vrai(buf, *a, engine="openpyxl", **k)

    monkeypatch.setattr(lr.pd, "read_excel", faux)
    df = lr.parse_loading_report(_fichier(), "lr.xls")
    assert moteurs == ["xlrd", "calamine"] and len(df) == 4
