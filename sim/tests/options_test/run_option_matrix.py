"""Generate actual workbook configurations and elaborate each RTL top with Icarus."""

import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stderr, redirect_stdout
import csv
from dataclasses import asdict, dataclass, replace
from hashlib import sha256
from itertools import product
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from openpyxl import Workbook


@dataclass(frozen=True)
class Case:
    protocol: str
    width: int = 32
    asynchronous: int = 0
    strobe: str = "HONOR"
    variant: str = "SINGLE"
    events: int = 0
    profile: str = "OFF"
    injection: str = "OFF"
    style: bool = False
    read_depth: int = 3
    write_depth: int = 5
    address_width: int = 16
    fixture: str = "basic"


def cases():
    profiles = (("OFF", "OFF"), ("ASIL_B", "OFF"), ("ASIL_B", "GUARDED"),
                ("ASIL_D", "OFF"), ("ASIL_D", "GUARDED"))
    variants = (
        *(Case("APB4", width=width, events=evt) for width, evt in product((8, 16, 32), (0, 1))),
        *(Case("AXI4-Lite", variant=mode) for mode in ("SINGLE", "READ_WRITE", "QUEUED")),
        *(Case("AHB-Lite", variant=endian) for endian in ("LITTLE", "BE8", "BE32")),
    )
    for variant, clock, strobe, (profile, injection), style in product(
            variants, (0, 1), ("HONOR", "REJECT"), profiles, (False, True)):
        yield replace(variant, asynchronous=clock, strobe=strobe,
                      profile=profile, injection=injection, style=style)

    for clock, read, write in product((0, 1), range(1, 9), range(1, 9)):
        yield Case("AXI4-Lite", asynchronous=clock, variant="QUEUED", read_depth=read,
                   write_depth=write, fixture="depth-grid")

    representative = (Case("APB4", width=8), Case("APB4", width=16), Case("APB4", events=1),
                      Case("AXI4-Lite", variant="QUEUED"), Case("AHB-Lite", variant="BE32"))
    for variant, clock, style in product(representative, (0, 1), (False, True)):
        common = dict(asynchronous=clock, style=style)
        yield replace(variant, **common, address_width=max(1, (variant.width // 8).bit_length() - 1),
                      fixture="minimum-address")
        yield replace(variant, **common, address_width=32, fixture="high-address")
        yield replace(variant, **common, fixture="all-fields")
        yield replace(variant, **common, address_width=32, fixture="high-address", profile="ASIL_D", injection="GUARDED")

    for protocol, profile in product(("APB4", "AXI4-Lite", "AHB-Lite"), ("ASIL_B", "ASIL_D")):
        yield Case(protocol, profile=profile, asynchronous=1, injection="GUARDED",
                   variant="BE8" if protocol == "AHB-Lite" else "SINGLE", fixture="max-protected")


def address_cases():
    for protocol, width in (("APB4", 8), ("APB4", 16), ("APB4", 32), ("AXI4-Lite", 32), ("AHB-Lite", 32)):
        minimum = max(1, (width // 8).bit_length() - 1)
        variant = "LITTLE" if protocol == "AHB-Lite" else "SINGLE"
        for address_width in range(minimum, 33):
            yield Case(protocol, width=width, variant=variant, address_width=address_width, fixture="high-address")


def register_row(name, offset, bits, *, repeat=None, protected=False):
    row = [name, offset, None, None, None, 0, None, *(repeat or (None,) * 4)]
    if protected:
        row.extend(["SAFETY", 0, "SG-01"])
    yield row
    for field, selection, kind in bits:
        yield [None, None, field, selection, kind, 0]


def write_book(path, top, case, bit_types):
    wb = Workbook()
    ws = wb.active
    width_bytes = case.width // 8
    ws.append(["Table - Configuration"])
    settings = {
        "Module Name": top, "Protocol": case.protocol, "Data Width": case.width,
        "Address Width": case.address_width, "Asynchronous": case.asynchronous,
        "Strobe Mode": case.strobe, "Register Event Sideband": case.events,
        "AXI Outstanding Mode": case.variant if case.protocol == "AXI4-Lite" else "SINGLE",
        "Read Outstanding Depth": case.read_depth, "Write Outstanding Depth": case.write_depth,
        "AHB Endian": case.variant if case.protocol == "AHB-Lite" else "LITTLE", "Safety Profile": case.profile,
    }
    max_aligned = (1 << case.address_width) - width_bytes
    diag_base = 0x800 if case.fixture == "max-protected" else 0x100
    if case.fixture == "high-address":
        diag_base = (1 << case.address_width) - 8 * width_bytes
    safe = case.profile != "OFF"
    if safe:
        addr_edge = case.fixture == "high-address"
        settings.update({
            "Safety Instance ID": 65535 if addr_edge else 1,
            "Safety CSR Base": diag_base,
            "Safety Access Timeout Cycles": 65535 if addr_edge else 4,
            "Safety Injection": case.injection,
            "Safety PPROT Mask": 7 if addr_edge and case.protocol == "APB4" else 0,
            "Safety PPROT Value": 5 if addr_edge and case.protocol == "APB4" else 0,
        })
        if case.profile == "ASIL_D":
            settings["Safety Stage Timeout Cycles"] = 65535 if addr_edge else 4
    for key, value in settings.items():
        ws.append([key, value])
    ws.append(["REGISTER", "OFFSET", "BIT NAME", "BIT", "TYPE", "RESET", "DESC",
               "REPEAT MODE", "COUNT / DEFAULT", "OFFSET STRIDE", "MAX COUNT", "SAFETY_CLASS", "SAFE_VALUE", "SAFETY_REQ_ID"])
    full_word = [("value", f"[{case.width - 1}:0]", "rw")]
    if case.fixture == "max-protected":
        for i in range(256):
            for row in register_row(f"ctrl_{i}", i * width_bytes, full_word, protected=True):
                ws.append(row)
    else:
        start = (diag_base - width_bytes if safe else max_aligned) if case.fixture == "high-address" else 0
        for row in register_row("ctrl", start, full_word, protected=safe):
            ws.append(row)
    if case.fixture == "all-fields":
        for i, kind in enumerate(bit_types, start=1):
            field = "reserved" if kind == "ro" else "value"
            fields = [(field, "[0]", kind)]
            if kind == "ro":
                fields += [("readable", "[1]", kind), ("reserved", "[2]", kind)]
            for row in register_row(f"field_{i}", i * width_bytes, fields):
                ws.append(row)
        for row in register_row("fixed", 0x40, full_word, repeat=("FIXED", 2, 2 * width_bytes, None)):
            ws.append(row)
        for row in register_row("bank", 0x70, full_word, repeat=("PARAMETERIZED", 2, 2 * width_bytes, 4)):
            ws.append(row)
    wb.save(path)
    wb.close()


def generate(generator, folder, top, case):
    folder.mkdir(parents=True, exist_ok=True)
    filename = folder / "map.xlsx"
    write_book(filename, top, case, sorted(generator.VALID_BIT_TYPES))
    saved = sys.argv
    try:
        sys.argv = [generator.__file__, str(filename), "Sheet", "--out", str(folder), "--author", "CSR option audit"]
        if case.style:
            sys.argv.append("--vlsit-style")
        with (folder / "generate.log").open("w", encoding="utf-8") as log, redirect_stdout(log), redirect_stderr(log):
            generator.main()
    finally:
        sys.argv = saved
    rtl = folder / "RTL"
    filelist = (rtl / "filelist.f").read_text(encoding="utf-8").splitlines()
    files = [rtl / l.strip() for l in filelist if l.strip() and not l.lstrip().startswith("//")]
    top_source = rtl / f"{top}.sv"
    assert top_source in files and all(f.is_file() for f in files), files
    supports = sorted([f for f in files if f != top_source], key=lambda f: f.name)
    signature = tuple((f.name, sha256(f.read_bytes()).hexdigest()) for f in supports)
    return signature, top_source, supports


def elaborate(job, output_dir, iverilog):
    batch, batch_cases = job
    exe = output_dir / f"{batch}.vvp"
    exe.unlink(missing_ok=True)
    roots = [top for top, _, _ in batch_cases]
    srcs = [source for _, source, _ in batch_cases] + batch_cases[0][2]
    cmd = [iverilog, "-g2012", "-o", str(exe), *(arg for top in roots for arg in ("-s", top)), *map(str, srcs)]
    try:
        r = subprocess.run(cmd, cwd=output_dir, capture_output=True, text=True, errors="replace", timeout=240)
        text = r.stdout + r.stderr
        host_exception = os.name == "nt" and r.returncode in (1, -1073741819, 3221225477)
        error = re.search(r"(?:\berror:|\bsyntax error|\bfatal:|assert:)", text, re.IGNORECASE)
        passed = (r.returncode == 0 or host_exception) and exe.is_file() and exe.stat().st_size > 0 and not error
    except subprocess.TimeoutExpired:
        text = "Icarus did not finish elaboration within 240 seconds.\n"
        passed = False
    (output_dir / f"{batch}.log").write_text(text, encoding="utf-8")
    exe.unlink(missing_ok=True)
    return batch, roots, passed


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--case", default=".*", help="Filter on the original case description")
    parser.add_argument("--jobs", type=int, default=5)
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--address-grid", action="store_true", help="Elaborate every supported address width")
    args = parser.parse_args()
    args.work = args.work.resolve()
    sys.path.insert(0, str(args.source.resolve()))
    import CSR_Generation as generator

    iverilog = shutil.which("iverilog")
    if not iverilog:
        parser.error("iverilog is required on PATH")
    args.work.mkdir(parents=True, exist_ok=True)
    output_dir = args.work / "compile"
    output_dir.mkdir(exist_ok=True)
    variants = address_cases() if args.address_grid else cases()
    matrix = [case for case in variants if re.search(args.case, str(case), re.IGNORECASE)]
    groups, records = defaultdict(list), {}
    for i, case in enumerate(matrix, start=1):
        top = f"csr_option_{i:04d}"
        folder = args.work / top
        records[top] = {"top": top, **asdict(case), "generation": "PASS", "elaboration": "PENDING", "log": ""}
        try:
            signature, source, supports = generate(generator, folder, top, case)
            groups[signature].append((top, source, supports))
        except (SystemExit, Exception) as error:
            records[top].update(generation="FAIL", elaboration="SKIP", log=f"{top}/generate.log")
            print(f"Generation failed: {top} {case}: {error!r}", flush=True)
        if i % 40 == 0:
            print(f"Generated {i}/{len(matrix)} workbook variants", flush=True)

    jobs = []
    for configs in groups.values():
        for start in range(0, len(configs), args.batch):
            jobs.append((f"batch_{len(jobs) + 1:03d}", configs[start:start + args.batch]))
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for batch, roots, passed in pool.map(lambda job: elaborate(job, output_dir, iverilog), jobs):
            for top in roots:
                records[top].update(elaboration="PASS" if passed else "FAIL", log=f"compile/{batch}.log")
            print(f"{batch}: {'PASS' if passed else 'FAIL'} ({len(roots)} elaborated tops)", flush=True)

    with (args.work / "options.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(next(iter(records.values()))))
        writer.writeheader()
        writer.writerows(records.values())
    passed = sum(row["elaboration"] == "PASS" for row in records.values())
    print(f"{passed}/{len(records)} option configurations generated and elaborated", flush=True)
    return passed != len(records)


if __name__ == "__main__":
    sys.exit(main())
