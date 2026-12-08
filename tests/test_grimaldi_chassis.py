"""Châssis Grimaldi non captés (GTA0626 Anvers, 04/12) : remorques attelées
écrites autrement, « SAID TO BE LOADED WITH », n° de série en description."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import manifest_parser as mp  # noqa: E402


def test_remorque_attelee_variantes():
    for txt, marque in [("+1 TRAILER ATTACHED", None), ("+1 TANKTRAILER ATTACHED", "TANK"),
                        ("+1 FRUEHAUF TRAILER", "FRUEHAUF"),
                        ("+1 FRUEHAUF TRAILER ATTACHED", "FRUEHAUF")]:
        m = mp.TRAILER_ATTACHED_RE.match(txt)
        assert m and m.group(1) == "1" and m.group(2) == marque, txt
    for txt in ["+225 07 79 63 39 30", "+2250505838387", "TRAILER GENERAL"]:
        assert not mp.TRAILER_ATTACHED_RE.match(txt), txt


def test_loaded_with_empile():
    assert mp.STACKED_WITH_RE.search("SAID TO BE LOADED WITH")
    assert mp.STACKED_WITH_RE.search("S.T.B. STACKED WITH :")
    assert not mp.STACKED_WITH_RE.search("CONTAINER LOADED WITH 20 PACKAGES")
    m = mp.STACKED_UNIT_RE.match("1 USED MERCEDES BENZ 312")
    assert m.group(2) == "1" and m.group(3) == "MERCEDES BENZ 312"
    assert mp.STACKED_UNIT_RE.match("1 Unit").group(1) == "1"


def _rec(desc, chassis, qty=1):
    return {"items": [{"qty": qty, "type_raw": "Used LM RoRo", "chassis": list(chassis)}],
            "raw_desc_lines": desc}


def test_serial_en_description():
    rec = _rec(["X USED CATERPILLAR 773 RIGID", "DUMP TRUCK", "SERIAL NO. 63W03271"], [])
    mp._reconcile_chassis(rec)
    assert rec["items"][0]["chassis"] == ["63W03271"]
    # n° moteur exclu, jamais au-delà de la quantité, châssis déjà lu inchangé
    rec = _rec(["ENGINE SERIAL NO. 6726E000512", "SERIAL N° : 25250035", "SERIAL NO. 99X12345"], [])
    mp._reconcile_chassis(rec)
    assert rec["items"][0]["chassis"] == ["25250035"]
    rec = _rec(["SERIAL NO. 63W03271"], ["XLRTEM4300G059627"])
    mp._reconcile_chassis(rec)
    assert rec["items"][0]["chassis"] == ["XLRTEM4300G059627"]
