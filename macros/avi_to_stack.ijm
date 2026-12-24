// ============================================================================
// avi_to_stack.ijm
// Transcode one well's AVI into an 8-bit GRAYSCALE multipage TIFF.
//
// Why: the MuscleMotion macro, under Fiji --headless, cannot open an AVI as a
// virtual stack (run("AVI...","use") NPEs head-less), so it loads the whole
// movie into RAM and keeps 2-3 resident copies. Feeding it a TIFF stack instead
// lets openVirtualStack() use run("TIFF Virtual Stack...") -> disk-backed, so
// memory stops scaling with the number of frames. RGB -> 8-bit also drops the
// per-frame footprint 3-4x. This runs ONCE per well; the analysis then streams.
//
// Headless usage:
//   ImageJ-win64.exe --headless --console -macro avi_to_stack.ijm "aviPath|outTif|maxMB"
//     aviPath   source .avi
//     outTif    destination .tif  (parent dir must exist)
//     maxMB     optional; if the 8-bit stack (w*h*frames bytes) exceeds this,
//               2x2 average-bin until it fits.  0 / omitted = no cap.
// ============================================================================

arg = getArgument();
if (arg == "") exit("avi_to_stack: no argument string");
p = split(arg, "|");
if (p.length < 2) exit("avi_to_stack: need aviPath|outTif[|maxMB]");
aviPath = p[0];
outTif  = p[1];
capMB   = 0;
if (p.length > 2 && p[2] != "") capMB = parseInt(p[2]);

if (!File.exists(aviPath)) exit("avi_to_stack: not found: " + aviPath);

print("avi_to_stack: open " + aviPath);
open(aviPath);
rename("src");

if (bitDepth() == 24) {
	print("avi_to_stack: RGB -> 8-bit");
	run("8-bit");
}

getDimensions(w, h, ch, z, t);
n = z; if (t > n) n = t;
print("avi_to_stack: " + w + "x" + h + "  " + n + " frames  (" +
      d2s((w * h * n) / 1048576.0, 0) + " MB as 8-bit)");

binned = 0;
if (capMB > 0) {
	while ((w * h * n) / 1048576.0 > capMB && w > 256 && h > 256) {
		run("Bin...", "x=2 y=2 z=1 bin=Average");
		getDimensions(w, h, ch, z, t);
		binned = binned + 1;
	}
	if (binned > 0)
		print("avi_to_stack: 2x2 binned " + binned + "x -> " + w + "x" + h +
		      "  (" + d2s((w * h * n) / 1048576.0, 0) + " MB)");
}

saveAs("Tiff", outTif);
close("*");
if (File.exists(outTif))
	print("avi_to_stack: wrote " + outTif);
else
	exit("avi_to_stack: saveAs failed for " + outTif);
