// Headless Ghidra script: for each address argument, list the references to it and decompile every
// referencing function into one text file.
//
// analyzeHeadless <projDir> <projName> -process FFX.exe -noanalysis -scriptPath tools/ghidra
//     -postScript XrefDecomp.java <out.txt> <addr> [<addr> ...]
//
// Addresses are virtual addresses in hex (e.g. 0x23C44E4 = image base 0x400000 + offset 0x1FC44E4).
// Prefix an address with "f:" to decompile the function containing it instead of its referrers.
// @category FFXO
import ghidra.app.decompiler.DecompInterface;
import ghidra.app.decompiler.DecompileResults;
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.listing.Function;
import ghidra.program.model.symbol.Reference;

import java.io.PrintWriter;
import java.util.LinkedHashSet;
import java.util.Set;

public class XrefDecomp extends GhidraScript {
    @Override
    protected void run() throws Exception {
        String[] args = getScriptArgs();
        if (args.length < 2) {
            printerr("usage: XrefDecomp.java <out.txt> <addr> [<addr> ...]");
            return;
        }
        DecompInterface ifc = new DecompInterface();
        ifc.openProgram(currentProgram);
        Set<Function> seen = new LinkedHashSet<>();
        try (PrintWriter out = new PrintWriter(args[0], "UTF-8")) {
            for (int i = 1; i < args.length; i++) {
                if (args[i].startsWith("f:")) { // decompile this function itself
                    Function f = getFunctionContaining(toAddr(Long.decode(args[i].substring(2))));
                    if (f != null) seen.add(f);
                    continue;
                }
                Address target = toAddr(Long.decode(args[i]));
                out.printf("== xrefs to %s ==%n", target);
                Set<Function> funcs = new LinkedHashSet<>();
                for (Reference r : getReferencesTo(target)) {
                    Function f = getFunctionContaining(r.getFromAddress());
                    out.printf("  %s  %-14s  %s%n", r.getFromAddress(), r.getReferenceType(),
                            f == null ? "(no function)" : f.getName() + " @ " + f.getEntryPoint());
                    if (f != null) funcs.add(f);
                }
                seen.addAll(funcs);
            }
            out.printf("%n== %d referencing functions ==%n", seen.size());
            for (Function f : seen) {
                if (monitor.isCancelled()) break;
                DecompileResults res = ifc.decompileFunction(f, 60, monitor);
                out.printf("%n/* ---- %s @ %s ---- */%n", f.getName(), f.getEntryPoint());
                out.println(res.decompileCompleted() ? res.getDecompiledFunction().getC() : "/* decompile failed: " + res.getErrorMessage() + " */");
            }
            out.printf("/* done: %d functions */%n", seen.size());
        } finally {
            ifc.dispose();
        }
    }
}
