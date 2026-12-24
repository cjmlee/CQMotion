// ============================================================================
// tif_to_avi.ijm
// Convert Yokogawa CV single-field TIF image stacks to per-well AVI files
// for MuscleMotion analysis.
//
// Input file naming:  W####F####T####Z###C#.tif
//   W = well, F = field, T = timepoint, Z = z-slice, C = channel
//
// For each well it:
//   1. imports the matching TIFFs as an ordered stack (sorted by T)
//   2. rescales 16-bit -> 8-bit using WHOLE-STACK min/max
//      (per-frame scaling would flatten the contraction signal)
//   3. writes a lossless PNG-compressed grayscale AVI
//
// Headless usage:
//   ImageJ.exe -batch tif_to_avi.ijm "inDir|outDir|fps|firstWell|lastWell|field|compression"
//
//   inDir        folder containing the .tif files (trailing slash optional)
//   outDir       folder to write .avi files into (created if missing)
//   fps          frame rate written into the AVI header (e.g. 40)
//   firstWell    first well number to process (e.g. 1)
//   lastWell     last well number to process  (e.g. 24)
//   field        field token to select, default "F0001"
//   compression  AVI compression: PNG (default, lossless) | JPEG | None
// ============================================================================

arg = getArgument();
if (arg == "") exit("No argument string supplied. See header for usage.");

parts = split(arg, "|");
inDir       = addSep(parts[0]);
outDir      = addSep(parts[1]);
fps         = parseInt(parts[2]);
firstWell   = parseInt(parts[3]);
lastWell    = parseInt(parts[4]);
field       = "F0001";
compression = "PNG";
if (parts.length > 5 && parts[5] != "") field = parts[5];
if (parts.length > 6 && parts[6] != "") compression = parts[6];

if (!File.exists(outDir)) File.makeDirectory(outDir);
if (!File.exists(outDir)) exit("Could not create output dir: " + outDir);

setBatchMode(true);
print("tif_to_avi  inDir="  + inDir);
print("            outDir=" + outDir);
print("            fps=" + fps + "  wells " + firstWell + ".." + lastWell +
      "  field=" + field + "  compression=" + compression);

// index the input folder once
rawList = getFileList(inDir);
print("            " + rawList.length + " entries in input folder");

nDone = 0;
nSkip = 0;
for (w = firstWell; w <= lastWell; w++) {
    well   = "W" + pad4(w);
    filter = well + field;                       // e.g. W0001F0001

    // how many frames match this well/field ?
    nMatch = 0;
    for (i = 0; i < rawList.length; i++) {
        f = rawList[i];
        if (endsWith(f, ".tif") && indexOf(f, filter) >= 0) nMatch++;
    }
    if (nMatch == 0) {
        print(well + ": no matching .tif files - skipped");
        nSkip++;
        continue;
    }

    outPath = outDir + well + ".avi";
    if (File.exists(outPath)) {
        print(well + ": " + outPath + " already exists - skipped");
        nSkip++;
        continue;
    }

    t0 = getTime();
    // 'file=' is a substring filter; 'sort' gives lexical == temporal order
    // because T is zero-padded.
    run("Image Sequence...", "open=[" + inDir + "] file=" + filter + " sort");
    rename(well);

    getDimensions(iw, ih, ic, iz, it);
    nSlices2 = nSlices;
    if (nSlices2 != nMatch)
        print(well + ": WARNING expected " + nMatch + " frames, stack has " + nSlices2);

    // whole-stack intensity range -> 8-bit
    Stack.getStatistics(vCount, vMean, vMin, vMax, vStd);
    setMinAndMax(vMin, vMax);
    run("8-bit");

    run("AVI... ", "compression=" + compression + " frame-rate=" + fps +
        " save=[" + outPath + "]");
    close();

    dt = (getTime() - t0) / 1000;
    print(well + ": " + nSlices2 + " frames  " + iw + "x" + ih +
          "  16bit range [" + vMin + ", " + vMax + "]  ->  " + outPath +
          "  (" + d2s(dt, 1) + " s)");
    nDone++;
}

print("DONE  converted=" + nDone + "  skipped=" + nSkip);

// ---------------------------------------------------------------------------
function pad4(n) {
    s = "" + n;
    while (lengthOf(s) < 4) s = "0" + s;
    return s;
}
function addSep(p) {
    if (p == "") return p;
    last = substring(p, lengthOf(p) - 1);
    if (last != "/" && last != "\\") p = p + File.separator;
    return p;
}
