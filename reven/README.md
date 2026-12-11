

```bash
cd /home/rishabhmeel/blacksmith/reven
sudo bash run.sh


cd ~/blacksmith/reven
python3 src/mtx_gen.py --functions "7 14,15 18,16 19,17 20,8 9 12 13 18 19" --row 18-29
# these 4 bit functions got from re


python3 src/reven_patch.py --thresh 430
python3 src/reven_patch.py --write --thresh 430

```


```bash
mkdir build \ 
  && cd build \
  && cmake .. \
  && make -j$(nproc)


sudo ./blacksmith --dimm-id 1 --runtime-limit 21600 --ranks 1 --sweeping  
```


things at the valley bottom is the thresh













# re — DRAM address-function reverse engineering

**Credit:** `measure.cpp` / `measure.h` and the `measure` tool are from the **DRAMA**
project (Pessl, Gruss, Maurice, Schwarz, Mangard — *USENIX Security 2016*; repo
`IAIK/drama`). `run.sh`, the `src/` scripts and this README were added to drive it
and port its output into Blacksmith's hardcoded DRAM config.

## Purpose
`measure` recovers the DRAM addressing **XOR functions** (bank/rank/channel) via
row-buffer-conflict timing. Those functions feed Blacksmith's `DRAMAddr` matrices.

## Layout
- `re/` — DRAMA RE tool (`measure.cpp/.h`, `Makefile`). `make -C re` to build. Needs
  **root** (`/proc/self/pagemap`).
- `src/` — the porter scripts:
  - `probe.c` — THRESH timing probe: rdtscp/clflush latency histogram on a 1 GB hugepage.
  - `mtx_gen.py` — builds Blacksmith's `DRAM_MTX` + GF(2)-inverse `ADDR_MTX` from the
    functions + row bits. `--selftest` reproduces Blacksmith's single-rank config exactly.
    Writes `out/final_config.txt`. Does **not** edit Blacksmith.
  - `reven_patch.py` — applies `out/final_config.txt` onto the parent checkout.
- `out/` — all generated output: `functions.txt`, `final_config.txt`, `tmp/run_*.txt`,
  and the built `probe` binary.
- `run.sh` — one shot: disables turbo, prints dmidecode topology, runs `measure` N times,
  writes mem config + **stability ranking of complete runs only** to `out/functions.txt`,
  then builds + runs `src/probe.c` and appends the THRESH histogram.
  Edit the config block up top: `RUNS / READS(-n) / RAM(-p) / SETS(-s) / CORE`.

## This machine
i7-8700 (Coffee Lake), 2×8GB single-rank DDR4-2400, dual-channel → **32 sets** (`-s 32`).
`NUM_BANKS=16`, `CHANNEL=2`, `DIMM=1`, `num_ranks=1`.

## Address layout  (DRAM coord = `bank | col | row`, single-rank DDR4, 30-bit = 1 GB page)
| field | bits | shift | meaning |
|---|---|---|---|
| BK  | 4  | 26 | bank XOR functions |
| COL | 13 | 13 | low address bits |
| ROW | 13 | 0  | **row = addr bits 17–29** (`row_function 0x3ffe0000`) |

If the channel is folded in (5 functions): `BK=5`, `ROW=12` → row bits 18–29 (`0x3ffc0000`).
Hex masks are bit sets: `0x2040` = bits {6,13}; `17-29` = bits 17..29 set.

## Where the functions go in Blacksmith
- `DramAnalyzer::load_known_functions()` — `bank_rank_functions` + `row_function` (hex masks).
- `DRAMAddr::initialize_configs()` — `DRAM_MTX` / `ADDR_MTX` + the shifts/masks.
- `THRESH` (`GlobalDefines.hpp`) — row-conflict cycle cutoff; read it from the `src/probe.c`
  histogram gap (printed at the end of `out/functions.txt` by `run.sh`).
- **Channel:** Blacksmith finds banks by *timing*, so the channel bit isn't required — drop it
  to match Blacksmith (4 funcs), or fold it as a 5th function for full 32-set coverage.

## Workflow
```
sudo bash run.sh            # -> out/functions.txt ; check "complete runs: N / RUNS"
# pick stable functions: count == complete-runs AND high confidence (~100%)
# read the THRESH valley from the histogram at the end of out/functions.txt
python3 src/mtx_gen.py --functions "6 13,14 17,15 18,16 19" --row 17-29
python3 src/reven_patch.py                   # dry run: shows the diff onto the parent checkout
python3 src/reven_patch.py --write --thresh <valley>
```
Clean timings: turbo off (run.sh does it), pin CORE, no other load. Trust only runs that
reached all 32 sets.
