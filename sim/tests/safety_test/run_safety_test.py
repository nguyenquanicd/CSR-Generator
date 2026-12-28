"""Build workbooks and run safety-profile RTL regressions with Icarus."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from itertools import product
from pathlib import Path
import os
import re
import shutil
import subprocess
import sys

from openpyxl import Workbook

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT))
import CSR_Generation as generator


def workbook_rows(protocol, width, asynchronous, profile, mode, endian, guarded=True):
    return [
        ["Table - Configuration"], ["Module Name", "dut"], ["Protocol", protocol],
        ["Data Width", width], ["Address Width", 16], ["Asynchronous", asynchronous],
        ["AXI Outstanding Mode", mode], ["AHB Endian", endian], ["Strobe Mode", "HONOR"],
        ["Register Event Sideband", int(protocol == "APB4")],
        ["Read Outstanding Depth", 3], ["Write Outstanding Depth", 5],
        ["Safety Profile", profile], ["Safety Instance ID", "0x42"],
        ["Safety Access Timeout Cycles", 64], ["Safety CSR Base", "0x100"],
        ["Safety Injection", "GUARDED" if guarded else "OFF"],
        *([["Safety Stage Timeout Cycles", 64]] if profile == "ASIL_D" else []),
        ["REGISTER", "OFFSET", "BIT NAME", "BIT", "TYPE", "RESET", "DESC",
         "REP", "COUNT", "STRIDE", "MAX", "SAFETY_CLASS", "SAFE_VALUE", "SAFETY_REQ_ID"],
        ["ctrl", "0x04", None, None, None, "0x0", None, None, None, None, None, "SAFETY", "0x0", "SG-01"],
        [None, None, "value", f"[{width-1}:0]", "rw", "0x0", "Protected"],
        ["plain", "0x08", None, None, None, "0x0", "Ordinary"],
        [None, None, "value", f"[{width-1}:0]", "rw", "0x0", "Ordinary"],
    ]


def generate(folder, rows, vlsit_style=False):
    folder.mkdir(parents=True, exist_ok=True)
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    path = folder / "map.xlsx"
    workbook.save(path)
    previous = sys.argv
    try:
        sys.argv = [str(ROOT / "CSR_Generation.py"), str(path), workbook.active.title, "--out", str(folder)]
        if vlsit_style:
            sys.argv.append("--vlsit-style")
        with (folder / "generate.log").open("w", encoding="utf-8") as log, redirect_stdout(log):
            generator.main()
    finally:
        sys.argv = previous


def assert_bad_workbooks(work, profile):
    tests = [
        ("profile", "Safety Profile", "ASIL_C"),
        ("base_overlap", "Safety CSR Base", "0x4"),
        ("timeout", "Safety Access Timeout Cycles", 3),
        ("invalid_instance", "Safety Instance ID", 0),
    ]
    for name, setting, replacement in tests:
        data = workbook_rows("APB4", 32, 0, profile, "SINGLE", "LITTLE")
        modified = [([row[0], replacement] if row[0] == setting else row) for row in data]
        try:
            generate(work / name, modified)
        except SystemExit:
            if (work / name / "RTL" / "dut.sv").exists():
                raise RuntimeError(f"Rejected {name} workbook contains generated RTL")
        else:
            raise RuntimeError(f"Unexpected generation for {name} workbook")
    print(f"PASS {len(tests)} invalid workbook cases", flush=True)


def simulator(filelist, tb, case, iverilog, vvp, top="tb_safety_profile", pass_marker="PASS safety"):
    folder = filelist.parent.parent
    # Icarus needs filelist paths relative to its working directory.
    executable = folder / f"{case}.vvp"
    executable.unlink(missing_ok=True)
    srcs = [line for line in filelist.read_text(encoding="utf-8").splitlines() if line and not line.startswith("//")]
    compile_result = subprocess.run(
        [iverilog, "-g2012", "-s", top, "-o", str(executable), str(tb), *srcs],
        cwd=filelist.parent, capture_output=True, text=True, errors="replace", timeout=180,
    )
    text = compile_result.stdout + compile_result.stderr
    log_prefix = "" if top == "tb_safety_profile" else f"{top}."
    compile_log = folder / f"{log_prefix}compile.log"
    compile_log.write_text(text, encoding="utf-8")
    # Some Windows Icarus builds exit with a host exception after emitting a valid VVP file.
    host_exception_after_emit = (
        os.name == "nt" and compile_result.returncode in {3221225477, -1073741819, 1}
        and executable.is_file() and not re.search(r"\b(?:error|fatal):", text, re.I)
    )
    if compile_result.returncode and not host_exception_after_emit:
        raise RuntimeError(f"{case}: compile failed; see {compile_log}\n{text[-2000:]}")
    result = subprocess.run(
        [vvp, str(executable)], cwd=folder, capture_output=True, text=True, errors="replace", timeout=60,
    )
    text = result.stdout + result.stderr
    run_log = folder / f"{log_prefix}run.log"
    run_log.write_text(text, encoding="utf-8")
    passed = next((line for line in text.splitlines() if line.startswith(pass_marker)), None)
    if result.returncode or passed is None:
        raise RuntimeError(f"{case}: simulation failed; see {run_log}\n{text[-2200:]}")
    return f"{case}: {passed}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", required=True, type=Path, help="Directory for generated workbooks, RTL and logs")
    parser.add_argument("--case", default=".*", help="Regex filter on case names")
    parser.add_argument("--jobs", default=3, type=int)
    parser.add_argument("--negative", action="store_true")
    parser.add_argument("--vlsit-style", action="store_true")
    args = parser.parse_args()

    iverilog = shutil.which("iverilog")
    vvp = shutil.which("vvp")
    if not iverilog or not vvp:
        parser.error("iverilog and vvp must be present on PATH")
    work = args.work_dir.resolve()
    if args.negative:
        assert_bad_workbooks(work / "invalid", "ASIL_B")

    variants = [
        *[("APB4", width, "SINGLE", "LITTLE") for width in (8, 16, 32)],
        *[("AXI4-Lite", 32, mode, "LITTLE") for mode in ("SINGLE", "READ_WRITE", "QUEUED")],
        *[("AHB-Lite", 32, "SINGLE", endian) for endian in ("LITTLE", "BE8", "BE32")],
    ]
    id_by_protocol = {"APB4": 0, "AXI4-Lite": 1, "AHB-Lite": 2}
    id_by_endian = {"LITTLE": 0, "BE8": 1, "BE32": 2}
    template = (HERE / "tb_safety_profile.sv.in").read_text(encoding="utf-8")
    cases = []
    response_fifo_filelist = None
    sweep = [(*variant, clock, safety, True)
             for variant, clock, safety in product(variants, (0, 1), ("ASIL_B", "ASIL_D"))]
    sweep += [(protocol, 32, "SINGLE", "LITTLE", 0, safety, False)
              for protocol, safety in product(id_by_protocol, ("ASIL_B", "ASIL_D"))]
    for protocol, width, mode, endian, asynchronous, profile, guarded in sweep:
        label = f"{protocol}-{width}-{mode}-{endian}-async{asynchronous}-{profile}"
        if not guarded:
            label += "-no-injection"
        if not re.search(args.case, label, re.I):
            continue
        folder = work / label
        generate(folder, workbook_rows(protocol, width, asynchronous, profile, mode, endian, guarded), args.vlsit_style)
        tb = folder / "tb.sv"
        replacements = {
            "WIDTH": width, "ASYNC": asynchronous, "IS_D": int(profile == "ASIL_D"),
            "PROTOCOL": id_by_protocol[protocol], "ENDIAN": id_by_endian[endian], "GUARDED": int(guarded),
        }
        tb.write_text(re.sub(r"@(\w+)@", lambda m: str(replacements[m[1]]), template), encoding="utf-8")
        filelist = folder / "RTL" / "filelist.f"
        cases.append((filelist, tb, label, iverilog, vvp))
        if response_fifo_filelist is None and protocol != "APB4" and not asynchronous and profile == "ASIL_B":
            response_fifo_filelist = filelist
    if not cases:
        parser.error("no case matched --case")

    errors = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        futures = [pool.submit(simulator, *case) for case in cases]
        for future in futures:
            try:
                print(future.result(), flush=True)
            except Exception as exc:
                errors.append(str(exc))
                print(exc, flush=True)
    print(f"{len(cases)-len(errors)}/{len(cases)} safety configurations passed", flush=True)
    if response_fifo_filelist is not None:
        try:
            print(simulator(response_fifo_filelist, HERE / "tb_sync_response_fifo.sv", "sync_response_fifo",
                            iverilog, vvp, "tb_sync_response_fifo", "PASS sync ASIL-B response FIFO"), flush=True)
        except RuntimeError as exc:
            print(exc, flush=True)
            return 1
    return bool(errors)


if __name__ == "__main__":
    sys.exit(main())

