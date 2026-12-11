#!/usr/bin/env python3
"""
reven_patch.py - apply a mtx_gen.py result onto a target Rowhammer repo's
hardcoded DRAM configuration.

It reads final_config.txt (produced by mtx_gen.py, its sibling) and rewrites,
the DRAM addressing constants of a *target* checkout. The default (and, for
now, only) profile is Blacksmith.

What comes from where:
  - bank functions + row function + DRAM_MTX/ADDR_MTX + the shifts/masks
    all come straight out of final_config.txt (so the patch is exactly what
    mtx_gen produced and you already eyeballed).
  - THRESH and the channel/dimm/bank topology are OPTIONAL flags, left
    untouched if omitted. Read THRESH off run.sh's probe histogram (the valley
    between the row-hit and conflict clusters) and pass it with --thresh N.

It does NOT run mtx_gen and does NOT build. Run mtx_gen first, look at
final_config.txt, then run this. Default is a DRY RUN (prints a unified diff
and writes nothing); pass --write to actually modify the target.

Single-slot design: ANY number of bank/rank/channel functions (4, 5, 6, ...)
is written into Blacksmith's `single_rank` struct + the `num_ranks==1` branch.
A patched DRAMAddr::initialize() loads that one slot under RANKS(1) regardless
of count, so dual-channel / dual-rank / DDR5 configs (5+ functions) work. Always
run the patched Blacksmith with --ranks 1. (No dual_rank special-casing.)

Examples (run from the reven/ root, e.g. blacksmith/reven):
  python3 src/mtx_gen.py --functions "6 13,14 17,15 18,16 19" --row 17-29
  python3 src/reven_patch.py                 # dry run, patches the parent checkout
  python3 src/reven_patch.py --write
  python3 src/reven_patch.py --write --thresh 430
"""
import argparse
import difflib
import os
import re
import sys

# ----------------------------------------------------------------------------
# Target profiles. The core (re/ + mtx_gen.py) is target-agnostic; only this
# table (which files, which anchors) changes per target. Add liboqs here once
# its DRAM-config sites are known.
# ----------------------------------------------------------------------------
PROFILES = {
    "blacksmith": {
        "dram_cpp":      "src/Memory/DRAMAddr.cpp",
        "analyzer_cpp":  "src/Memory/DramAnalyzer.cpp",
        "globaldefines": "include/GlobalDefines.hpp",
        "dramaddr_hpp":  "include/Memory/DRAMAddr.hpp",
        "struct_single": "single_rank",
        "struct_dual":   "dual_rank",
    },
}


def die(msg):
    sys.exit("reven_patch: " + msg)


# ------------------------------- small helpers ------------------------------
def match_brace(text, i):
    """Index of the '}' that closes the '{' at index i."""
    if text[i] != "{":
        die("internal: match_brace not given a '{'")
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return j
    die("unbalanced braces while scanning a block")


def read(path):
    if not os.path.isfile(path):
        die("target file not found: %s" % path)
    with open(path) as fh:
        return fh.read()


# --------------------------- parse mtx_gen output ---------------------------
def parse_final_config(text):
    m = re.search(r"struct\s+MemConfiguration\s+(\w+)\s*=\s*\{", text)
    if not m:
        die("final_config: no 'struct MemConfiguration ... = {' block found")
    bo = text.index("{", m.start())
    bc = match_brace(text, bo)
    semi = text.index(";", bc)
    struct_text = text[m.start():semi + 1]

    fm = re.search(r"bank_rank_functions\s*=\s*\{([^}]*)\}", text)
    rm = re.search(r"row_function\s*=\s*(0x[0-9a-fA-F]+)", text)
    if not fm or not rm:
        die("final_config: missing companion 'bank_rank_functions'/'row_function' lines")
    funcs = [f.strip() for f in fm.group(1).split(",") if f.strip()]
    row = rm.group(1)

    # matrix rows are 0b literals zero-padded to the full mtx width; the field
    # masks are 0b literals too but narrower, so the MAX 0b length is the real
    # matrix width (MTX_SIZE). (Reading the first 0b grabbed BK_MASK -> wrong.)
    ws = [len(g) for g in re.findall(r"0b([01]+)", struct_text)]
    width = max(ws) if ws else None
    return {"struct_text": struct_text, "funcs": funcs, "row": row, "width": width}


# ------------------------------- the patches --------------------------------
def patch_struct(src, struct_name, new_struct_text):
    """Comment out Blacksmith's original `struct MemConfiguration <struct_name>` and
    insert the reven-generated one right below it. Idempotent: on a re-run it only
    refreshes the generated block and leaves the commented-out original in place."""
    begin_new = "// >>> reven %s (generated from recovered functions) >>>" % struct_name

    renamed = re.sub(r"struct\s+MemConfiguration\s+\w+\s*=",
                     "struct MemConfiguration %s =" % struct_name,
                     new_struct_text, count=1)

    # the ACTIVE (uncommented) struct of this name: a line that STARTS with the
    # struct (optional whitespace), never a '// ...' commented-out copy.
    m = re.search(r"(?m)^([ \t]*)struct\s+MemConfiguration\s+" + re.escape(struct_name)
                  + r"\s*=\s*\{", src)
    if not m:
        die("target: struct '%s' not found in DRAMAddr.cpp" % struct_name)
    indent = m.group(1)
    bo = src.index("{", m.start())
    bc = match_brace(src, bo)
    semi = src.index(";", bc)
    reindented = "\n".join((indent + ln if ln.strip() else ln)
                           for ln in renamed.splitlines())

    if begin_new in src:
        # already ported once: the active struct is ours -> replace it in place
        return src[:m.start()] + reindented + src[semi + 1:]

    # first port: comment out the original and add markers + the generated struct
    original = src[m.start():semi + 1]
    commented = "\n".join((indent + "// " + ln[len(indent):]) if ln.startswith(indent)
                          and ln.strip() else ("// " + ln if ln.strip() else ln)
                          for ln in original.splitlines())
    block = (indent + "// >>> reven: original Blacksmith %s, commented out >>>\n" % struct_name
             + commented + "\n"
             + indent + begin_new + "\n"
             + reindented)
    return src[:m.start()] + block + src[semi + 1:]


def patch_branch_functions(src, branch_cond, funcs, row):
    """Rewrite bank_rank_functions + row_function inside a num_ranks==N branch."""
    m = re.search(r"if\s*\(\s*num_ranks\s*==\s*%s\s*\)\s*\{" % branch_cond, src)
    if not m:
        die("target: 'num_ranks==%s' branch not found in DramAnalyzer.cpp" % branch_cond)
    bo = src.index("{", m.start())
    bc = match_brace(src, bo)
    body = src[bo:bc + 1]

    new_body, nf = re.subn(
        r"bank_rank_functions\s*=\s*std::vector<uint64_t>\(\{[^}]*\}\)\s*;",
        "bank_rank_functions = std::vector<uint64_t>({%s});" % ", ".join(funcs),
        body, count=1)
    new_body, nr = re.subn(
        r"row_function\s*=\s*0x[0-9a-fA-F]+\s*;",
        "row_function = %s;" % row, new_body, count=1)
    if nf != 1 or nr != 1:
        die("target: could not locate bank_rank_functions/row_function in the "
            "num_ranks==%s branch" % branch_cond)
    return src[:bo] + new_body + src[bc + 1:]


def patch_define(src, name, value):
    pat = re.compile(r"^#define[ \t]+%s[ \t]+\S+.*$" % re.escape(name), re.M)
    if not pat.search(src):
        die("target: active '#define %s' not found" % name)
    return pat.sub("#define %s %s" % (name, value), src, count=1)


def patch_thresh_define(src, value):
    """THRESH is special: comment out Blacksmith's active `#define THRESH ...` and
    add a reven line below it, tagged as coming from the RE probe. Idempotent."""
    tag = "// THRESH from reven RE probe"
    new_line = lambda ind: "%s#define THRESH %s  %s (probe histogram valley)" % (ind, value, tag)
    ours = re.compile(r"(?m)^([ \t]*)#define[ \t]+THRESH[ \t]+\S+.*%s.*$" % re.escape(tag))
    mo = ours.search(src)
    if mo:  # re-run: refresh our line in place, leave the commented original alone
        return src[:mo.start()] + new_line(mo.group(1)) + src[mo.end():]
    m = re.search(r"(?m)^([ \t]*)#define[ \t]+THRESH[ \t]+\S+.*$", src)
    if not m:
        die("target: active '#define THRESH' not found")
    ind = m.group(1)
    commented = ind + "// " + m.group(0)[len(ind):]
    return src[:m.start()] + commented + "\n" + new_line(ind) + src[m.end():]


def patch_mtx_size(src, width):
    m = re.search(r"#define[ \t]+MTX_SIZE[ \t]*\((\d+)\)", src)
    if not m:
        die("target: '#define MTX_SIZE' not found in DRAMAddr.hpp")
    cur = int(m.group(1))
    if cur == width:
        return src, False
    new = re.sub(r"(#define[ \t]+MTX_SIZE[ \t]*\()\d+(\))",
                 r"\g<1>%d\g<2>" % width, src, count=1)
    return new, True


# ----------------------------------- main -----------------------------------
def unified(path, old, new):
    return "".join(difflib.unified_diff(
        old.splitlines(keepends=True), new.splitlines(keepends=True),
        fromfile="a/" + path, tofile="b/" + path))


def main():
    here = os.path.dirname(os.path.abspath(__file__))     # reven/src/
    reven_root = os.path.dirname(here)                    # reven/
    default_target = os.path.dirname(reven_root)          # the checkout that holds reven/
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--target", default=default_target,
                    help="target checkout to patch (default: the checkout that holds "
                         "reven/, i.e. reven/'s parent)")
    ap.add_argument("--profile", default="blacksmith", choices=sorted(PROFILES),
                    help="which target layout to patch (default: blacksmith)")
    ap.add_argument("--final-config", default=os.path.join(reven_root, "out", "final_config.txt"),
                    help="mtx_gen.py output to read (default: reven/out/final_config.txt)")
    ap.add_argument("--write", action="store_true",
                    help="actually modify the target (default: dry run, diff only)")
    ap.add_argument("--thresh", type=int,
                    help="also set GlobalDefines THRESH (left untouched if omitted)")
    ap.add_argument("--num-banks", type=int, help="also set GlobalDefines NUM_BANKS")
    ap.add_argument("--channel", type=int, help="also set GlobalDefines CHANNEL")
    ap.add_argument("--dimm", type=int, help="also set GlobalDefines DIMM")
    a = ap.parse_args()

    prof = PROFILES[a.profile]
    if not os.path.isfile(a.final_config):
        die("final_config not found: %s (run mtx_gen.py first)" % a.final_config)
    fc = parse_final_config(read(a.final_config))

    n = len(fc["funcs"])
    # reven single-slot design: every config (any N -- 4 single-channel, 5 dual-channel
    # or dual-rank, 6 dual-rank+dual-channel / DDR5, ...) is written into the ONE
    # single_rank struct + the num_ranks==1 branch. The patched initialize() loads that
    # single slot under RANKS(1) regardless of count, so there is no dual_rank case.
    # Always run the patched Blacksmith with --ranks 1.
    if n < 4:
        die("expected at least 4 bank functions in final_config, got %d" % n)
    struct_name, branch = prof["struct_single"], "1"

    p = lambda key: os.path.join(a.target, prof[key])
    changes = {}  # relpath -> (old, new)

    # 1) matrices/shifts/masks -> the chosen MemConfiguration struct
    s = read(p("dram_cpp"))
    changes[prof["dram_cpp"]] = (s, patch_struct(s, struct_name, fc["struct_text"]))

    # 2) functions -> load_known_functions() branch
    s = read(p("analyzer_cpp"))
    changes[prof["analyzer_cpp"]] = (
        s, patch_branch_functions(s, branch, fc["funcs"], fc["row"]))

    # 3) optional topology / THRESH
    s = read(p("globaldefines"))
    g = s
    if a.thresh is not None:
        g = patch_thresh_define(g, a.thresh)
    if a.num_banks is not None:
        g = patch_define(g, "NUM_BANKS", a.num_banks)
    if a.channel is not None:
        g = patch_define(g, "CHANNEL", a.channel)
    if a.dimm is not None:
        g = patch_define(g, "DIMM", a.dimm)
    if g != s:
        changes[prof["globaldefines"]] = (s, g)

    # 4) MTX_SIZE only if the matrix width differs from the target's
    if fc["width"]:
        s = read(p("dramaddr_hpp"))
        new, changed = patch_mtx_size(s, fc["width"])
        if changed:
            changes[prof["dramaddr_hpp"]] = (s, new)

    # ---- report / apply ----
    print("reven_patch: profile=%s  functions=%d (%s)  row=%s  width=%s"
          % (a.profile, n, struct_name, fc["row"], fc["width"]))
    print("             target=%s" % os.path.abspath(a.target))
    if n != 4:
        print("  NOTE: %d-function config (single-slot). Patches `single_rank` + the" % n)
        print("        num_ranks==1 branch; the patched initialize() loads it under")
        print("        RANKS(1) for any N. Run the patched Blacksmith with --ranks 1.")

    touched = [k for k, (o, nw) in changes.items() if o != nw]
    if not touched:
        print("\nNothing to change (target already matches final_config).")
        return

    if a.write:
        for rel in touched:
            with open(p_rel(a.target, rel), "w") as fh:
                fh.write(changes[rel][1])
        print("\n[written] " + ", ".join(touched))
        print("Now: cd %s && git diff   (and `python3 %s --selftest` to prove the "
              "matrix values)" % (a.target, os.path.join(here, "mtx_gen.py")))
    else:
        for rel in touched:
            o, nw = changes[rel]
            print("\n" + unified(rel, o, nw))
        print("[dry run] nothing written. Re-run with --write to apply.")


def p_rel(target, rel):
    return os.path.join(target, rel)


if __name__ == "__main__":
    main()
