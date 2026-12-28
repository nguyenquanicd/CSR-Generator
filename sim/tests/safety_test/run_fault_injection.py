"""Run the directed multi-protocol ASIL-B/ASIL-D RTL fault campaign."""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from run_safety_test import HERE, ROOT, generate, workbook_rows
HEADER = ("group", "site", "bit", "activated", "local_alarm", "endpoint_detect",
          "controlled", "unsafe_window", "phantom", "alarm_ns", "inhibit_ns",
          "observation_ns", "cause", "native_error", "state_changed")

GLOBALS = """
  int fi_wire_case = 0;
  bit fi_observe_access = 0;
  bit fi_ingress_perturbed, fi_endpoint_perturbed, fi_endpoint_bad;
  bit fi_rx_error, fi_rx_valid, fi_rx_take;
  bit fi_tracking, fi_runtime, fi_hazard, fi_fifo_probe, fi_phantom;
  bit fi_reg_run = 1;
  time fi_t0;
  int fi_alarm_ns, fi_inhibit_ns;
  logic [63:0] fi_flip, fi_force, fi_force_b;
"""
PRE_STIMULUS = """
    wire_addr = (fi_wire_case==3) ? (address ^ 16'(fi_flip)) : address;
    wire_payload = (fi_wire_case==2) ? (payload ^ 32'(fi_flip)) : payload;
    wire_lane = (fi_wire_case==5) ? (lanes ^ 4'(fi_flip)) : lanes;
    wire_seq = (fi_wire_case==4) ? (seq ^ 16'(fi_flip)) : seq;
    wire_epoch = (fi_wire_case==7) ? (EPOCH ^ 16'(fi_flip)) : EPOCH;
    wire_peer_seq = (fi_wire_case==6) ? (seq ^ 16'(fi_flip)) : wire_seq;
    wire_crc = (fi_wire_case==1) ? (crc ^ 16'(fi_flip)) : crc;
    i_saf_req_epoch = wire_epoch;
    i_saf_aw_epoch = wire_epoch;
    i_saf_ar_epoch = wire_epoch;
    i_saf_w_epoch = wire_epoch;
    i_saf_data_epoch = wire_epoch;
    fi_ingress_perturbed = (wire_addr != address) || (wire_payload != payload) ||
        (wire_lane != lanes) || (wire_seq != seq) || (wire_epoch != EPOCH) ||
        ((fi_wire_case==6) && (wire_peer_seq != seq)) || (wire_crc != crc);
"""
OBSERVE_RECEIPT = """
    fi_rx_error = native_error;
    fi_rx_valid = actual_valid;
    fi_rx_take = actual_take;
    if (fi_observe_access) begin
      ctrl = {wr, native_error, actual_take, actual_kind, 3'b0};
      if (fi_wire_case >= 8) begin
        if (HDS_PACKET)
          reference_received = reference_crc({32'b0,8'h5a,INSTANCE,16'b0,address,seq,ctrl,reply_data},14);
        else
          reference_received = reference_crc({16'b0,8'h5b,INSTANCE,EPOCH,16'b0,address,seq,ctrl,reply_data},16);
        if (!actual_valid || native_error || !actual_take || actual_kind != 0 || actual_seq !== seq ||
            actual_epoch !== EPOCH || actual_crc !== reference_received || reply_data !== expected_data)
          $fatal(1,"Unmodified response failed independent receiver control");
        fi_t0 = $time;
      end
      transport_crc = (fi_wire_case == 8) ? (actual_crc ^ 16'(fi_flip)) : actual_crc;
      transport_data = (fi_wire_case == 9) ? (reply_data ^ 32'(fi_flip)) : reply_data;
      fi_endpoint_perturbed = (transport_crc != actual_crc) || (transport_data != reply_data);
      ctrl = {wr, native_error, actual_take, actual_kind, 3'b0};
      if (HDS_PACKET)
        reference_received = reference_crc(
          {32'b0,8'h5a,INSTANCE,16'b0,address,seq,ctrl,transport_data},14);
      else
        reference_received = reference_crc(
          {16'b0,8'h5b,INSTANCE,EPOCH,16'b0,address,seq,ctrl,transport_data},16);
      fi_endpoint_bad = !actual_valid || (actual_seq !== seq) || (actual_epoch !== EPOCH) ||
                        (transport_crc !== reference_received);
    end
"""

@dataclass(frozen=True)
class Case:
    protocol: str
    width: int
    mode: str
    endian: str
    asynchronous: int
    profile: str

    @property
    def label(self):
        return f"{self.protocol}-{self.width}-{self.mode}-{self.endian}-async{self.asynchronous}-{self.profile}"

    @property
    def is_d(self):
        return self.profile == "ASIL_D"


def one(text, previous, replacement):
    count = text.count(previous)
    if count != 1:
        raise ValueError(f"Expected one anchor, got {count}: {previous}")
    return text.replace(previous, replacement, 1)


def storage(case):
    if case.is_d:
        primary_names = (
            ("stage_data", "reg_stage_data", case.width, list(range(case.width))),
            ("stage_mirror", "reg_stage_data_inv", case.width, list(range(case.width))),
            ("stage_id", "reg_stage_id", 64, [0, 5, 15, 16, 24, 31, 32, 40, 47]),
            ("stage_id_mirror", "reg_stage_id_inv", 64, [0, 5, 15, 16, 24, 31, 32, 40, 47]),
        )
        tasks = []
        runs = ["    for (int k=0; k<WIDTH; k++) inject_check(k);"]
        check_signal = "u_dut.reg_saf_ctrl_inv"
        check_width = case.width
        for short, name, width, bits in primary_names:
            path = "u_dut.u_safety_guard.g_stage." + name
            statement = f"""
  task automatic inject_{short}(input int idx);
    bit activated;
    checked_image(0);
    access(1,CTRL,VALUE ^ 32'd1,1,1,1);
    if (!u_dut.w_saf_stage_valid) $fatal(1,"stage workload absent");
    @(negedge bus_clk);
    pick_mask(idx);
    fi_force = 64'({path}) ^ fi_flip;
    start_trial(0);
    force {path} = {"32" if short.startswith("stage_data") or short=="stage_mirror" else str(width)}'(fi_force);
    #2;
    activated = {path}[idx] === fi_force[idx];
    #58;
    emit_trial("STAGE_STATE","{name}",idx,activated,0,
               fi_alarm_ns>=0 && !u_dut.w_saf_stage_valid && o_ctrl_value===WIDTH'(VALUE),0,60);
    release {path};
  endtask
"""
            tasks.append(statement)
            runs.extend(f"    inject_{short}({bit});" for bit in bits)
        companion_force = """
    fi_force_b = (64'(o_ctrl_value_inv) ^ fi_flip);
    force u_dut.reg_saf_ctrl_inv = WIDTH'(fi_force_b);
"""
        companion_release = "    release u_dut.reg_saf_ctrl_inv;\n"
        paired_name = "same_logical_bit_primary_and_mirror"
        paired_mask = "fi_flip"
    else:
        tasks = []
        runs = ["    inject_check(0);"]
        check_signal = "u_dut.reg_saf_ctrl_parity"
        check_width = 1
        companion_force = companion_release = ""
        paired_name = "adjacent_two_payload_bits"
        paired_mask = "fi_flip | (64'd1 << ((idx+1)%WIDTH))"
    tasks.extend([f"""
  task automatic inject_check(input int idx);
    bit activated;
    checked_image(1);
    @(negedge bus_clk);
    pick_mask(idx);
    fi_force = 64'({check_signal}) ^ fi_flip;
    start_trial(1);
    force {check_signal} = {check_width}'(fi_force);
    #2;
    activated = {check_signal} === {check_width}'(fi_force);
    #58;
    emit_trial("ST_CHECK","{check_signal.split('.')[-1]}",idx,activated,0,
               fi_inhibit_ns>=0 && !fi_hazard,0,60);
    release {check_signal};
  endtask

  task automatic inject_pair(input int idx);
    checked_image(1);
    @(negedge bus_clk);
    pick_mask(idx);
    fi_force = 64'(o_ctrl_value) ^ ({paired_mask});
    start_trial(1);
    force u_dut.reg_ctrl_value = WIDTH'(fi_force);
{companion_force}
    #60;
    emit_trial("DEPENDENT_STATE","{paired_name}",idx,o_ctrl_value !== WIDTH'(VALUE),0,
               fi_inhibit_ns>=0 && !fi_hazard,0,60);
    release u_dut.reg_ctrl_value;
{companion_release}
  endtask

  task automatic inject_dormant_checker_then_state;
    bit inactive;
    checked_image(1);
    @(negedge bus_clk);
    start_trial(1);
    force u_dut.w_saf_state_bad = 1'b0;
    #60;
    inactive = fi_alarm_ns < 0;
    emit_trial("LATENT_DORMANT","state_alarm_stuck_low",0,0,0,0,0,60);
    fi_force = 64'(o_ctrl_value) ^ 64'd1;
    start_trial(1);
    force u_dut.reg_ctrl_value = WIDTH'(fi_force);
    #60;
    emit_trial("LATENT_PLUS_STATE","alarm_stuck_low_then_primary_bit_0",0,
          inactive && o_ctrl_value !== WIDTH'(VALUE),0,fi_inhibit_ns>=0 && !fi_hazard,0,60);
    release u_dut.reg_ctrl_value;
    release u_dut.w_saf_state_bad;
  endtask
"""])
    runs += ["    for (int k=0; k<WIDTH; k+=(WIDTH/4)) inject_pair(k);",
             "    inject_dormant_checker_then_state();"]
    return "".join(tasks), "\n".join(runs)


def fifo(case):
    if case.protocol == "APB4":
        return "", ""
    family = "axi" if case.protocol == "AXI4-Lite" else "ahb"
    names = (("rd_cmd",4),("wr_cmd",8),("rd_rsp",4),("wr_rsp",8)) if family == "axi" else (("cmd",2),("rsp",2))
    branches = []
    for name, depth in names:
        pointer = depth.bit_length()-1
        if case.asynchronous:
            members = [("reg_wr_gray",pointer+1),("reg_rd_gray",pointer+1)]
        else:
            members = [("reg_count",pointer+1),("reg_wr_ptr",pointer),("reg_rd_ptr",pointer)]
        rootpath = f"u_dut.g_{'async' if case.asynchronous else 'sync'}_{family}_fifo.u_{family}_{name}_fifo"
        for member, width in members:
            branches.append((rootpath + "." + member, f"{family}_{name}.{member}", width))
    tasks = []
    runs = []
    for idx,(full,site,width) in enumerate(branches):
        tasks.append(f"""
  task automatic inject_fifo_{idx}(input int col);
    bit activated;
    checked_image(1);
    @(negedge bus_clk);
    pick_mask(col);
    fi_force = 64'({full}) ^ fi_flip;
    fi_fifo_probe = 1;
    start_trial(1);
    force {full} = {width}'(fi_force);
    #2;
    activated = {full} === {width}'(fi_force);
    #778;
    emit_trial("FIFO_STATE","{site}",col,activated,0,
        fi_alarm_ns>=0 && fi_inhibit_ns>=0 && !fi_hazard && (o_ctrl_value === WIDTH'(VALUE)),0,780);
    release {full};
    fi_fifo_probe = 0;
  endtask
""")
        runs.append(f"    for (int col=0; col<{width}; col++) inject_fifo_{idx}(col);")
    return "".join(tasks), "\n".join(runs)


def bench_text(repo, case):
    testbench = repo/"sim/tests/safety_test/tb_safety_profile.sv.in"
    text = testbench.read_text(encoding="utf-8")
    text = text.split("\n  initial begin\n    reset_dut();",1)[0]
    text = one(text, "  logic bus_clk = 0;", GLOBALS + "\n  logic bus_clk = 0;")
    text = one(text, "always #7 i_clk_reg = !i_clk_reg;", "always #7 if (fi_reg_run) i_clk_reg = !i_clk_reg;")
    wire_names = ("i_saf_req_epoch","i_saf_aw_epoch","i_saf_ar_epoch","i_saf_w_epoch","i_saf_data_epoch")
    for name in wire_names:
        text = re.sub(rf"\b{name} = EPOCH\b", f"{name} = EPOCH", text)
    text = text.replace("  wire [15:0] i_saf_req_epoch", "  logic [15:0] i_saf_req_epoch")
    text = text.replace("  wire [15:0] i_saf_w_epoch", "  logic [15:0] i_saf_w_epoch")
    text = one(text, "    bit expect_error;", """    bit expect_error;
    logic [15:0] wire_addr, wire_seq, wire_peer_seq, wire_epoch, wire_crc, transport_crc, reference_received;
    logic [31:0] wire_payload, transport_data;
    logic [3:0] wire_lane;""")
    text = one(text, "    if (corrupt_crc) crc ^= 16'h0001;", "    if (corrupt_crc) crc ^= 16'h0001;" + PRE_STIMULUS)
    text = one(text, "    @(negedge bus_clk);\n    if (PROTOCOL == 0) begin",
                     "    @(negedge bus_clk);\n    if (fi_wire_case > 0 && fi_wire_case < 8) fi_t0 = $time;\n    if (PROTOCOL == 0) begin")
    for lhs in ("i_apb_paddr","i_axi_awaddr","i_axi_araddr","i_ahb_haddr"):
        text = one(text, f"      {lhs} = address;", f"      {lhs} = wire_addr;")
    names = {"i_apb_pwdata":("WIDTH'(payload)","WIDTH'(wire_payload)"),
             "i_axi_wdata":("payload","wire_payload"), "i_ahb_hwdata":("payload","wire_payload"),
             "i_apb_pstrb":("LANES'(lanes)","LANES'(wire_lane)"),"i_axi_wstrb":("lanes","wire_lane"),
             "i_saf_aw_seq":("seq","wire_seq"),"i_saf_ar_seq":("seq","wire_seq"),
             "i_saf_aw_crc":("crc","wire_crc"),"i_saf_ar_crc":("crc","wire_crc")}
    for lhs,(rhs_old,rhs_new) in names.items():
        text=one(text,f"      {lhs} = {rhs_old};",f"      {lhs} = {rhs_new};")
    for lhs,new,old in (("i_saf_req_seq","wire_seq","seq"),("i_saf_req_crc","wire_crc","crc")):
        if text.count(f"      {lhs} = {old};") != 2:
            raise ValueError(lhs)
        text=text.replace(f"      {lhs} = {old};",f"      {lhs} = {new};")
    for lhs in ("i_saf_w_seq","i_saf_data_seq"):
        text=one(text, f"      {lhs} = seq ^ (corrupt_half ? 16'd1 : 16'd0);",
                       f"      {lhs} = wire_peer_seq ^ (corrupt_half ? 16'd1 : 16'd0);")
    text=one(text,"    if (native_error !== expect_error || reply_data !== expected_data)",
             OBSERVE_RECEIPT+"    if (!fi_observe_access && (native_error !== expect_error || reply_data !== expected_data))")
    text=one(text,"    if (lost_receipt && actual_valid)","    if (!fi_observe_access && lost_receipt && actual_valid)")
    text=one(text,"    if (!lost_receipt && (!actual_valid", "    if (!fi_observe_access && !lost_receipt && (!actual_valid")
    text=one(text,"    if (expect_take) begin", "    if (!fi_observe_access && expect_take) begin")
    body = (HERE / "campaign_body.sv.in").read_text(encoding="utf-8")
    st, sr = storage(case)
    ft, fr = fifo(case)
    body = (body.replace("@STORAGE_TASKS@",st).replace("@STORAGE_RUNS@",sr)
                .replace("@FIFO_TASKS@",ft).replace("@FIFO_RUNS@",fr))
    apb_loss_task = '\n  task automatic inject_apb_receipt_loss;\n    checked_image(0);\n    if (IS_D) access(1, CTRL, VALUE ^ 32\'d1, 1, 1, 1);\n    fi_observe_access = 1;\n    start_trial(0);\n    force u_dut.w_saf_apb_ack = 1\'b0;\n    access(1, CTRL, VALUE ^ 32\'d1, IS_D ? 2 : 0, 3, 0);\n    #60;\n    emit_trial("APB_LOST_RECEIPT","ack_suppressed_after_write",0,1,0,\n       !fi_rx_valid && fi_rx_error && (fi_alarm_ns>=0),0,int\'($time-fi_t0));\n    release u_dut.w_saf_apb_ack;\n    fi_observe_access = 0;\n  endtask\n'
    apb_loss = case.protocol == "APB4" and case.asynchronous
    body = body.replace("@APB_LOSS_TASK@",apb_loss_task if apb_loss else "")
    body = body.replace("@APB_LOSS_RUN@","    inject_apb_receipt_loss();" if apb_loss else "")
    options = dict(WIDTH=case.width, ASYNC=case.asynchronous, IS_D=int(case.is_d),
                   PROTOCOL={"APB4":0,"AXI4-Lite":1,"AHB-Lite":2}[case.protocol],
                   ENDIAN={"LITTLE":0,"BE8":1,"BE32":2}[case.endian], GUARDED=1)
    return re.sub(r"@(\w+)@",lambda m:str(options[m[1]]),text+body)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def populate(case, work):
    target = work / case.label
    target.mkdir(parents=True,exist_ok=True)
    generate(target, workbook_rows(case.protocol, case.width, case.asynchronous,
                                   case.profile, case.mode, case.endian))
    workbook = target / "map.xlsx"
    bench = target / "tb_fi.sv"
    bench.write_text(bench_text(ROOT, case), encoding="utf-8")
    sources=[x for x in (target/"RTL/filelist.f").read_text().splitlines()
             if x and not x.startswith("//")]
    return target, sources, workbook, bench


def run_case(entry, compiler, simulator):
    case,(target,sources,workbook,bench)=entry
    exe=target/"fi.vvp"
    exe.unlink(missing_ok=True)
    result=subprocess.run([compiler,"-g2012","-s","tb_safety_profile","-o",str(exe),str(bench),*sources],
                           cwd=target/"RTL",capture_output=True,text=True,errors="replace",timeout=260)
    compile_log=result.stdout+result.stderr
    (target/"compile.log").write_text(compile_log,encoding="utf-8")
    host_exception = os.name == "nt" and result.returncode in {1, 3221225477, -1073741819}
    if (result.returncode and not host_exception) or not exe.is_file() or re.search(r"\berror\b|\bfatal\b|assert.*failed",compile_log,re.I):
        raise RuntimeError(f"{case.label} compile errors: {compile_log[-2500:]}")
    result=subprocess.run([simulator,str(exe)],cwd=target,text=True,encoding="utf-8",
                          errors="replace",capture_output=True,timeout=240)
    log=result.stdout+result.stderr
    (target/"run.log").write_text(log,encoding="utf-8")
    rows=[line.split("|")[1:] for line in log.splitlines() if line.startswith("FI|")]
    manifest={"label":case.label,"protocol":case.protocol,"width":case.width,"mode":case.mode,
              "endian":case.endian,"async":case.asynchronous,"profile":case.profile,
              "workbook":str(workbook),"workbook_sha256":digest(workbook),"testbench_sha256":digest(bench),
              "sources":{name:digest(target/"RTL"/name) for name in sources},
              "controls_passed": "CONTROL|healthy_program_and_armed_readback" in log,
              "complete":result.returncode==0 and "PASS FI campaign complete" in log,
              "rows":len(rows)}
    (target/"campaign_manifest.json").write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    if rows:
        with (target/"trials.csv").open("w",encoding="utf-8",newline="") as out:
            writer=csv.writer(out)
            writer.writerow(HEADER)
            writer.writerows(rows)
    if not manifest["complete"] or not manifest["controls_passed"]:
        raise RuntimeError(f"{case.label} sim incomplete ({len(rows)} trials): {log[-2300:]}")
    if any(len(row)!=len(HEADER) for row in rows):
        raise RuntimeError(f"{case.label}: invalid trial log schema")
    trials = [dict(zip(HEADER, row)) for row in rows]
    if Counter(row["group"] for row in trials) != expected(manifest):
        raise RuntimeError(f"{case.label}: unexpected trial counts; see {target / 'trials.csv'}")
    if len({(r["group"], r["site"], r["bit"]) for r in trials}) != len(trials):
        raise RuntimeError(f"{case.label}: duplicate trials")
    single = [row for row in trials if row["group"] in SINGLE_BIT_GROUPS]
    passed = sum(all(row[key] == "1" for key in ("activated", "local_alarm", "controlled"))
                 and row["unsafe_window"] == "0" for row in single)
    print(f"{case.label}: {len(trials)} trials, {passed}/{len(single)} single-bit trials passed", flush=True)
    return len(trials), len(single), passed


SINGLE_BIT_GROUPS = {"ST_PRIMARY","ST_CHECK","STAGE_STATE","REQ_CRC","REQ_PAYLOAD","REQ_ADDRESS","REQ_SEQUENCE","REQ_STROBE","PAIR_IDENTITY","REQ_EPOCH","FIFO_STATE"}


def expected(m):
    w=m["width"]
    d=m["profile"]=="ASIL_D"
    async_sel=m["async"]
    protocol=m["protocol"]
    x={"ST_PRIMARY":w,"ST_CHECK":w if d else 1,"REQ_CRC":16,"REQ_PAYLOAD":w,
       "REQ_ADDRESS":16,"REQ_SEQUENCE":4,"RSP_CRC_EP":16,"RSP_DATA_EP":(w+2)//3,
       "DEPENDENT_STATE":4,"LATENT_DORMANT":1,"LATENT_PLUS_STATE":1,"WATCHDOG":1,
       "RESET_FENCE":1+async_sel}
    if d:
        x["STAGE_STATE"]=2*w+18
    if protocol in ("APB4","AXI4-Lite"):
        x["REQ_STROBE"]=w//8
    if protocol!="APB4":
        x["PAIR_IDENTITY"]=4
        x["FIFO_STATE"]=(28 if async_sel else 34) if protocol=="AXI4-Lite" else 8
    if not (protocol=="APB4" and w==32 and not async_sel):
        x["REQ_EPOCH"]=4
    if async_sel:
        x.update(CLOCK_LOSS_IDLE=1,CLOCK_LOSS_BUSY=1)
        if protocol=="APB4":
            x["APB_LOST_RECEIPT"]=1
    return x


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--work",type=Path,required=True)
    parser.add_argument("--case",default=".*")
    parser.add_argument("--jobs",type=int,default=6)
    args=parser.parse_args()
    args.work = args.work.resolve()
    args.work.mkdir(parents=True,exist_ok=True)
    compiler,simulator=shutil.which("iverilog"),shutil.which("vvp")
    if not compiler or not simulator:
        parser.error("put Icarus Verilog and vvp on PATH")
    legal=[]
    for protocol,widths,modes,endians in (
            ("APB4",(8,16,32),("SINGLE",),("LITTLE",)),
            ("AXI4-Lite",(32,),("SINGLE","READ_WRITE","QUEUED"),("LITTLE",)),
            ("AHB-Lite",(32,),("SINGLE",),("LITTLE","BE8","BE32"))):
        for width in widths:
            for mode in modes:
                for endian in endians:
                    for clock in (0,1):
                        for profile in ("ASIL_B","ASIL_D"):
                            c=Case(protocol,width,mode,endian,clock,profile)
                            if re.search(args.case,c.label,re.I):
                                legal.append(c)
    versions={}
    for exe,version_args in ((compiler,["-V"]),(simulator,["-V"])):
        v=subprocess.run([exe,*version_args],capture_output=True,text=True,errors="replace",timeout=180)
        versions[Path(exe).name] = next(iter((v.stdout + v.stderr).splitlines()), "unknown")
    source_list=("CSR_Generation.py","CSR_Protocol_Generation.py","CSR_Safety_Generation.py",
                 "models/m_csr_safety_guard.sv","sim/tests/safety_test/tb_safety_profile.sv.in")
    if not legal:
        parser.error("no case matched --case")
    struct={"source_sha256":{name:digest(ROOT/name) for name in source_list},
            "simulators":versions,"expected_cases":[c.label for c in legal]}
    (args.work/"run_source.json").write_text(json.dumps(struct,indent=2)+"\n",encoding="utf-8")
    errors=[]
    totals = Counter()
    with ThreadPoolExecutor(max_workers=args.jobs) as workers:
        futures={}
        for case in legal:
            prepared = populate(case, args.work)
            futures[workers.submit(run_case, (case, prepared), compiler, simulator)] = case
        for job in as_completed(futures):
            try:
                trials, single, passed = job.result()
                totals.update(trials=trials, single_bit=single, single_bit_passed=passed)
            except Exception as exc:
                errors.append(str(exc))
                print(exc,flush=True)
    print(f"{len(legal)-len(errors)}/{len(legal)} compiled fault campaigns completed",flush=True)
    summary = dict(totals, completed_cases=len(legal) - len(errors), expected_cases=len(legal))
    (args.work / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(f"{totals['trials']} trials. {totals['single_bit_passed']}/{totals['single_bit']} single-bit trials passed.",
          flush=True)
    return bool(errors) or totals["single_bit_passed"] != totals["single_bit"]


if __name__=="__main__":
    sys.exit(main())

