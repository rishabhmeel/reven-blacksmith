#!/usr/bin/env python3
"""
mtx_gen.py  -  build Blacksmith's DRAM_MTX / ADDR_MTX from DRAMA functions.

Given the bank/channel XOR functions recovered by re/measure plus the row
function (the contiguous high bits that belong to the row), this constructs the
forward matrix DRAM_MTX (addr -> bank|col|row) and its GF(2) inverse ADDR_MTX,
and writes a ready-to-paste MemConfiguration block to out/final_config.txt.

It does NOT edit Blacksmith. (Automating that comes later.)

Examples (run from the reven/ root):
  python3 src/mtx_gen.py --selftest
  python3 src/mtx_gen.py --functions "6 13,14 17,15 18,16 19" --row 17-29
  python3 src/mtx_gen.py --functions 0x2040,0x24000,0x48000,0x90000 --row 0x3ffe0000
"""
import argparse, os, re, sys, random

MTX_DEFAULT = 30   # Blacksmith's MTX_SIZE (covers a 1 GB hugepage = 2^30)

# layout: this script lives in reven/src/; generated output goes to reven/out/
HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(os.path.dirname(HERE), "out")

# ---- Blacksmith single-rank config, extracted from its source = ground truth
BS_SINGLE_DRAM = [0x2040,0x24000,0x48000,0x90000,0x2000,0x1000,0x800,0x400,0x200,
    0x100,0x80,0x20,0x10,0x8,0x4,0x2,0x1,0x20000000,0x10000000,0x8000000,
    0x4000000,0x2000000,0x1000000,0x800000,0x400000,0x200000,0x100000,0x80000,
    0x40000,0x20000]
BS_SINGLE_ADDR = [0x1000,0x800,0x400,0x200,0x100,0x80,0x40,0x20,0x10,0x8,0x4,0x2,
    0x1,0x4000004,0x8000002,0x10000001,0x2000000,0x1000000,0x800000,0x400000,
    0x200000,0x100000,0x80000,0x22000000,0x40000,0x20000,0x10000,0x8000,0x4000,
    0x2000]


# ----------------------------- parsing helpers -----------------------------
def bits_of(mask):
    return [i for i in range(64) if (mask >> i) & 1]

def parse_func(piece):
    """one function: '0x2040'  or  '6 13'  or  '6+13'  -> integer mask"""
    piece = piece.strip()
    if piece.lower().startswith("0x"):
        return int(piece, 16)
    nums = [int(x) for x in re.findall(r"\d+", piece)]
    m = 0
    for b in nums:
        m |= (1 << b)
    return m

def parse_row(s):
    """row function: '0x3ffe0000'  or  '17-29'  or  '17 18 ... 29' -> mask"""
    s = s.strip()
    if s.lower().startswith("0x"):
        return int(s, 16)
    if "-" in s:
        lo, hi = (int(x) for x in s.split("-"))
        m = 0
        for b in range(lo, hi + 1):
            m |= (1 << b)
        return m
    m = 0
    for b in re.findall(r"\d+", s):
        m |= (1 << int(b))
    return m


# --------------------------- matrix construction ---------------------------
def build_dram_mtx(functions, row_mask, mtx):
    """Return (dram_mtx list, shifts/masks dict). Layout: res = bank|col|row."""
    rowbits = [b for b in range(mtx) if (row_mask >> b) & 1]
    pivots = [min(bits_of(f)) for f in functions]           # the 'introduced' bit
    if len(set(pivots)) != len(pivots):
        sys.exit("ERROR: two functions share the same lowest bit (pivot clash).")
    colbits = [b for b in range(mtx) if b not in rowbits and b not in pivots]

    BK, ROW, COL = len(functions), len(rowbits), len(colbits)
    if BK + ROW + COL != mtx:
        sys.exit("ERROR: BK(%d)+COL(%d)+ROW(%d) != MTX(%d)" % (BK, COL, ROW, mtx))
    # every non-pivot bit of a function must be covered by a row/col identity row
    covered = set(rowbits) | set(colbits)
    for f, p in zip(functions, pivots):
        for b in bits_of(f):
            if b != p and b not in covered:
                sys.exit("ERROR: bit %d (in function 0x%x) is neither row, col, "
                         "nor pivot -> matrix can't be full rank." % (b, f))

    # row ordering (MSB first): bank by pivot asc, col/row by addr bit desc
    bank_rows = [f for _, f in sorted(zip(pivots, functions))]
    col_rows = [1 << b for b in sorted(colbits, reverse=True)]
    row_rows = [1 << b for b in sorted(rowbits, reverse=True)]
    dram = bank_rows + col_rows + row_rows
    assert len(dram) == mtx

    cfg = dict(BK_SHIFT=ROW + COL, BK_MASK=(1 << BK) - 1,
               COL_SHIFT=ROW,       COL_MASK=(1 << COL) - 1,
               ROW_SHIFT=0,         ROW_MASK=(1 << ROW) - 1)
    return dram, cfg


def gf2_inverse(rows, n):
    """Invert an n x n GF(2) matrix. rows[p] is an int whose bit j = M[p][j]."""
    A = list(rows)
    I = [1 << i for i in range(n)]
    for col in range(n):
        piv = next((r for r in range(col, n) if (A[r] >> col) & 1), None)
        if piv is None:
            raise ValueError("matrix singular at column %d (functions not "
                             "independent / bad row-col split)" % col)
        A[col], A[piv] = A[piv], A[col]
        I[col], I[piv] = I[piv], I[col]
        for r in range(n):
            if r != col and ((A[r] >> col) & 1):
                A[r] ^= A[col]
                I[r] ^= I[col]
    return I


def addr_mtx_from_dram(dram, mtx):
    # A[p] = DRAM_MTX[mtx-1-p]  (align output bit position with matrix row)
    A = [dram[mtx - 1 - p] for p in range(mtx)]
    B = gf2_inverse(A, mtx)
    return [B[mtx - 1 - k] for k in range(mtx)]


# ------------------------------ encode/decode ------------------------------
def parity(x):
    return bin(x).count("1") & 1

def encode(addr, dram, mtx):
    res = 0
    for m in dram:
        res = (res << 1) | parity(addr & m)
    return res

def decode(res, addr_mtx, mtx):
    v = 0
    for m in addr_mtx:
        v = (v << 1) | parity(res & m)
    return v

def roundtrip_ok(dram, addr_mtx, mtx, trials=20000):
    mask = (1 << mtx) - 1
    for _ in range(trials):
        a = random.getrandbits(mtx) & mask
        if decode(encode(a, dram, mtx), addr_mtx, mtx) != a:
            return False
    return True


# -------------------------------- output -----------------------------------
def fmt(mask, mtx):
    return "0b" + format(mask, "0%db" % mtx)

def _field_sizes(cfg):
    return (cfg["BK_MASK"].bit_length(),
            cfg["COL_MASK"].bit_length(),
            cfg["ROW_MASK"].bit_length())

def _res_labels(cfg, mtx):
    """res (the DRAM coord) is built MSB-first as bank|col|row, so DRAM_MTX row i
    lands at res bit (mtx-1-i). Map each res bit position -> a 'bank/col/row bN'
    label, for annotating the inverse ADDR_MTX rows."""
    BK, COL, ROW = _field_sizes(cfg)
    lab = {}
    for i in range(mtx):
        pos = mtx - 1 - i
        if i < BK:
            lab[pos] = "bank b%d" % (BK - 1 - i)
        elif i < BK + COL:
            lab[pos] = "col b%d" % (COL - 1 - (i - BK))
        else:
            lab[pos] = "row b%d" % (ROW - 1 - (i - BK - COL))
    return lab

def render(dram, addr, cfg, mtx, functions, row_mask, name="recovered"):
    BK, COL, ROW = _field_sizes(cfg)
    labels = _res_labels(cfg, mtx)

    def dram_cmt(i, m):
        ab = " + ".join("b%d" % b for b in bits_of(m))
        if i < BK:
            return "0x%x bank b%d = addr %s" % (m, BK - 1 - i, ab)
        if i < BK + COL:
            return "col b%d = addr %s" % (COL - 1 - (i - BK), ab)
        return "row b%d = addr %s" % (ROW - 1 - (i - BK - COL), ab)

    def addr_cmt(k, m):
        return "addr b%d = %s" % (mtx - 1 - k,
                                  " + ".join(labels[p] for p in bits_of(m)))

    L = []
    L.append("// generated by mtx_gen.py  -- paste into DRAMAddr::initialize_configs()")
    L.append("// functions: " + " ".join(hex(f) for f in functions)
             + "   row: " + hex(row_mask))
    L.append("struct MemConfiguration %s = {" % name)
    # single-slot design: the IDENTIFIER's BANKS tag is only a lookup label and must
    # match Blacksmith's fixed DRAMAddr::Configs map key / NUM_BANKS (16), NOT 2^N.
    # The real bank width is BK_MASK below (N bits). Keeping it at 16 keeps the map
    # lookup in initialize() and get_memcfg_json() consistent for any N.
    L.append("    .IDENTIFIER = (CHANS(1UL) | DIMMS(1UL) | RANKS(1UL) | BANKS(16UL)),")
    L.append("    .BK_SHIFT  = %d," % cfg["BK_SHIFT"])
    L.append("    .BK_MASK   = (0b%s)," % format(cfg["BK_MASK"], "b"))
    L.append("    .ROW_SHIFT = %d," % cfg["ROW_SHIFT"])
    L.append("    .ROW_MASK  = (0b%s)," % format(cfg["ROW_MASK"], "b"))
    L.append("    .COL_SHIFT = %d," % cfg["COL_SHIFT"])
    L.append("    .COL_MASK  = (0b%s)," % format(cfg["COL_MASK"], "b"))
    L.append("    /* maps a virtual addr -> DRAM addr: bank | col | row */")
    L.append("    .DRAM_MTX = {")
    for i, m in enumerate(dram):
        L.append("        %s, /* %s */" % (fmt(m, mtx), dram_cmt(i, m)))
    L.append("    },")
    L.append("    /* maps a DRAM addr (bank | col | row) -> virtual addr */")
    L.append("    .ADDR_MTX = {")
    for k, m in enumerate(addr):
        L.append("        %s, /* %s */" % (fmt(m, mtx), addr_cmt(k, m)))
    L.append("    }")
    L.append("};")
    # the companion masks for DramAnalyzer::load_known_functions()
    L.append("")
    L.append("// for DramAnalyzer::load_known_functions():")
    L.append("//   bank_rank_functions = { %s };" %
             ", ".join(hex(f) for f in sorted(functions)))
    L.append("//   row_function = %s;" % hex(row_mask))
    return "\n".join(L)


# --------------------------------- main ------------------------------------
def run(functions, row_mask, mtx, out, name):
    dram, cfg = build_dram_mtx(functions, row_mask, mtx)
    addr = addr_mtx_from_dram(dram, mtx)
    if not roundtrip_ok(dram, addr, mtx):
        sys.exit("ERROR: round-trip failed -- matrix is not a valid bijection.")
    text = render(dram, addr, cfg, mtx, functions, row_mask, name)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w") as fh:
        fh.write(text + "\n")
    print(text)
    print("\n[ok] round-trip verified; written to %s" % out)
    return dram, addr


def selftest():
    funcs = [0x2040, 0x24000, 0x48000, 0x90000]
    row = 0x3ffe0000
    dram, cfg = build_dram_mtx(funcs, row, 30)
    addr = addr_mtx_from_dram(dram, 30)
    ok_d = dram == BS_SINGLE_DRAM
    ok_a = addr == BS_SINGLE_ADDR
    ok_r = roundtrip_ok(dram, addr, 30)
    print("single-rank DRAM_MTX matches Blacksmith : %s" % ok_d)
    print("single-rank ADDR_MTX matches Blacksmith : %s" % ok_a)
    print("round-trip bijection                    : %s" % ok_r)
    if not (ok_d and ok_a and ok_r):
        if not ok_d:
            print(" expected:", [hex(x) for x in BS_SINGLE_DRAM])
            print(" got     :", [hex(x) for x in dram])
        if not ok_a:
            print(" expected:", [hex(x) for x in BS_SINGLE_ADDR])
            print(" got     :", [hex(x) for x in addr])
        sys.exit(1)
    print("\nSELFTEST PASSED")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--functions", help="comma-separated bank/channel functions, "
                    "each as 0xHEX or a bit list like '6 13' or '6+13'")
    ap.add_argument("--row", help="row function: 0xHEX, a range '17-29', or a bit list")
    ap.add_argument("--mtx-size", type=int, default=MTX_DEFAULT,
                    help="matrix dimension (default 30)")
    ap.add_argument("--name", default="recovered", help="C++ struct name to emit")
    ap.add_argument("--out", default=os.path.join(OUT_DIR, "final_config.txt"),
                    help="output file (default: reven/out/final_config.txt)")
    ap.add_argument("--selftest", action="store_true",
                    help="verify generator reproduces Blacksmith's single-rank config")
    a = ap.parse_args()

    if a.selftest:
        selftest()
        sys.exit(0)
    if not a.functions or not a.row:
        ap.error("need --functions and --row (or use --selftest)")

    functions = [parse_func(p) for p in a.functions.split(",")]
    row_mask = parse_row(a.row)
    run(functions, row_mask, a.mtx_size, a.out, a.name)
