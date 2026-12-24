#!/usr/bin/env python3
r"""
Generate a dialog-free, head-less copy of MuscleMotion.

Reads the published stock  "MUSCLEMOTION v1.0.ijm"  (Sala et al., Circ Res 2018;
"v1-1beta" also works - it differs only by cosmetic newArray() hoists) and applies
a handful of surgical patches so it runs under Fiji ImageJ-win64.exe --headless -macro :

  * unwrap the  `macro "MUSCLEMOTION Action Tool ..." { ... }`  wrapper
  * 3 parameter dialogs + 2 folder pickers   -> the macro argument string
  * pre-seed every downstream parameter (an undefined var pops a modal -> hang)
  * AVI opened once into a pristine hidden master; analyses run on in-memory
    `Duplicate`s of it  (run("AVI...","use") NPEs head-less; open() alone
    re-selects an already-open window instead of copying)
  * neutralise every  setBatchMode()  call  (head-less it closes all windows)
  * head-less-safe Log save

Every MuscleMotion *analysis* function is copied through untouched.

Macro argument (pipe-separated):
    aviDir | saveDir | fps | speedWindow | snr(0|1) | autoRef(0|1) | transient(0|1)
"""
from __future__ import annotations

import sys
from pathlib import Path


def patch(text: str) -> str:
    # ----- 1. unwrap the tool-macro wrapper ------------------------------
    old_head = 'macro "MUSCLEMOTION Action Tool - C1422444T0c10MTac10M;" {'
    new_head = (
        "// ================================================================\n"
        "// musclemotion_auto.ijm  -  AUTO-GENERATED, do not edit by hand.\n"
        '// Source: "MUSCLEMOTION v1.0.ijm" (BJ van Meer / L Sala, LUMC 2017)\n'
        "// Patched for Fiji --headless use by mm_patch.py\n"
        "// arg: aviDir|saveDir|fps|speedWindow|snr(0|1)|autoRef(0|1)|transient(0|1)\n"
        "// ================================================================\n"
        'macro "musclemotion_auto" {\n'
        "\tmmArgStr = getArgument();\n"
        '\tif (mmArgStr == "") exit("musclemotion_auto: empty argument string");\n'
        '\tmmArg = split(mmArgStr, "|");\n'
        '\tif (mmArg.length < 7) exit("musclemotion_auto: need 7 pipe-separated fields, got " + mmArg.length);'
    )
    assert old_head in text, "macro header not found"
    text = text.replace(old_head, new_head, 1)

    # ----- 2. replace settings-load + all 3 Dialog #1 fields ------------
    dlg_start = "\t//load stored settings or iniate defaults\n"
    dlg_end = '\twriteSettingOption("c1.automaticTransientDetection", automaticTransientDetection);\n'
    i0 = text.index(dlg_start)
    i1 = text.index(dlg_end) + len(dlg_end)
    fixed = (
        "\t//AUTO-PATCH: dialogs removed - parameters come from the macro argument\n"
        "\tvar batchAnalysis = \"Yes\";\n"
        "\tvar tiffImSequence = \"No\";\n"
        "\tvar guassianBlur10 = \"No\";\n"
        "\tvar recordedFramerate = parseFloat(mmArg[2]);\n"
        "\tvar speedWindow = parseInt(mmArg[3]);\n"
        "\tvar SNRimprovement;\n"
        "\tif (mmArg[4] == \"1\") SNRimprovement = \"Yes, but keep it simple\"; else SNRimprovement = \"No\";\n"
        "\tvar autodetectReferenceFrame;\n"
        "\tif (mmArg[5] == \"1\") autodetectReferenceFrame = \"Yes, but keep it simple\"; else autodetectReferenceFrame = \"No\";\n"
        "\tvar automaticTransientDetection;\n"
        "\tif (mmArg[6] == \"1\") automaticTransientDetection = \"Yes, but keep it simple\"; else automaticTransientDetection = \"No\";\n"
        "\tvar binaryFormatPercentages = \"100010001\";\n"
        "\tpercentages = newArray(10, 50, 90);\n"
        "\t// Pre-seed EVERY downstream parameter so the \"No\" branches never hit an\n"
        "\t// undefined variable -- in -batch mode that pops a modal error dialog that\n"
        "\t// hangs forever with no GUI to dismiss it.\n"
        "\tMPstartRange = default_MPstartRange;\n"
        "\tMPendRange = default_MPendRange;\n"
        "\tautoDetectStart = default_autoDetectStart;\n"
        "\tautoDetectStop = default_autoDetectStop;\n"
        "\tlowValueN = default_lowValueN;\n"
        "\tunitySelectionN = default_unitySelectionN;\n"
        "\tPeakDetectionWindow = default_PeakDetectionWindow;\n"
        "\tpeakThreshold = default_peakThreshold;\n"
        "\tbaselineThreshold = default_baselineThreshold;\n"
        "\tbaselineNumberOfPoints = default_baselineNumberOfPoints;\n"
        "\thighFreqBaselineDetection = default_highFreqBaselineDetection;\n"
        "\tmaxProject = false;\n"
        "\t//end AUTO-PATCH\n"
    )
    text = text[:i0] + fixed + text[i1:]

    # ----- 3. saveDir folder picker -----------------------------------
    old = '\tsaveDir = getDirectory("Select a directory to save your outputfiles");\n'
    new = (
        "\tsaveDir = mmArg[1];\n"
        "\tif (!endsWith(saveDir, \"/\") && !endsWith(saveDir, \"\\\\\")) saveDir = saveDir + File.separator;\n"
        "\tif (!File.exists(saveDir)) File.makeDirectory(saveDir);\n"
    )
    assert old in text, "saveDir picker not found"
    text = text.replace(old, new, 1)

    # ----- 4. startDir folder picker --------------------------------
    old = '\t\tstartDir = getDirectory("Choose a directory to analyze");\n'
    new = (
        "\t\tstartDir = mmArg[0];\n"
        "\t\tif (!endsWith(startDir, \"/\") && !endsWith(startDir, \"\\\\\")) startDir = startDir + File.separator;\n"
    )
    assert old in text, "startDir picker not found"
    text = text.replace(old, new, 1)

    # ----- 5. head-less-safe AVI handling --------------------------
    old_main = (
        '\t\tif(endsWith(path, "avi")){\n'
        '\t\t\tLoadingAvi=true;\n'
        '\t\t\trun("AVI...", "select=["+path+"] use");\n'
        '\t\t}\n'
    )
    new_main = (
        '\t\tif(endsWith(path, "avi")){\n'
        '\t\t\tLoadingAvi=true;\n'
        '\t\t\topen(path);\n'
        '\t\t\trename("mm-master");\n'
        '\t\t\trun("Duplicate...", "title=mm-open duplicate");\n'
        '\t\t\tselectWindow("mm-open");\n'
        '\t\t}\n'
    )
    assert old_main in text, "main AVI-open block not found"
    text = text.replace(old_main, new_main, 1)

    old_ovs = (
        '\telse if(LoadingAvi){\n'
        '\t\trun("AVI...", "select=["+path+"] use");\n'
        '\t}\n'
    )
    new_ovs = (
        '\telse if(LoadingAvi){\n'
        '\t\tselectWindow("mm-master");\n'
        '\t\trun("Duplicate...", "title=mm-dup duplicate");\n'
        '\t\tselectWindow("mm-dup");\n'
        '\t}\n'
    )
    assert old_ovs in text, "openVirtualStack AVI branch not found"
    text = text.replace(old_ovs, new_ovs, 1)

    # ----- 6. neutralise every setBatchMode() call ----------------
    import re as _re
    text, n_bm = _re.subn(r"setBatchMode\([^)]*\);",
                          "/* headless: setBatchMode disabled */;", text)
    assert n_bm >= 18, f"expected ~20 setBatchMode calls, neutralised {n_bm}"

    # ----- 6b. periodic GC in the per-frame image loops -----------
    # getReferenceFrame / pixelsOfInterest / getContractionData / getSpeedData
    # each iterate once per frame doing imageCalculator("... create 32-bit
    # stack"). They close the temporaries, but head-less (no setBatchMode, no
    # window events) ImageJ does not promptly release them, so heap use grows
    # ~15-20 MB/frame and a long recording OOMs regardless of --mem. Force a
    # collection every 50 frames. Behaviour-inert: GC only frees already-dead
    # images, the analysis maths is untouched.
    text, n_gc = _re.subn(
        r"(\n\tfor\(lfhIndex=[^\n]*\{\n)",
        r'\1\t\tif (lfhIndex % 50 == 1) run("Collect Garbage");\n',
        text)
    assert n_gc >= 3, f"expected >=3 lfhIndex loops to guard, got {n_gc}"

    # ----- 7. head-less-safe Log save + direct peaks.txt dump ----
    old = '\t\tselectWindow("Log");\n\t    run("Text...", "save=["+logFile+"]");\n'
    new = (
        '\t\t//AUTO-PATCH: headless-safe log dump\n'
        '\t\tmmLog = getInfo("log");\n'
        '\t\tif (mmLog != "") File.saveString(mmLog, logFile);\n'
    )
    assert old in text, "Log save block not found"
    text = text.replace(old, new, 1)

    old_pk = '\t\tprint("Peaks detected at points (frames):");\n\t\tArray.print(maxList);\n'
    new_pk = (
        '\t\tprint("Peaks detected at points (frames):");\n'
        '\t\tArray.print(maxList);\n'
        '\t\t//AUTO-PATCH: persist detected peak frames directly for headless Fiji\n'
        '\t\tmmPeakStr = "";\n'
        '\t\tfor (mmPi = 0; mmPi < maxCount; mmPi++) {\n'
        '\t\t\tif (mmPi > 0) mmPeakStr = mmPeakStr + ",";\n'
        '\t\t\tmmPeakStr = mmPeakStr + maxList[mmPi];\n'
        '\t\t}\n'
        '\t\tFile.saveString(mmPeakStr + "\\n", savePath + File.separator + "peaks.txt");\n'
    )
    if old_pk in text:
        text = text.replace(old_pk, new_pk, 1)

    return text


def generate(src: Path, out: Path) -> Path:
    """Patch stock MuscleMotion macro `src` -> head-less macro at `out`."""
    src, out = Path(src), Path(out)
    if not src.exists():
        raise FileNotFoundError(f"stock MuscleMotion macro not found: {src}")
    patched = patch(src.read_text(encoding="utf-8", errors="replace"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(patched, encoding="utf-8")
    return out


if __name__ == "__main__":
    _src = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(
        r"D:\ASUS_lcjm\Backup_Cdrive_ASUS_28.01.2024\lcj_m\OneDrive\Desktop\ImageJ"
        r"\plugins\MUSCLEMOTION v1.0.ijm")
    _out = Path(sys.argv[2]) if len(sys.argv) > 2 else Path(__file__).with_name("musclemotion_auto.ijm")
    p = generate(_src, _out)
    print(f"wrote {p}  ({len(p.read_text().splitlines())} lines)")
