#--------------------------------------------------------------------
# Project: APB-CSR-Generator
# Author: Trthinh (Ethan)
# Function: CSR Generation Tool
# Page: VLSI Technology
#
# Version 3.6 (2026-11-21): validate field ranges and parameterized counts, support APB 8/16/32-bit
#   alignment, clarify byte-strobe handling, fix the debug JSON key, and serialize JSON safely.
# Version 3.5 (2026-11-08): add opt-in VLSIT RTL rule formatting for generated AXI4-Lite CSR.
# Version 3.4 (2026-11-07): fix of the read-data decode of repeated (PARAMETERIZED) registers.
#   Symptom: a readable (ro) repeated register read back 0 when another repeated group came after it
#   (example: mkv_e_chn of the MKV IP, while mkv_d_chn, the last group, was correct).
#   Cause: each group had its own 'case' with 'default: w_rdata_nxt = 0', run one after another, so the default
#   of a later group cleared the read data of an earlier group.
#   Fix: every element of every repeated group is an item of the one read case, with one default; the read value of a
#   register no longer depends on any other register. Ports, parameters and the write path are unchanged.
#   Test: sim/tests/generator_test (read decode structure), sim/tests/golden_test, examples regenerated.
# Version 3.3: use w_ for the combinational mask and i_hw_clr_ for shorter wo-clear ports; behavior is unchanged.
# Version 3.2: add a hardware-clear input for write-only (wo) fields; clear overrides a write.
# Version 3.7: every field has its own software event (a write whose strobes cover the field's byte lanes)
#   and its own hardware event (i_hw_we_*, i_hw_clr_*); a hardware event has priority over a software event
#   in the same cycle for every type that has a hardware event: rwi now follows the hardware load (version 3.6:
#   software first), and a w2c field is cleared only by a write that covers its own byte lanes (version 3.6: any
#   strobed write to the register cleared it), so a field is never changed by an event of another field.
# Version 3.1: add the write-only (wo) field type: software writes are stored and exposed
#   to hardware, while software reads return zero.
# Version 3.0: add AXI4-Lite/AHB-Lite register interfaces, programmable outstanding policy,
#   byte-lane writes, AHB endian modes, and parameter-selected sync/async queues.
# Version 2.4: lint clean-up of the generated RTL (generate-loop names per rule HIE-05, 32-bit address
#   compares, one branch statement per line in the read decode); behavior unchanged from version 2.3.
#   A workbook with fewer than 11 columns (the older 7-column layout) is read without the repeat columns,
#   and a register may have several 'reserved' fields.
# Version 2.3: add fixed and parameterized register replication
# Version 2.2: add w0c, w2c, and r2c field types and a parameter-selected clock architecture
# Version 2.1: a hardware write to a w1c field has priority over a software clear in the same cycle
#   (version 2.0: software first); rwi kept software first until version 3.7.
# Version 2.0: the generated RTL follows the VLSIT RTL Design Rule v2
#   (spec_template/VLSIT_RTL_Design_Rule.md of VLSIT_RTL_Generator_AI_Model):
#   names (i_clk_apb, i_apb_*, LPARA_*, reg_*, w_*), port layout, header,
#   process labels, case defaults, no latch, no unused declaration.
#   The behavior and the timing of version 1.2 are unchanged.
#--------------------------------------------------------------------

import argparse
from pathlib import Path
from CSR_Safety_Generation import (SAFETY_KEYS, SafetyProfile, add_fifo_checks,
                                   checked_profile, declare_module_signals)
import getpass
import json
import os
import re
import shutil
import sys
from zipfile import BadZipFile
from datetime import date, datetime
from CSR_Protocol_Generation import (ASYNC_FIFO_MODEL, ASYNC_FIFO_MODULE, SYNC_FIFO_MODEL,
                                    SYNC_FIFO_MODULE, ahblite_protocol, axil_protocol)

VERSION = "3.7"
RSVD_KEY = 'reserved'
VALID_BIT_TYPES = {'rw', 'ro', 'rwi', 'w1c', 'w0c', 'w2c', 'r2c', 'wo'}
FLOW_NAME = "VLSIT RTL Generator AI Automation Flow"
FLOW_PAGE = "https://github.com/nguyenquanicd/APB-CSR-Generator"
SYNC_MODULE = "m_csr_sync"
SV_KEYWORDS = frozenset("""
accept_on alias always always_comb always_ff always_latch and assert assign assume automatic before
begin bind bins binsof bit break buf bufif0 bufif1 byte case casex casez cell chandle checker
class clocking cmos config const constraint context continue cover covergroup coverpoint cross
deassign default defparam design disable dist do edge else end endcase endchecker endclass endclocking
endconfig endfunction endgenerate endgroup endinterface endmodule endpackage endprimitive endprogram
endproperty endsequence endspecify endtable endtask enum event eventually expect export extends extern
final first_match for force foreach forever fork forkjoin function generate genvar global highz0 highz1
if iff ifnone ignore_bins illegal_bins implements implies import incdir include initial inout input
inside instance int integer interconnect interface intersect join join_any join_none large let liblist
library local localparam logic longint macromodule matches medium modport module nand negedge nettype
new nexttime nmos nor noshowcancelled not notif0 notif1 null or output package packed parameter pmos
posedge primitive priority program property protected pull0 pull1 pulldown pullup pulsestyle_ondetect
pulsestyle_onevent pure rand randc randcase randsequence rcmos real realtime ref reg reject_on release
repeat restrict return rnmos rpmos rtran rtranif0 rtranif1 s_always s_eventually s_nexttime s_until
s_until_with scalared sequence shortint shortreal showcancelled signed small soft solve specify specparam
static string strong strong0 strong1 struct super supply0 supply1 sync_accept_on sync_reject_on table
tagged task this throughout time timeprecision timeunit tran tranif0 tranif1 tri tri0 tri1 triand trior
trireg type typedef union unique unique0 unsigned until until_with untyped use uwire var vectored virtual
void wait wait_order wand weak weak0 weak1 while wildcard wire with within wone wor xnor xor
""".split())


def parse_bit_range(field):
    """Parse a packed SystemVerilog bit or descending range such as [7] or [31:16]."""
    text = str(field).strip()
    match = re.fullmatch(r"\[\s*(\d+)\s*(?::\s*(\d+)\s*)?\]", text)
    if not match:
        raise ValueError(f"bit range must use [bit] or [msb:lsb] syntax; got {field!r}")
    msb = int(match.group(1))
    lsb = int(match.group(2)) if match.group(2) is not None else msb
    if msb < lsb:
        raise ValueError(f"bit range must descend from msb to lsb; got {field!r}")
    return msb, lsb


def bit_width(field):
    msb, lsb = parse_bit_range(field)
    return msb - lsb + 1


def parse_number(value, label):
    """Parse a non-negative decimal or hexadecimal workbook value."""
    try:
        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
            raise ValueError
        if isinstance(value, (int, float)):
            parsed = int(value)
        else:
            text = str(value).strip().replace("_", "")
            parsed = int(text, 16) if text.lower().startswith("0x") else int(text, 10)
        if parsed < 0:
            raise ValueError
        return parsed
    except (TypeError, ValueError):
        print(f"ERROR: {label} must be a non-negative decimal or hexadecimal integer; got {value!r}")
        sys.exit(1)


def offset_text(value):
    """Format an address as a fixed-width hexadecimal workbook value."""
    return f"0x{value:04x}"


def reset_literal(value, width, label):
    """Convert a workbook reset value into a sized hexadecimal RTL literal."""
    parsed = parse_number(value, label)
    if parsed >= (1 << width):
        print(f"ERROR: {label} value {value!r} does not fit in {width} bits")
        sys.exit(1)
    return f"{width}'h{parsed:x}"


def range_text(width):
    """Packed range of a field port: empty for one bit (rule TYP-06)."""
    return f"[{width - 1}:0]" if width > 1 else ""


def apply_vlsit_rtl_style(rtl, project, author, safety=False):
    """Apply rule-compliant naming and parameter documentation to generated RTL."""
    names = {
        "LPARA_PMU_COUNT_LO_OFFSET_STRIDE": "LPARA_PMU_CNT_LO_STRIDE",
        "LPARA_PMU_COUNT_HI_OFFSET_STRIDE": "LPARA_PMU_CNT_HI_STRIDE",
        "i_hw_wdata_pmu_ctrl_snapshot_done": "i_hw_wdata_pmu_snap_done",
        "PARA_WRITE_STROBE_MODE": "PARA_WSTRB_MODE",
        "o_irq_en_overflow_enable": "o_irq_en_overflow_en",
        "reg_irq_en_overflow_enable": "reg_irq_en_overflow_en",
        "w_irq_en_overflow_enable_nxt": "w_irq_en_overflow_en_nxt",
        "o_pmu_evt_enable": "o_pmu_evt_en",
        "reg_pmu_evt_enable": "reg_pmu_evt_en",
        "w_pmu_evt_enable_nxt": "w_pmu_evt_en_nxt",
        "reg_axi_rr_read_nxt": "w_axi_rr_rd_nxt",
        "reg_axi_rr_read": "reg_axi_rr_rd",
        "reg_axi_accept_read": "reg_axi_accept_rd",
        "w_write_candidate": "w_wr_candidate",
        "w_issue_read": "w_issue_rd",
        "w_issue_write": "w_issue_wr",
        "p_com_reg_read_decode": "p_com_reg_rd_decode",
        "reg_addr": "w_addr",
        "reg_wdata": "w_wdata",
        "reg_wstrb": "w_wstrb",
    }
    for old, new in names.items():
        rtl = re.sub(rf"\b{re.escape(old)}\b", new, rtl)
    rtl = rtl.replace("AI Flow Page : https://github.com/nguyenquanicd/APB-CSR-Generator",
                      "AI Flow Page : https://github.com/nguyenquanicd/VLSIT_RTL_Generator_AI_Model")
    issue_response = (
        "  assign w_issue_resp = (w_issue_addr[1:0] != 2'b00) ? 2'(LPARA_AXI_RESP_SLVERR)\n"
        "                      : (~w_addr_mapped ? 2'(LPARA_AXI_RESP_DECERR)\n"
        "                      : ((w_issue_wr & (PARA_WSTRB_MODE == 32'd1) & ~(&w_issue_wstrb))\n"
        "                         ? 2'(LPARA_AXI_RESP_SLVERR) : 2'(LPARA_AXI_RESP_OKAY)));\n"
    )
    if not safety:
        rtl = re.sub(r"  assign w_issue_resp = .*?;\n", issue_response, rtl, count=1, flags=re.S)
    rtl = rtl.replace("w_issue_resp == LPARA_AXI_RESP_OKAY",
                      "w_issue_resp == 2'(LPARA_AXI_RESP_OKAY)")
    comment_points = (
        ("  assign o_axi_arready =", "  // Gate AXI4-Lite address acceptance by queue capacity and ordering.\n"),
        ("  assign o_axi_awready =", "  // Accept the write address only when its data and response capacity can be preserved.\n"),
        ("  assign o_axi_wready =", "  // Accept write data independently while preserving the AW/W pairing.\n"),
        ("  assign w_ar_hs =", "  // Derive AXI4-Lite handshakes used by queue and outstanding accounting.\n"),
        ("  assign o_axi_rvalid =", "  // Route queued read and write responses to the AXI4-Lite master.\n"),
        ("  assign w_rd_cmd_r_ready =", "  // Consume the selected command and recover its address and write payload.\n"),
        ("  assign w_rd_en =", "  // Generate CSR side effects only for successful decoded accesses.\n"),
        ("  always_ff @(posedge w_clk_reg, negedge w_rst_n_reg) begin : p_ff_axi_rr",
         "  // Advance the read/write priority after each accepted CSR operation.\n"),
        ("  generate\n    for (genvar gen_lane = 0; gen_lane < LPARA_STRB_W; gen_lane++) begin : gen_axi_wmask",
         "  // Expand each byte strobe into the corresponding data mask.\n"
         "  generate\n    for (genvar gen_lane = 0; gen_lane < LPARA_STRB_W; gen_lane++) begin : gen_axi_wmask"),
        ("  always_comb begin : p_com_reg_rd_decode",
         "  // Select the CSR read value and mapped-address status.\n"
         "  always_comb begin : p_com_reg_rd_decode"),
        ("  assign o_pmu_evt_event_id = reg_pmu_evt_event_id;",
         "  // Expose the configured PMU event selector fields to the cluster.\n"
         "  assign o_pmu_evt_event_id = reg_pmu_evt_event_id;"),
    )
    for marker, replacement in comment_points:
        # Keep the original RTL statement after inserting its explanatory comment.
        # Some replacements already include the marker (for multi-line constructs).
        if replacement.endswith(marker):
            rtl = rtl.replace(marker, replacement, 1)
        else:
            rtl = rtl.replace(marker, replacement + marker, 1)
    rtl = re.sub(
        r"(?m)^(\s*)assign (w_we_[A-Za-z0-9_]+\[gen_idx\]) =",
        r"\1// Decode the software write for this parameterized register index.\n\1assign \2 =",
        rtl, count=1)
    rtl = re.sub(
        r"(?m)^(\s*)assign (w_[A-Za-z0-9_]+_nxt\[gen_idx\]) =",
        r"\1// Merge byte-strobed software data with the current PMU field state.\n\1assign \2 =",
        rtl, count=1)
    rtl = re.sub(
        r"(?m)^(\s*)always_comb begin : (p_com_(?:pmu_evt|pmu_count_lo|pmu_count_hi)_value)",
        r"\1// Pack this PMU register group's fields into the read-data vector.\n\1always_comb begin : \2",
        rtl)
    rtl = re.sub(
        r"(?m)^(\s*)assign (w_[A-Za-z0-9_]+_decode) = (w_decode_[A-Za-z0-9_]+\()",
        r"\1// Decode the parameterized address range and retain valid/data fields.\n\1assign \2 = \3",
        rtl)
    issue_block = ("  // Round-robin service resets to read and does not block a direction whose response FIFO is full.\n"
                   "  always_comb begin : p_com_axi_issue\n"
                   "    w_issue_rd = 1'b0;\n"
                   "    w_issue_wr = 1'b0;\n"
                   "    if (w_rd_cmd_r_valid & w_rd_rsp_w_ready & w_wr_cmd_r_valid & w_wr_rsp_w_ready) begin\n"
                   "      if (reg_axi_rr_rd)\n"
                   "        w_issue_rd = 1'b1;\n"
                   "      else\n"
                   "        w_issue_wr = 1'b1;\n"
                   "    end else if (w_rd_cmd_r_valid & w_rd_rsp_w_ready) begin\n"
                   "      w_issue_rd = 1'b1;\n"
                   "    end else if (w_wr_cmd_r_valid & w_wr_rsp_w_ready) begin\n"
                   "      w_issue_wr = 1'b1;\n"
                   "    end\n"
                   "  end\n")
    issue_block_vlsit = ("  // Round-robin service chooses one eligible read or write request.\n"
                         "  always_comb begin : p_com_axi_issue\n"
                         "    w_issue_rd = 1'b0;\n"
                         "    w_issue_wr = 1'b0;\n"
                         "    casez ({(w_rd_cmd_r_valid & w_rd_rsp_w_ready),\n"
                         "             (w_wr_cmd_r_valid & w_wr_rsp_w_ready), reg_axi_rr_rd})\n"
                         "      3'b111: w_issue_rd = 1'b1;\n"
                         "      3'b110: w_issue_wr = 1'b1;\n"
                         "      3'b10?: w_issue_rd = 1'b1;\n"
                         "      3'b01?: w_issue_wr = 1'b1;\n"
                         "      default: begin\n"
                         "        w_issue_rd = 1'b0;\n"
                         "        w_issue_wr = 1'b0;\n"
                         "      end\n"
                         "    endcase\n"
                         "  end\n")
    rtl = rtl.replace(issue_block, issue_block_vlsit)
    rtl = re.sub(r"\.i_clk\(", ".i_clk_bus(", rtl)
    rtl = re.sub(r"\.i_rst_n\(", ".i_rst_n_bus(", rtl)
    rtl = rtl.replace("      assign w_wmask[",
                      "      // Expand this byte lane's write strobe into its data-bit mask.\n"
                      "      assign w_wmask[", 1)

    # The first description line must be explicitly identified for every generated parameter.
    rtl = re.sub(
        r"  // (?!Parameter Description:)([^\n]+)\n(  // Parameter values:[^\n]+\n  // Parameter unit:[^\n]+\n  parameter logic \[31:0\] PARA_(?:AXI_OUTSTANDING_MODE|AXI_RD_DEPTH|AXI_WR_DEPTH|WSTRB_MODE) =)",
        r"  // Parameter Description: \1\n\2",
        rtl)
    # VLSIT requires 32-bit localparams, including values used as AXI response codes.
    rtl = re.sub(r"localparam logic \[1:0\] (LPARA_[A-Z0-9_]+) = 2'd([0-9]+)",
                 r"localparam logic [31:0] \1 = 32'd\2", rtl)

    header = ("/*\n"
              f" * Project      : {project}\n"
              f" * Author       : {author}\n"
              f" * AI Flow      : {FLOW_NAME}\n"
              " * AI Flow Page : https://github.com/nguyenquanicd/VLSIT_RTL_Generator_AI_Model\n"
              f" * Date         : {date.today().isoformat()}\n"
              " * Description  : Generated synthesizable CSR RTL; see the workbook for the register map.\n"
              f" *                Generated by APB-CSR-Generator v{VERSION} with --vlsit-style.\n"
              " *                The RTL follows the VLSIT RTL Design Rule v2.\n"
              " */\n")
    return re.sub(r"\A/\*.*?\*/\s*", header, rtl, count=1, flags=re.S)


def apply_vlsit_fifo_model_style(rtl, project, author, description, async_model):
    """Format the built-in FIFO model as standalone VLSIT RTL without changing behavior."""
    header = ("/*\n"
              f" * Project      : {project}\n"
              f" * Author       : {author}\n"
              f" * AI Flow      : {FLOW_NAME}\n"
              " * AI Flow Page : https://github.com/nguyenquanicd/VLSIT_RTL_Generator_AI_Model\n"
              f" * Date         : {date.today().isoformat()}\n"
              f" * Description  : {description}\n"
              " *                Behavioral model only; replace with a technology-qualified FIFO when required.\n"
              " *                The RTL follows the VLSIT RTL Design Rule v2.\n"
              " */\n")
    rtl = re.sub(r"\A/\*.*?\*/\s*", header, rtl, count=1, flags=re.S)
    rtl = rtl.replace("parameter logic [31:0] PARA_DATA_W = 32'd32,",
                      "// Parameter Description: width of each FIFO entry.\n"
                      "  // Parameter values: 1 or greater; default is 32.\n"
                      "  // Parameter unit: bits\n"
                      "  parameter logic [31:0] PARA_DATA_W = 32'd32,")
    rtl = rtl.replace("parameter logic [31:0] PARA_DEPTH = 32'd2,",
                      "// Parameter Description: number of FIFO entries; must be a power of two.\n"
                      "  // Parameter values: 2 or greater; default is 2.\n"
                      "  // Parameter unit: entries\n"
                      "  parameter logic [31:0] PARA_DEPTH = 32'd2,")
    rtl = rtl.replace("reg_rd_bin_wr_sync", "w_rd_bin_wr_sync")
    rtl = rtl.replace("reg_wr_bin_rd_sync", "w_wr_bin_rd_sync")
    if async_model:
        rtl = rtl.replace("  // Standard reflected-Gray pointer comparisons detect full and empty.\n",
                          "  // Convert synchronized Gray pointers to binary for local-domain occupancy checks.\n"
                          "  // Standard reflected-Gray pointer comparisons detect full and empty.\n")
        rtl = rtl.replace("  always_ff @(posedge i_clk_rd, negedge i_rst_n_rd) begin : p_ff_wr_gray_sync",
                          "  // Synchronize the write pointer into the read clock domain.\n"
                          "  always_ff @(posedge i_clk_rd, negedge i_rst_n_rd) begin : p_ff_wr_gray_sync", 1)
        rtl = rtl.replace("  assign w_wr_bin_nxt =", "  // Compute next binary and Gray pointer values from accepted FIFO transfers.\n"
                          "  assign w_wr_bin_nxt =", 1)
        rtl = rtl.replace("  assign w_rd_bin_wr_sync[LPARA_PTR_W-1] =", "  // Convert synchronized Gray pointers to binary values for full/empty comparisons.\n"
                          "  assign w_rd_bin_wr_sync[LPARA_PTR_W-1] =", 1)
        rtl = rtl.replace("      assign w_rd_bin_wr_sync[gen_ptr] =",
                          "      // Convert each lower pointer bit from the synchronized Gray value.\n"
                          "      assign w_rd_bin_wr_sync[gen_ptr] =", 1)
        rtl = rtl.replace("  assign w_full =",
                          "  // Detect FIFO full/empty and derive the two ready/valid outputs.\n"
                          "  assign w_full =", 1)
    else:
        rtl = rtl.replace("  assign o_r_valid =", "  // Derive FIFO handshake state and expose the current first-word-fall-through entry.\n"
                          "  assign o_r_valid =", 1)
        rtl = rtl.replace("  input  wire                    i_clk,", "  input  wire                    i_clk_bus,")
        rtl = rtl.replace("  input  wire                    i_rst_n,", "  input  wire                    i_rst_n_bus,")
        rtl = re.sub(r"\bi_clk\b", "i_clk_bus", rtl)
        rtl = re.sub(r"\bi_rst_n\b", "i_rst_n_bus", rtl)

    # Rewrite only the ANSI port list so columns and functional groups are deterministic.
    if async_model:
        groups = [
            port_group("Write-side clock, reset, and data input", [
                port("i_clk_wr", "input", 1), port("i_rst_n_wr", "input", 1),
                port("i_w_valid", "input", 1), port("o_w_ready", "output", 1),
                port("i_w_data", "input", 32, "[PARA_DATA_W-1:0]")]),
            port_group("Read-side clock, reset, and data output", [
                port("i_clk_rd", "input", 1), port("i_rst_n_rd", "input", 1),
                port("o_r_valid", "output", 1), port("i_r_ready", "input", 1),
                port("o_r_data", "output", 32, "[PARA_DATA_W-1:0]")])]
    else:
        groups = [
            port_group("FIFO clock and reset", [
                port("i_clk_bus", "input", 1), port("i_rst_n_bus", "input", 1)]),
            port_group("FIFO write interface", [
                port("i_w_valid", "input", 1), port("o_w_ready", "output", 1),
                port("i_w_data", "input", 32, "[PARA_DATA_W-1:0]")]),
            port_group("FIFO read interface", [
                port("o_r_valid", "output", 1), port("i_r_ready", "input", 1),
                port("o_r_data", "output", 32, "[PARA_DATA_W-1:0]")])]
    ports = ports_rtl(groups).rstrip()
    rtl, replacements = re.subn(r"\) \(\n.*?\n\);", ") (\n" + ports + "\n);", rtl, count=1, flags=re.S)
    if replacements != 1:
        raise ValueError("Could not find FIFO model ANSI port list for VLSIT formatting")
    return rtl


def apply_vlsit_sync_model_style(rtl, project, author):
    """Give the generated synchronizer model the requested project header."""
    header = ("/*\n"
              f" * Project      : {project}\n"
              f" * Author       : {author}\n"
              f" * AI Flow      : {FLOW_NAME}\n"
              " * AI Flow Page : https://github.com/nguyenquanicd/VLSIT_RTL_Generator_AI_Model\n"
              f" * Date         : {date.today().isoformat()}\n"
              " * Description  : Behavioral synchronizer model for the generated CSR.\n"
              " *                Replace with a technology-qualified synchronizer before tape-out.\n"
              " *                The RTL follows the VLSIT RTL Design Rule v2.\n"
              " */\n")
    return re.sub(r"\A/\*.*?\*/\s*", header, rtl, count=1, flags=re.S)


class port:
    """One port or internal signal: direction input / output / logic, width in bits, optional width text."""
    def __init__(self, name, direction, width, width_text=None):
        if width < 1:
            print(f"ERROR: The width of port {name} is incorrect")
            sys.exit(1)
        self.name = name
        self.direction = direction
        self.width = width
        self.width_text = width_text if width_text is not None else range_text(width)

    def logic_rtl(self):
        space = f" {self.width_text}" if self.width_text else ""
        return f"  logic{space} {self.name};\n"


class port_group:
    """Ports of one function (rule FIL-06): a title comment and the ports."""
    def __init__(self, title, ports):
        self.title = title
        self.ports = ports


def ports_rtl(groups):
    """Port list in four aligned columns: direction, type, width, name (rules FIL-05, FIL-06, TYP-02)."""
    rows = []
    for g in groups:
        for p in g.ports:
            typ = "wire" if p.direction == "input" else "logic"
            rows.append((p.direction, typ, p.width_text, p.name))
    dir_col = max(len(r[0]) for r in rows) + 1
    typ_col = max(len(r[1]) for r in rows) + 1
    wid_col = max(len(r[2]) for r in rows)
    wid_col = wid_col + 1 if wid_col else 0
    total = len(rows)
    out = ""
    count = 0
    for gi, g in enumerate(groups):
        if gi:
            out += "\n"
        out += f"  // {g.title}\n"
        for p in g.ports:
            typ = "wire" if p.direction == "input" else "logic"
            count += 1
            comma = "," if count < total else ""
            out += "  " + p.direction.ljust(dir_col) + typ.ljust(typ_col) + p.width_text.ljust(wid_col) + p.name + comma + "\n"
    return out


class register:
    def __init__(self, name, offset, reset, description, bit_list, clock, reset_n):
        self.name = name
        self.offset = offset
        self.reset = reset
        self.description = description
        self.bit = bit_list
        self.clock = clock
        self.reset_n = reset_n
        self.port_list = []
        self.logic_list = []
        self.has_we = any(b.type in {'rw', 'wo', 'rwi', 'w1c', 'w0c', 'w2c'} for b in self.bit)
        self.has_rd = any(b.type == 'r2c' for b in self.bit)
        self.lcparam = f"  localparam logic [31:0] LPARA_{self.name.upper()}_OFFSET = 32'h{self.offset[2:]},\n"
        self.we_rtl = ''
        self.rd_rtl = ''
        self.rtl = ''
        self.gen_port_logic()
        self.gen_rtl()

    def gen_port_logic(self):
        n = self.name
        if self.has_we:
            self.we_rtl = (f"  assign w_we_{n} = w_wr_en & (reg_addr == LPARA_{n.upper()}_OFFSET[LPARA_ADDR_W-1:0]);\n")
            self.logic_list.append(port(f"w_we_{n}", "logic", 1))
        if self.has_rd:
            self.rd_rtl = (f"  assign w_rd_{n} = w_rd_en & (reg_addr == LPARA_{n.upper()}_OFFSET[LPARA_ADDR_W-1:0]);\n")
            self.logic_list.append(port(f"w_rd_{n}", "logic", 1))
        for b in self.bit:
            if b.type == 'ro' and b.name != RSVD_KEY:
                self.port_list.append(port(f"i_{n}_{b.name}", "input", b.width))
            elif b.type in {'rw', 'wo'}:
                self.port_list.append(port(f"o_{n}_{b.name}", "output", b.width))
                if b.type == 'wo':
                    self.port_list.append(port(f"i_hw_clr_{n}_{b.name}", "input", 1))
                self.logic_list.append(port(f"reg_{n}_{b.name}", "logic", b.width))
                self.logic_list.append(port(f"w_{n}_{b.name}_nxt", "logic", b.width))
            elif b.type in {'rwi', 'w1c', 'w0c', 'w2c', 'r2c'}:
                self.port_list.append(port(f"o_{n}_{b.name}", "output", b.width))
                self.port_list.append(port(f"i_hw_wdata_{n}_{b.name}", "input", b.width))
                self.port_list.append(port(f"i_hw_we_{n}_{b.name}", "input", 1))
                self.logic_list.append(port(f"reg_{n}_{b.name}", "logic", b.width))
                self.logic_list.append(port(f"w_{n}_{b.name}_nxt", "logic", b.width))
        self.logic_list.append(port(f"w_{n}_value", "logic", 32, "[LPARA_DATA_W-1:0]"))

    def gen_rtl(self):
        n = self.name
        flops = [b for b in self.bit if b.type != 'ro']
        temp = ""
        for b in self.bit:
            b.next_value_cal()
            self.rtl += b.rtl
            if b.type == 'ro':
                if b.name != RSVD_KEY:
                    temp += f"    w_{n}_value{b.field} = i_{n}_{b.name};\n"
            elif b.type == 'wo':
                # Write-only software fields are intentionally absent from the read mux.
                continue
            else:
                temp += f"    w_{n}_value{b.field} = reg_{n}_{b.name};\n"
        if flops:
            reset_part = ""
            update_part = ""
            for b in flops:
                reset_val = reset_literal(b.reset_val, b.width, f"reset of {n}.{b.name}")
                reset_part += f"      reg_{n}_{b.name} <= {reset_val};\n"
                update_part += f"      reg_{n}_{b.name} <= w_{n}_{b.name}_nxt;\n"
            self.rtl += f'''
  // Register {n}: flops of the writable fields, reset to the field reset values.
  always_ff @(posedge {self.clock}, negedge {self.reset_n}) begin : p_ff_{n}
    if (!{self.reset_n}) begin
{reset_part[:-1]}
    end else begin
{update_part[:-1]}
    end
  end

  // Register {n}: output ports follow the flops.
'''
            for b in flops:
                self.rtl += f"  assign o_{n}_{b.name} = reg_{n}_{b.name};\n"
        if not temp:
            self.rtl += f'''
  // No readable fields in {n}. Keep the mapped read response constant.
  assign w_{n}_value = '0;
'''
            return
        self.rtl += f'''
  // Register {n}: read value from the fields; reserved bits read as 0.
  always_comb begin : p_com_{n}_value
    w_{n}_value = '0;
{temp[:-1]}
  end
'''


class bit:
    def __init__(self, name, field, type, reset_val, description, reg_group, async_option):
        self.name = name
        self.field = field
        self.type = type
        self.reset_val = reset_val
        self.description = description
        self.port_list = []
        self.logic_list = []
        self.width = bit_width(self.field)
        self.reg_group = reg_group
        self.rtl = ''

    def next_value_cal(self):
        r = self.reg_group
        nxt = f"w_{r}_{self.name}_nxt"
        cur = f"reg_{r}_{self.name}"
        mask = f"w_wmask{self.field}"
        sw_we = f"(w_we_{r} & (|{mask}))"
        if self.type == 'wo':
            self.rtl += f'''
  // {r}_{self.name} next value (wo): hardware clear overrides software writes.
  assign {nxt} = i_hw_clr_{r}_{self.name} ? '0
               : {sw_we} ? ((reg_wdata{self.field} & {mask}) | ({cur} & ~{mask}))
               : {cur};
'''
        elif self.type == 'rw':
            self.rtl += f'''
  // {r}_{self.name} next value (rw): update only byte lanes selected by the bus strobe.
  assign {nxt} = {sw_we} ? ((reg_wdata{self.field} & {mask}) | ({cur} & ~{mask})) : {cur};
'''
        elif self.type == 'rwi':
            self.rtl += f'''
  // {r}_{self.name} next value (rwi): hardware load wins; otherwise selected written bits load.
  assign {nxt} = (i_hw_we_{r}_{self.name}) ? i_hw_wdata_{r}_{self.name}
                          : ({sw_we} ? ((reg_wdata{self.field} & {mask}) | ({cur} & ~{mask})) : {cur});
'''
        elif self.type == 'w1c':
            self.rtl += f'''
  // {r}_{self.name} next value (w1c): hardware update wins; selected written 1 bits clear.
  assign {nxt} = (i_hw_we_{r}_{self.name}) ? i_hw_wdata_{r}_{self.name}
                          : ({sw_we} ? ({cur} & ~(reg_wdata{self.field} & {mask})) : {cur});
'''
        elif self.type == 'w0c':
            self.rtl += f'''
  // {r}_{self.name} next value (w0c): hardware update wins; selected written zero bits clear.
  assign {nxt} = (i_hw_we_{r}_{self.name}) ? i_hw_wdata_{r}_{self.name}
                          : ({sw_we} ? ({cur} & (reg_wdata{self.field} | ~{mask})) : {cur});
'''
        elif self.type == 'w2c':
            self.rtl += f'''
  // {r}_{self.name} next value (w2c): hardware load wins; a write covering the field's byte lanes clears it.
  assign {nxt} = (i_hw_we_{r}_{self.name}) ? i_hw_wdata_{r}_{self.name}
                          : ({sw_we} ? '0 : {cur});
'''
        elif self.type == 'r2c':
            self.rtl += f'''
  // {r}_{self.name} next value (r2c): hardware load wins; a read clears the field.
  assign {nxt} = (i_hw_we_{r}_{self.name}) ? i_hw_wdata_{r}_{self.name}
                          : (w_rd_{r} ? '0 : {cur});
'''


class parameterized_register:
    """A register bank whose count is selected by an elaboration parameter."""
    def __init__(self, name, offset, reset, description, bit_list, clock, reset_n,
                 count_default, offset_stride, max_count, vlsit_style=False):
        self.name = name
        self.base_offset = int(offset)
        self.offset = offset_text(self.base_offset)
        self.reset = reset
        self.description = description
        self.bit = bit_list
        self.clock = clock
        self.reset_n = reset_n
        self.count_default = int(count_default)
        self.offset_stride = int(offset_stride)
        self.max_count = int(max_count)
        self.vlsit_style = bool(vlsit_style)
        self.count_parameter = f"PARA_{self.name.upper()}_COUNT"
        self.base_parameter = f"LPARA_{self.name.upper()}_BASE_OFFSET"
        self.stride_parameter = f"LPARA_{self.name.upper()}_OFFSET_STRIDE"
        self.max_parameter = f"LPARA_{self.name.upper()}_MAX_COUNT"
        self.has_we = any(b.type in {'rw', 'wo', 'rwi', 'w1c', 'w0c', 'w2c'} for b in self.bit)
        self.has_rd = any(b.type == 'r2c' for b in self.bit)
        self.port_list = []
        self.logic_list = []
        self.we_rtl = ''
        self.rd_rtl = ''
        self.rtl = ''
        self.lcparam = (
            f"  localparam logic [31:0] {self.base_parameter} = 32'h{self.base_offset:04x},\n"
            f"  localparam logic [31:0] {self.stride_parameter} = 32'd{self.offset_stride},\n"
            f"  localparam logic [31:0] {self.max_parameter} = 32'd{self.max_count},\n"
        )
        self.gen_port_logic_rtl()
        self.gen_rtl()

    def _packed_width(self, field_width):
        suffix = f"[{self.count_parameter}-1:0]"
        if field_width > 1:
            suffix += f"[{field_width - 1}:0]"
        return suffix

    def gen_port_logic_rtl(self):
        n = self.name
        for b in self.bit:
            width_text = self._packed_width(b.width)
            if b.type == 'ro' and b.name != RSVD_KEY:
                self.port_list.append(port(f"i_{n}_{b.name}", "input", b.width * self.count_default, width_text))
            elif b.type != 'ro':
                self.port_list.append(port(f"o_{n}_{b.name}", "output", b.width * self.count_default, width_text))
                if b.type == 'wo':
                    self.port_list.append(port(f"i_hw_clr_{n}_{b.name}", "input", self.count_default,
                                               f"[{self.count_parameter}-1:0]"))
                elif b.type in {'rwi', 'w1c', 'w0c', 'w2c', 'r2c'}:
                    self.port_list.append(port(f"i_hw_wdata_{n}_{b.name}", "input", b.width * self.count_default, width_text))
                    self.port_list.append(port(f"i_hw_we_{n}_{b.name}", "input", self.count_default, f"[{self.count_parameter}-1:0]"))
                self.logic_list.append(port(f"reg_{n}_{b.name}", "logic", b.width * self.count_default, width_text))
                self.logic_list.append(port(f"w_{n}_{b.name}_nxt", "logic", b.width * self.count_default, width_text))
        if self.has_we:
            self.logic_list.append(port(f"w_we_{n}", "logic", self.count_default, f"[{self.count_parameter}-1:0]"))
        if self.has_rd:
            self.logic_list.append(port(f"w_rd_{n}", "logic", self.count_default, f"[{self.count_parameter}-1:0]"))
        self.logic_list.append(port(f"w_{n}_value", "logic", self.count_default * 32,
                                    f"[{self.count_parameter}-1:0][LPARA_DATA_W-1:0]"))
        if self.vlsit_style:
            self.logic_list.append(port(f"w_{n}_decode", "logic", 33, "[32:0]"))
            self.logic_list.append(port(f"w_{n}_decode_valid", "logic", 1))
            self.logic_list.append(port(f"w_{n}_decode_data", "logic", 32, "[LPARA_DATA_W-1:0]"))
        self.we_rtl = f'''  // Decode a software write independently for every generated register index.
  generate
  for (genvar gen_idx = 0; (gen_idx < {self.count_parameter}) && (gen_idx < {self.max_parameter}); gen_idx++) begin : gen_{n}_we_decode
    assign w_we_{n}[gen_idx] = w_wr_en & (32'(reg_addr) == ({self.base_parameter} + (gen_idx * {self.stride_parameter})));
  end
  endgenerate
''' if self.has_we else ''
        self.rd_rtl = f'''  // Decode a software read independently for every generated register index.
  generate
  for (genvar gen_idx = 0; (gen_idx < {self.count_parameter}) && (gen_idx < {self.max_parameter}); gen_idx++) begin : gen_{n}_rd_decode
    assign w_rd_{n}[gen_idx] = w_rd_en & (32'(reg_addr) == ({self.base_parameter} + (gen_idx * {self.stride_parameter})));
  end
  endgenerate
''' if self.has_rd else ''

    def gen_rtl(self):
        n = self.name
        reset_part = ''
        update_part = ''
        next_part = ''
        value_part = ''
        stored_fields = [b for b in self.bit if b.type != 'ro']
        for b in stored_fields:
            reset_val = reset_literal(b.reset_val, b.width, f"reset of {n}.{b.name}")
            reset_part += f"        reg_{n}_{b.name}[gen_idx] <= {reset_val};\n"
            update_part += f"        reg_{n}_{b.name}[gen_idx] <= w_{n}_{b.name}_nxt[gen_idx];\n"
        for b in self.bit:
            cur = f"reg_{n}_{b.name}[gen_idx]"
            nxt = f"w_{n}_{b.name}_nxt[gen_idx]"
            if b.type == 'ro':
                if b.name != RSVD_KEY:
                    value_part += f"      w_{n}_value[gen_idx]{b.field} = i_{n}_{b.name}[gen_idx];\n"
            else:
                if b.type != 'wo':
                    value_part += f"      w_{n}_value[gen_idx]{b.field} = {cur};\n"
                sw_we = f"w_we_{n}[gen_idx]"
                mask = f"w_wmask{b.field}"
                sw_field_we = f"({sw_we} & (|{mask}))"
                if b.type == 'wo':
                    expr = (f"i_hw_clr_{n}_{b.name}[gen_idx] ? '0 : "
                            f"({sw_field_we} ? ((reg_wdata{b.field} & {mask}) | ({cur} & ~{mask})) : {cur})")
                elif b.type == 'rw':
                    expr = f"{sw_field_we} ? ((reg_wdata{b.field} & {mask}) | ({cur} & ~{mask})) : {cur}"
                elif b.type == 'rwi':
                    expr = (f"(i_hw_we_{n}_{b.name}[gen_idx]) ? i_hw_wdata_{n}_{b.name}[gen_idx] "
                            f": ({sw_field_we} ? ((reg_wdata{b.field} & {mask}) | ({cur} & ~{mask})) : {cur})")
                elif b.type == 'w1c':
                    expr = (f"(i_hw_we_{n}_{b.name}[gen_idx]) ? i_hw_wdata_{n}_{b.name}[gen_idx] "
                            f": ({sw_field_we} ? ({cur} & ~(reg_wdata{b.field} & {mask})) : {cur})")
                elif b.type == 'w0c':
                    expr = (f"(i_hw_we_{n}_{b.name}[gen_idx]) ? i_hw_wdata_{n}_{b.name}[gen_idx] "
                            f": ({sw_field_we} ? ({cur} & (reg_wdata{b.field} | ~{mask})) : {cur})")
                elif b.type == 'w2c':
                    expr = f"(i_hw_we_{n}_{b.name}[gen_idx]) ? i_hw_wdata_{n}_{b.name}[gen_idx] : ({sw_field_we} ? '0 : {cur})"
                elif b.type == 'r2c':
                    expr = f"(i_hw_we_{n}_{b.name}[gen_idx]) ? i_hw_wdata_{n}_{b.name}[gen_idx] : (w_rd_{n}[gen_idx] ? '0 : {cur})"
                else:
                    continue
                next_part += f"    assign {nxt} = {expr};\n"
        ff_rtl = ''
        if stored_fields:
            ff_rtl = f'''    // One state bank per generated register index.
    always_ff @(posedge {self.clock}, negedge {self.reset_n}) begin : p_ff_{n}
      if (!{self.reset_n}) begin
{reset_part}      end else begin
{update_part}      end
    end
'''
        if value_part:
            readback = f'''    always_comb begin : p_com_{n}_value
      w_{n}_value[gen_idx] = '0;
{value_part}    end
'''
        else:
            readback = f'''    // Each instance has no readable fields.
    assign w_{n}_value[gen_idx] = '0;
'''
        self.rtl = f'''
  // Parameterized register group {n}: indexed field updates and per-copy storage.
  // Flag parameter overrides outside the declared bank size; legal values omit this branch.
  // Simulation-only check; VLSIT_SYNTHESIS excludes it from synthesis and lint (SCP-03).
`ifndef VLSIT_SYNTHESIS
  generate
    if (({self.count_parameter} < 32'd1) || ({self.count_parameter} > {self.max_parameter})) begin : gen_{n}_invalid_count
      initial $error("{self.count_parameter} must be between 1 and {self.max_count}");
    end
  endgenerate
`endif
  generate
    for (genvar gen_idx = 0; (gen_idx < {self.count_parameter}) && (gen_idx < {self.max_parameter}); gen_idx++) begin : gen_{n}
{next_part}{readback}{ff_rtl}    end
  endgenerate
'''
        for b in stored_fields:
            self.rtl += f"  assign o_{n}_{b.name} = reg_{n}_{b.name};\n"


class apb_protocol:
    def __init__(self, data_wd, addr_wd, async_option):
        self.data_wd = data_wd
        self.addr_wd = addr_wd
        self.async_option = int(async_option)
        align_bits = (data_wd // 8).bit_length() - 1
        self.addr_misaligned_expr = (
            "1'b0" if align_bits == 0 else f"(|i_apb_paddr[{align_bits - 1}:0])")
        self.addr_aligned_expr = (
            "1'b1" if align_bits == 0 else f"(reg_addr[{align_bits - 1}:0] == {align_bits}'b0)")
        self.clk_bus = "i_clk_apb"
        self.rst_bus = "i_rst_n_apb"
        self.clk_reg = "i_clk_reg"
        self.rst_reg = "i_rst_n_reg"
        self.port_groups = []
        self.logic_list = []
        self.gen_port()
        self.gen_logic()
        self.apb_access()
        self.rw_rtl()

    def gen_port(self):
        g = [port_group("APB clock and reset", [port(self.clk_bus, "input", 1), port(self.rst_bus, "input", 1)]),
             port_group("Register clock and reset (used only in asynchronous mode)",
                        [port("i_clk_reg", "input", 1), port("i_rst_n_reg", "input", 1)])]
        g.append(port_group("APB slave interface", [
            port("i_apb_psel", "input", 1),
            port("i_apb_penable", "input", 1),
            port("i_apb_pwrite", "input", 1),
            port("i_apb_paddr", "input", self.addr_wd, "[LPARA_ADDR_W-1:0]"),
            port("i_apb_pwdata", "input", self.data_wd, "[LPARA_DATA_W-1:0]"),
            port("i_apb_pstrb", "input", self.data_wd // 8, "[LPARA_STRB_W-1:0]"),
            port("i_apb_pprot", "input", 3),
            port("o_apb_pready", "output", 1),
            port("o_apb_pslverr", "output", 1),
            port("o_apb_prdata", "output", self.data_wd, "[LPARA_DATA_W-1:0]")]))
        g.append(port_group("Access check control", [port("i_protect_en", "input", 1), port("i_slverr_en", "input", 1)]))
        self.port_groups = g

    def gen_logic(self):
        L = self.logic_list
        for name in ("w_apb_setup", "w_apb_prot_ok", "w_apb_slverr", "w_apb_complete", "w_apb_wr", "w_apb_rd"):
            L.append(port(name, "logic", 1))
        L.append(port("reg_addr", "logic", self.addr_wd, "[LPARA_ADDR_W-1:0]"))
        L.append(port("reg_wdata", "logic", self.data_wd, "[LPARA_DATA_W-1:0]"))
        L.append(port("reg_wstrb", "logic", self.data_wd // 8, "[LPARA_STRB_W-1:0]"))
        L.append(port("w_wmask", "logic", self.data_wd, "[LPARA_DATA_W-1:0]"))
        L.append(port("reg_slverr", "logic", 1))
        L.append(port("w_rd_en", "logic", 1))
        L.append(port("w_wr_en", "logic", 1))
        L.append(port("w_rd_ack_fall", "logic", 1))
        L.append(port("w_rdata_nxt", "logic", self.data_wd, "[LPARA_DATA_W-1:0]"))
        L.append(port("reg_rdata", "logic", self.data_wd, "[LPARA_DATA_W-1:0]"))
        L.append(port("w_clk_reg", "logic", 1))
        L.append(port("w_rst_n_reg", "logic", 1))

    def apb_access(self):
        cb, rb = self.clk_bus, self.rst_bus
        self.access = f"""
  // APB decode: the SETUP phase is PSEL high and PENABLE low and lasts one cycle per transfer.
  // i_slverr_en enables error responses. When disabled, PSTRB still selects the bytes written.
  assign w_apb_setup    = i_apb_psel & ~i_apb_penable;
  assign w_apb_prot_ok  = i_protect_en ? ~i_apb_pprot[1] : 1'b1;
  assign w_apb_slverr   = i_slverr_en & (~w_apb_prot_ok
                                         | {self.addr_misaligned_expr}
                                         | (~&i_apb_pstrb[LPARA_STRB_W-1:0] & i_apb_pwrite));

  // Transfer without error, split into a write and a read.
  assign w_apb_complete = w_apb_setup & ~w_apb_slverr;
  assign w_apb_wr       = i_apb_pwrite & w_apb_complete;
  assign w_apb_rd       = ~i_apb_pwrite & w_apb_complete;

  // Address capture: holds the address of the last transfer without error.
  always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_addr
    if (!{rb})
      reg_addr <= '0;
    else if (w_apb_complete)
      reg_addr <= i_apb_paddr;
  end

  // Write data capture: holds the data of the last write without error.
  always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_wdata
    if (!{rb})
      reg_wdata <= '0;
    else if (w_apb_wr)
      reg_wdata <= i_apb_pwdata;
  end

  // Capture PSTRB independently of i_slverr_en; it always masks the bytes updated by a write.
  always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_wstrb
    if (!{rb})
      reg_wstrb <= '0;
    else if (w_apb_wr)
      reg_wstrb <= i_apb_pstrb[LPARA_STRB_W-1:0];
  end
  generate
    for (genvar gen_lane = 0; gen_lane < LPARA_STRB_W; gen_lane++) begin : gen_apb_wmask
      assign w_wmask[(gen_lane * 8) +: 8] = {{8{{reg_wstrb[gen_lane]}}}};
    end
  endgenerate

  // Error response flop: loaded in every SETUP phase while i_slverr_en is 1, and held otherwise.
  always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_slverr
    if (!{rb})
      reg_slverr <= 1'b0;
    else if (w_apb_setup & i_slverr_en)
      reg_slverr <= w_apb_slverr;
  end

  // PSLVERR output follows the error response flop.
  assign o_apb_pslverr = reg_slverr;
"""

    def rw_rtl(self):
        cb, rb, cr, rr = self.clk_bus, self.rst_bus, self.clk_reg, self.rst_reg
        async_rtl = f'''
      // Async-only request, acknowledge, and synchronizer state.
      logic w_rd_ack;
      logic w_rd_ack_bus;
      logic reg_rd_req;
      logic w_rd_req_nxt;
      logic reg_rd_ack_bus_dly;
      logic w_wr_ack;
      logic w_wr_ack_bus;
      logic reg_wr_req;
      logic w_wr_req_nxt;
      logic w_wr_ack_fall;
      logic reg_wr_ack_bus_dly;
      logic w_rd_req_reg;
      logic reg_rd_req_reg_dly;
      logic w_wr_req_reg;
      logic reg_wr_req_reg_dly;
      logic w_pready_nxt;
      logic reg_pready;

      // Read request and acknowledge toggles cross between the APB and register clocks.
      {SYNC_MODULE} #(
        .PARA_LEVELS (LPARA_SYNC_STAGES)
      ) u_rd_ack_sync (
        .i_clk_dst   ({cb}),
        .i_rst_n_dst ({rb}),
        .i_d         (w_rd_ack),
        .o_q         (w_rd_ack_bus)
      );

      // APB read request is set on a read and cleared by its synchronized acknowledge.
      assign w_rd_req_nxt  = w_rd_ack_bus ? 1'b0 : (w_apb_rd ? 1'b1 : reg_rd_req);
      assign w_rd_ack_fall = reg_rd_ack_bus_dly & ~w_rd_ack_bus;
      always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_rd_req
        if (!{rb}) begin
          reg_rd_req         <= 1'b0;
          reg_rd_ack_bus_dly <= 1'b0;
        end else begin
          reg_rd_req         <= w_rd_req_nxt;
          reg_rd_ack_bus_dly <= w_rd_ack_bus;
        end
      end

      // APB write request uses an independent request/acknowledge toggle.
      {SYNC_MODULE} #(
        .PARA_LEVELS (LPARA_SYNC_STAGES)
      ) u_wr_ack_sync (
        .i_clk_dst   ({cb}),
        .i_rst_n_dst ({rb}),
        .i_d         (w_wr_ack),
        .o_q         (w_wr_ack_bus)
      );
      assign w_wr_req_nxt  = w_wr_ack_bus ? 1'b0 : (w_apb_wr ? 1'b1 : reg_wr_req);
      assign w_wr_ack_fall = reg_wr_ack_bus_dly & ~w_wr_ack_bus;
      always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_wr_req
        if (!{rb}) begin
          reg_wr_req         <= 1'b0;
          reg_wr_ack_bus_dly <= 1'b0;
        end else begin
          reg_wr_req         <= w_wr_req_nxt;
          reg_wr_ack_bus_dly <= w_wr_ack_bus;
        end
      end

      // Read request is synchronized into the register clock domain.
      {SYNC_MODULE} #(
        .PARA_LEVELS (LPARA_SYNC_STAGES)
      ) u_rd_req_sync (
        .i_clk_dst   ({cr}),
        .i_rst_n_dst ({rr}),
        .i_d         (reg_rd_req),
        .o_q         (w_rd_req_reg)
      );
      always_ff @(posedge {cr}, negedge {rr}) begin : p_ff_rd_req_reg
        if (!{rr})
          reg_rd_req_reg_dly <= 1'b0;
        else
          reg_rd_req_reg_dly <= w_rd_req_reg;
      end
      assign w_rd_en  = ~reg_rd_req_reg_dly & w_rd_req_reg;
      assign w_rd_ack = reg_rd_req_reg_dly;

      // Write request is synchronized into the register clock domain.
      {SYNC_MODULE} #(
        .PARA_LEVELS (LPARA_SYNC_STAGES)
      ) u_wr_req_sync (
        .i_clk_dst   ({cr}),
        .i_rst_n_dst ({rr}),
        .i_d         (reg_wr_req),
        .o_q         (w_wr_req_reg)
      );
      always_ff @(posedge {cr}, negedge {rr}) begin : p_ff_wr_req_reg
        if (!{rr})
          reg_wr_req_reg_dly <= 1'b0;
        else
          reg_wr_req_reg_dly <= w_wr_req_reg;
      end
      assign w_wr_en  = ~reg_wr_req_reg_dly & w_wr_req_reg;
      assign w_wr_ack = reg_wr_req_reg_dly;

      // PREADY pulses after an acknowledged operation or a SETUP-phase error.
      assign w_pready_nxt = w_rd_ack_fall | w_wr_ack_fall | (w_apb_slverr & w_apb_setup);
      always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_pready
        if (!{rb})
          reg_pready <= 1'b0;
        else
          reg_pready <= w_pready_nxt;
      end
      assign o_apb_pready = reg_pready;
'''
        sync_rtl = f'''
      // Synchronous-only request capture and response state.
      logic reg_rd_capture;
      logic reg_wr_capture;
      logic w_pready_nxt;
      logic reg_pready;

      // Read/write enables are delayed one cycle in synchronous mode.
      always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_capture
        if (!{rb}) begin
          reg_rd_capture <= 1'b0;
          reg_wr_capture <= 1'b0;
        end else begin
          reg_rd_capture <= w_apb_rd;
          reg_wr_capture <= w_apb_wr;
        end
      end
      assign w_rd_en = reg_rd_capture;
      assign w_wr_en = reg_wr_capture;
      assign w_rd_ack_fall = 1'b0;

      // PREADY pulses after an operation or a SETUP-phase error.
      assign w_pready_nxt = w_wr_en | w_rd_en | (w_apb_slverr & w_apb_setup);
      always_ff @(posedge {cb}, negedge {rb}) begin : p_ff_pready
        if (!{rb})
          reg_pready <= 1'b0;
        else
          reg_pready <= w_pready_nxt;
      end
      assign o_apb_pready = reg_pready;
'''
        self.rtl_rw = f'''
  // Elaboration selects one clock architecture for this single RTL module.
  generate
    if (PARA_ASYNCHRONOUS == 32'd1) begin : g_async_csr
{async_rtl}
    end else begin : g_sync_csr
{sync_rtl}
    end
  endgenerate
'''

    def prdata_rtl(self, reg_list):
        items = ""
        for r in reg_list:
            if isinstance(r, parameterized_register):
                # every element is an item of the same case: the decode of one register never depends on another register
                for index in range(r.max_count):
                    items += (
                        f"      ({r.base_parameter} + (32'd{index} * {r.stride_parameter})): begin\n"
                        f"        if (({r.count_parameter} > 32'd{index}) && ({r.count_parameter} <= {r.max_parameter}))\n"
                        f"          w_rdata_nxt = w_{r.name}_value[{index}];\n"
                        f"      end\n"
                    )
            else:
                items += f"      LPARA_{r.name.upper()}_OFFSET: w_rdata_nxt = w_{r.name}_value;\n"
        self.rtl_prdata = f'''
  // Read data mux returns zero for addresses that do not map to a register.
  always_comb begin : p_com_rdata
    w_rdata_nxt = '0;
    case (32'(reg_addr))
{items}      default: w_rdata_nxt = '0;
    endcase
  end

  // Read response storage follows the selected clock architecture.
  generate
    if (PARA_ASYNCHRONOUS == 32'd1) begin : g_async_rdata
      logic [LPARA_DATA_W-1:0] reg_rdata_bus;

      // Snapshot read data in the register clock domain.
      always_ff @(posedge i_clk_reg, negedge i_rst_n_reg) begin : p_ff_rdata
        if (!i_rst_n_reg)
          reg_rdata <= '0;
        else if (w_rd_en)
          reg_rdata <= w_rdata_nxt;
      end

      // The synchronized acknowledge qualifies the stable bundled read data.
      always_ff @(posedge i_clk_apb, negedge i_rst_n_apb) begin : p_ff_rdata_bus
        if (!i_rst_n_apb)
          reg_rdata_bus <= '0;
        else if (w_rd_ack_fall)
          reg_rdata_bus <= reg_rdata;
      end
      assign o_apb_prdata = reg_rdata_bus;
    end else begin : g_sync_rdata
      // Synchronous read data is captured in the APB/register clock domain.
      always_ff @(posedge i_clk_apb, negedge i_rst_n_apb) begin : p_ff_rdata
        if (!i_rst_n_apb)
          reg_rdata <= '0;
        else if (w_rd_en)
          reg_rdata <= w_rdata_nxt;
      end
      assign o_apb_prdata = reg_rdata;
    end
  endgenerate
'''


class sfr:
    def __init__(self, module_name, addr_wd, data_wd, reg_list, protocol, async_option, sheet="",
                 project="APB-CSR-Generator", author=None, config=None):
        self.module_name = module_name
        self.addr_wd = addr_wd
        self.data_wd = data_wd
        self.async_option = async_option
        self.sheet = sheet
        self.project = project
        try:
            self.generator_user = getpass.getuser()
        except (ImportError, KeyError, OSError):
            self.generator_user = "Unknown"
        self.author = author if author else f"{self.generator_user} (user)"
        self.protocol_name = str(protocol).upper()
        self.config = config or {}
        self.reg_event_sideband = int(self.config.get('reg_event_sideband', 0)) == 1
        if self.protocol_name in {'APB', 'APB4'}:
            self.protocol_name = 'APB'
            self.protocol = apb_protocol(data_wd=data_wd, addr_wd=addr_wd, async_option=async_option)
            self.protocol.clock_assign = (
                "  assign w_clk_reg = (PARA_ASYNCHRONOUS == 32'd1) ? i_clk_reg : i_clk_apb;\n"
                "  assign w_rst_n_reg = (PARA_ASYNCHRONOUS == 32'd1) ? i_rst_n_reg : i_rst_n_apb;\n")
            self.protocol.extra_parameters = []
            self.protocol.extra_localparams = ""
            self.protocol_name = 'APB4'
        elif self.protocol_name in {'AXI', 'AXIL', 'AXI4-LITE', 'AXI4_LITE'}:
            self.protocol_name = 'AXI4-Lite'
            self.protocol = axil_protocol(
                data_wd=data_wd, addr_wd=addr_wd, async_option=async_option,
                strobe_mode=self.config.get('strobe_mode', 'HONOR'),
                outstanding_mode=self.config.get('outstanding_mode', 'SINGLE'),
                rd_depth=self.config.get('rd_depth', 2), wr_depth=self.config.get('wr_depth', 2),
                port=port, port_group=port_group,
                vlsit_style=bool(self.config.get('vlsit_style', False)))
        elif self.protocol_name in {'AHB', 'AHB-LITE', 'AHB_LITE'}:
            self.protocol_name = 'AHB-Lite'
            self.protocol = ahblite_protocol(
                data_wd=data_wd, addr_wd=addr_wd, async_option=async_option,
                strobe_mode=self.config.get('strobe_mode', 'HONOR'),
                endian_mode=self.config.get('ahb_endian', 'LITTLE'),
                port=port, port_group=port_group,
                vlsit_style=bool(self.config.get('vlsit_style', False)))
        else:
            print(f"ERROR: protocol {protocol} is not implemented")
            sys.exit(1)
        self.rtl = ''
        self.reg_list = reg_list
        safety = self.config.get('safety')
        self.safety = SafetyProfile(safety, self.protocol_name, data_wd, async_option, reg_list) if safety else None
        self.gen_port_logic_rtl()

    def gen_port_logic_rtl(self):
        groups = list(self.protocol.port_groups)
        if self.safety:
            groups.append(port_group("Trusted safety companion and SoC reaction", self.safety.ports(port)))
        if self.reg_event_sideband:
            groups.append(port_group("Register transaction event sideband", [
                port("o_reg_rd_en", "output", 1),
                port("o_reg_rd_addr", "output", self.addr_wd, "[LPARA_ADDR_W-1:0]"),
                port("o_reg_wr_en", "output", 1),
                port("o_reg_wr_addr", "output", self.addr_wd, "[LPARA_ADDR_W-1:0]")]))
        for r in self.reg_list:
            if r.port_list:
                title = f"Register bank {r.name}" if isinstance(r, parameterized_register) else f"Register {r.name}"
                mirror_ports = self.safety.output_ports(r, port) if self.safety else []
                groups.append(port_group(title, r.port_list + mirror_ports))
        # Check flattened identifiers across bus, sideband and field namespaces.
        signals = set()
        for group in groups:
            for signal in group.ports:
                if signal.name in signals:
                    sys.exit(f"ERROR: generated port name collision: {signal.name}")
                signals.add(signal.name)
        for bank in [self.protocol, *self.reg_list]:
            for signal in bank.logic_list:
                if signal.name in signals:
                    sys.exit(f"ERROR: generated signal name collision: {signal.name}")
                signals.add(signal.name)
        self.port_rtl = ports_rtl(groups)
        self.logic_rtl = ''
        for l in self.protocol.logic_list:
            self.logic_rtl += l.logic_rtl()
        for r in self.reg_list:
            for lr in r.logic_list:
                self.logic_rtl += lr.logic_rtl()

    def gen_json(self):
        register_rows = []
        for r in self.reg_list:
            bit_rows = [{
                "Bit Name": str(b.name),
                "Bit Type": str(b.type),
                "Bit Field": str(b.field),
                "Reset Value": str(b.reset_val),
                "Description": str(b.description),
            } for b in r.bit]
            register_rows.append({
                "Register Name": str(r.name),
                "Offset": str(r.offset),
                "Repeat Mode": str(getattr(r, 'repeat_mode', 'NONE')),
                "Count or Default": str(getattr(r, 'count_default', 1)),
                "Offset Stride": str(getattr(r, 'offset_stride', 0)),
                "Maximum Count": str(getattr(r, 'max_count', 1)),
                "Reset Value": str(r.reset),
                "Description": str(r.description),
                "Bits": bit_rows,
            })

        debug_data = {
            "Project": str(self.project),
            "Module": "JSON debug file",
            "Function": "Used to check the configuration after generation",
            "Author": str(self.author),
            "Generator": self.generator_user,
            "Generator version": VERSION,
            "Page": "VLSI Technology",
            "Table - Configuration": [{
                "Module Name": str(self.module_name),
                "Address Width": str(self.addr_wd),
                "Data Width": str(self.data_wd),
                "Protocol": str(self.protocol_name),
                "Asynchronous": str(self.async_option),
                "Strobe Mode": str(self.config.get('strobe_mode', 'HONOR')),
                "AXI Outstanding Mode": str(self.config.get('outstanding_mode', 'N/A')),
                "AXI Read Depth": str(self.config.get('rd_depth', 'N/A')),
                "AXI Write Depth": str(self.config.get('wr_depth', 'N/A')),
                "AHB Endian": str(self.config.get('ahb_endian', 'N/A')),
                "Register Event Sideband": str(int(self.reg_event_sideband)),
            }],
            "Table - Register Definition": register_rows,
        }
        self.json = json.dumps(debug_data, indent=4) + "\n"

    def gen_rtl(self):
        header = f'''/*
 * Project      : {self.project}
 * Author       : {self.author}
 * AI Flow      : {FLOW_NAME}
 * AI Flow Page : {FLOW_PAGE}
 * Date         : {date.today().isoformat()}
 * Description  : {self.protocol_name} CSR register interface with configurable access and CDC mode.
 *                PARA_ASYNCHRONOUS selects same-clock or asynchronous FIFO operation.
 *                Generated by APB-CSR-Generator v{VERSION}; do not edit by hand.
 *                Source: sheet {self.sheet} of the CSR workbook.
 *                The RTL follows the VLSIT RTL Design Rule v2.
 */
`timescale 1ns/1ps
'''
        localparam_offset = ("  localparam logic [31:0] LPARA_ADDR_W = " + f"32'd{self.addr_wd},\n"
                             "  localparam logic [31:0] LPARA_DATA_W = " + f"32'd{self.data_wd},\n"
                             "  localparam logic [31:0] LPARA_STRB_W = " + f"32'd{self.data_wd // 8},\n")
        if self.protocol_name == 'APB4':
            localparam_offset += "  localparam logic [31:0] LPARA_SYNC_STAGES = 32'd2,\n"
        reg_rtl = ''
        reg_we = ''
        reg_rd = ''
        parameter_lines = []
        for r in self.reg_list:
            localparam_offset += r.lcparam
            if self.safety and r in self.safety.protected:
                reg_rtl += r.rtl.replace(f"(w_we_{r.name} &", f"(w_we_{r.name} & w_saf_commit_{r.name} &")
            else:
                reg_rtl += r.rtl
            if self.safety:
                # A field enable must agree with both the bus decode and the checked address.
                qualifier = " (32'(reg_addr) == w_saf_expected_addr) & "
                reg_we += r.we_rtl.replace("w_wr_en & ", "w_wr_en &" + qualifier)
                reg_rd += r.rd_rtl.replace("w_rd_en & ", "w_rd_en &" + qualifier)
            else:
                reg_we += r.we_rtl
                reg_rd += r.rd_rtl
            if isinstance(r, parameterized_register):
                parameter_lines.append(
                    f"  // Parameter Description: number of generated {r.name} registers.\n"
                    f"  // Parameter values: 1 through {r.max_count}; default follows the workbook.\n"
                    f"  // Parameter unit: register count\n"
                    f"  parameter logic [31:0] {r.count_parameter} = 32'd{r.count_default}"
                )
        if self.protocol.extra_localparams:
            localparam_offset += self.protocol.extra_localparams + "\n"
        else:
            localparam_offset = localparam_offset[:-2] + "\n"
        self.protocol.prdata_rtl(self.reg_list)
        access = self.protocol.access
        transfer = self.protocol.rtl_rw
        read_decode = self.protocol.rtl_prdata
        clock_assign = self.protocol.clock_assign
        safety_declarations = ""
        if self.safety:
            clock_assign = "".join(line for line in clock_assign.splitlines(keepends=True)
                                   if "assign w_rst_n_reg" not in line)
            if self.protocol_name == "APB4":
                access = self.safety.apb()
                transfer = ""
                read_decode = read_decode.split("  // Read response storage", 1)[0]
            elif self.protocol_name == "AXI4-Lite":
                access = self.safety.axil(access)
            else:
                access = self.safety.ahb(access)
            access += self.safety.guard()
            safety_declarations, access = declare_module_signals(access)
        enables_part = ""
        if reg_we or reg_rd:
            enables_part = f"\n  // Per-register write/read address enables.\n{reg_we}{reg_rd}"
        if self.reg_event_sideband:
            terms = [f"(w_we_{r.name} && w_saf_commit_{r.name})"
                     if self.safety and r in self.safety.protected else f"(|w_we_{r.name})"
                     for r in self.reg_list if r.has_we]
            wr_expr = "\n    | ".join(terms) if terms else "1'b0"
            enables_part += f"""
  // Register transaction events are qualified by the captured APB transfer.
  // Read events include aligned unmapped reads, which return zero. Unaligned reads
  // are suppressed even when the APB error response is disabled.
  assign o_reg_rd_en   = w_rd_en & {self.protocol.addr_aligned_expr};
  assign o_reg_rd_addr = o_reg_rd_en ? reg_addr : '0;

  // Write events are asserted only for a mapped register with at least one
  // software-writable field; rejected and read-only writes do not assert this event.
  assign o_reg_wr_en   =
    {wr_expr};
  assign o_reg_wr_addr = o_reg_wr_en ? reg_addr : '0;
"""
            if self.safety:
                enables_part = enables_part.replace(f"    {wr_expr};", f"    (|reg_wstrb) & ({wr_expr});")
        parameter_lines.insert(0,
            "  // Parameter Description: select same-clock or asynchronous bus-to-register crossing logic.\n"
            "  // Parameter values: 0 (synchronous) or 1 (asynchronous); default follows the workbook.\n"
            "  // Parameter unit: none\n"
            f"  parameter logic [31:0] PARA_ASYNCHRONOUS = 32'd{int(self.async_option)}"
        )
        parameter_lines.extend(self.protocol.extra_parameters)
        parameter_block = ",\n".join(parameter_lines)
        body = f'''
module {self.module_name} #(
{parameter_block},
{localparam_offset}) (
{self.port_rtl});

  // Internal signal declarations
{self.logic_rtl}{safety_declarations}
  // The parameter selects the register clock/reset for the chosen bus front end.
{clock_assign}
{access}{enables_part}{transfer}{reg_rtl}{read_decode}
endmodule
'''
        self.rtl = header + body


SYNC_MODEL = f'''/*
 * Project      : APB-CSR-Generator
 * Author       : Trthinh (Ethan) (user)
 * AI Flow      : {FLOW_NAME}
 * AI Flow Page : {FLOW_PAGE}
 * Date         : 2026-10-28
 * Description  : Behavioral synchronizer model of the generated CSR.
 *                One bit, PARA_LEVELS flip-flops in series.
 *                Placeholder: replace this file by a wrapper of the synchronizer cell of the
 *                technology library before tape-out; keep the module name and the port names.
 *                The RTL follows the VLSIT RTL Design Rule v2.
 */
`timescale 1ns/1ps

module {SYNC_MODULE} #(
  // Parameter Description: number of flip-flop stages of the synchronizer.
  // Parameter values: 2 or more; default is 2.
  // Parameter unit: count
  parameter logic [31:0] PARA_LEVELS = 2
) (
  // Destination clock and reset
  input  wire  i_clk_dst,
  input  wire  i_rst_n_dst,

  // Synchronized bit
  input  wire  i_d,
  output logic o_q
);

  // Internal signal declarations
  logic [PARA_LEVELS-1:0] reg_sync;

  // Synchronizer chain: the input is shifted through PARA_LEVELS flip-flops, cleared by the reset.
  always_ff @(posedge i_clk_dst, negedge i_rst_n_dst) begin : p_ff_sync
    if (!i_rst_n_dst)
      reg_sync <= '0;
    else
      reg_sync <= {{reg_sync[PARA_LEVELS-2:0], i_d}};
  end

  // Output mapping: the last stage is the synchronized bit.
  assign o_q = reg_sync[PARA_LEVELS-1];

endmodule
'''


def read_workbook(path, sheet_name):
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException
    try:
        wb = openpyxl.load_workbook(path)
    except (OSError, BadZipFile, InvalidFileException, KeyError) as exc:
        sys.exit(f"ERROR: cannot read workbook {path}: {exc}")
    if sheet_name not in wb.sheetnames:
        sys.exit(f"ERROR: sheet {sheet_name!r} was not found in {path}")
    ws = wb[sheet_name]

    def cell(row, col):
        """Value of a cell; None when the sheet is narrower than the column (7-column workbooks have no repeat columns)."""
        cells = ws[row]
        return cells[col].value if col < len(cells) else None

    start_config = 0
    start_reg = 0
    reg_list = []
    cfg = {}
    safety_config = {}
    safety_columns = {}
    config_labels = set()
    start_col = 0
    reg_col = start_col
    offset_col = start_col + 1
    reset_col = start_col + 5
    des_col = start_col + 6
    bit_name_col = start_col + 2
    bit_field_col = start_col + 3
    bit_type_col = start_col + 4
    repeat_mode_col = start_col + 7
    repeat_count_col = start_col + 8
    offset_stride_col = start_col + 9
    max_count_col = start_col + 10
    reg_name = ''
    raw_regs = []
    for row in range(1, ws.max_row + 1):
        if start_reg == 0:
            if start_config == 0:
                if 'Table - Configuration' in str(cell(row, start_col)):
                    start_config = 1
            else:
                label = str(cell(row, start_col)).strip()
                if label in {'Module Name', 'Protocol', 'Data Width', 'Address Width', 'Asynchronous',
                             'Strobe Mode', 'AXI Outstanding Mode', 'Read Outstanding Depth',
                             'Write Outstanding Depth', 'AHB Endian', 'Register Event Sideband'}:
                    if label in config_labels:
                        raise ValueError(f"duplicate configuration setting: {label}")
                    config_labels.add(label)
                if label in SAFETY_KEYS:
                    key = SAFETY_KEYS[label]
                    if key in safety_config:
                        raise ValueError(f"duplicate safety setting: {label}")
                    safety_config[key] = cell(row, start_col + 1)
                if 'Module Name' in label:
                    cfg['module_name'] = cell(row, start_col + 1)
                if 'Protocol' in label:
                    cfg['protocol'] = cell(row, start_col + 1)
                if 'Data Width' in label:
                    cfg['data_wd'] = parse_number(cell(row, start_col + 1), label)
                if 'Address Width' in label:
                    cfg['addr_wd'] = parse_number(cell(row, start_col + 1), label)
                if 'Asynchronous' in label:
                    cfg['async_option'] = parse_number(cell(row, start_col + 1), label)
                if 'Strobe Mode' in label:
                    cfg['strobe_mode'] = str(cell(row, start_col + 1)).strip().upper()
                if 'Outstanding Mode' in label:
                    cfg['outstanding_mode'] = str(cell(row, start_col + 1)).strip().upper()
                if 'Read Outstanding Depth' in label:
                    cfg['rd_depth'] = parse_number(cell(row, start_col + 1), label)
                if 'Write Outstanding Depth' in label:
                    cfg['wr_depth'] = parse_number(cell(row, start_col + 1), label)
                if 'AHB Endian' in label:
                    cfg['ahb_endian'] = str(cell(row, start_col + 1)).strip().upper()
                if 'Register Event Sideband' in label:
                    cfg['reg_event_sideband'] = parse_number(cell(row, start_col + 1), label)
                if 'REGISTER' in label:
                    start_reg = 1
                    for col, header in enumerate(ws[row]):
                        key = str(header.value).strip().upper()
                        if key in {"SAFETY_CLASS", "SAFE_VALUE", "SAFETY_REQ_ID", "SAFETY_OWNER", "SAFETY_CONSUMER"}:
                            if key in safety_columns:
                                raise ValueError(f"duplicate safety column: {key}")
                            safety_columns[key] = col
        else:
            if cell(row, 0) is not None:
                reg_name = cell(row, reg_col)
                raw_regs.append({"name": reg_name, "offset": cell(row, offset_col), "reset": cell(row, reset_col),
                                 "description": cell(row, des_col), "bits": [],
                                 "repeat_mode": cell(row, repeat_mode_col),
                                 "repeat_count": cell(row, repeat_count_col),
                                 "offset_stride": cell(row, offset_stride_col),
                                 "max_count": cell(row, max_count_col),
                                 "safety": {key: cell(row, col) for key, col in safety_columns.items()}})
            else:
                bit_name = cell(row, bit_name_col)
                bit_field = cell(row, bit_field_col)
                if bit_name is None and bit_field is None:
                    continue    # an empty row of the sheet is not a field
                if not raw_regs:
                    raise ValueError(f"field on row {row} has no preceding register")
                raw_regs[-1]["bits"].append((bit_name, bit_field, cell(row, bit_type_col),
                                             cell(row, reset_col), cell(row, des_col)))
    if not raw_regs:
        raise ValueError(f"sheet {sheet_name!r} has no register definitions")
    cfg["safety_config"] = safety_config
    return cfg, raw_regs


def main():
    parser = argparse.ArgumentParser(description="APB-CSR-Generator: APB4, AXI4-Lite, or AHB-Lite CSR RTL from Excel")
    parser.add_argument("workbook")
    parser.add_argument("sheet")
    parser.add_argument("--out", default=os.getcwd(), help="folder that receives RTL/ and Debug/ (default: current folder)")
    parser.add_argument("--project", default="APB-CSR-Generator", help="Project field of the file header")
    parser.add_argument("--author", default=None, help="Author field of the file header, '<name> (user)'")
    parser.add_argument("--vlsit-style", action="store_true",
                        help="format generated RTL to follow VLSIT_RTL_Design_Rule.md v2")
    args = parser.parse_args()

    print("Start the CSR Generation!")
    print("The register configured will be shown below!")
    script_path = os.path.dirname(os.path.realpath(__file__))
    try:
        cfg, raw_regs = read_workbook(args.workbook, args.sheet)
    except ValueError as exc:
        parser.error(str(exc))
    for key in ('module_name', 'protocol', 'data_wd', 'addr_wd', 'async_option'):
        if key not in cfg:
            print(f"ERROR: the configuration table of the sheet {args.sheet} has no value for {key}")
            sys.exit(1)
    if int(cfg['async_option']) not in (0, 1):
        print("ERROR: Asynchronous must be 0 or 1")
        sys.exit(1)
    cfg.setdefault('strobe_mode', 'HONOR')
    cfg.setdefault('outstanding_mode', 'SINGLE')
    cfg.setdefault('rd_depth', 2)
    cfg.setdefault('wr_depth', 2)
    cfg.setdefault('ahb_endian', 'LITTLE')
    cfg.setdefault('reg_event_sideband', 0)
    cfg['vlsit_style'] = bool(args.vlsit_style)
    cfg['protocol'] = str(cfg['protocol']).strip()
    cfg['strobe_mode'] = str(cfg['strobe_mode']).upper()
    cfg['outstanding_mode'] = str(cfg['outstanding_mode']).upper()
    cfg['ahb_endian'] = str(cfg['ahb_endian']).upper()
    protocol_key = cfg['protocol'].upper().replace('_', '-').replace(' ', '')
    if cfg['ahb_endian'] == 'N/A' and protocol_key not in {'AHB', 'AHB-LITE'}:
        cfg['ahb_endian'] = 'LITTLE'
    if protocol_key not in {'APB', 'APB4', 'AXI', 'AXIL', 'AXI4-LITE', 'AHB', 'AHB-LITE'}:
        print(f"ERROR: Protocol must be APB4, AXI4-Lite, or AHB-Lite; got {cfg['protocol']!r}")
        sys.exit(1)
    if cfg['strobe_mode'] not in {'HONOR', 'REJECT'}:
        print("ERROR: Strobe Mode must be HONOR or REJECT")
        sys.exit(1)
    if cfg['outstanding_mode'] not in {'SINGLE', 'READ_WRITE', 'QUEUED'}:
        print("ERROR: AXI Outstanding Mode must be SINGLE, READ_WRITE, or QUEUED")
        sys.exit(1)
    if not (1 <= int(cfg['rd_depth']) <= 8 and 1 <= int(cfg['wr_depth']) <= 8):
        print("ERROR: AXI read and write outstanding depths must be between 1 and 8")
        sys.exit(1)
    if cfg['ahb_endian'] not in {'LITTLE', 'BE8', 'BE32'}:
        print("ERROR: AHB Endian must be LITTLE, BE8, or BE32")
        sys.exit(1)
    if int(cfg['reg_event_sideband']) not in (0, 1):
        print("ERROR: Register Event Sideband must be 0 or 1")
        sys.exit(1)
    if int(cfg['reg_event_sideband']) == 1 and protocol_key not in {'APB', 'APB4'}:
        print("ERROR: Register Event Sideband is implemented for APB4 only")
        sys.exit(1)
    reg_list = []
    address_slots = set()
    generated_names = set()
    generated_parameter_names = {"PARA_ASYNCHRONOUS"}
    clock = 'w_clk_reg'
    reset_n = 'w_rst_n_reg'
    address_width = int(cfg['addr_wd'])
    data_width = int(cfg['data_wd'])
    if address_width < 1 or address_width > 32:
        print("ERROR: Address Width must be between 1 and 32 bits")
        sys.exit(1)
    if data_width < 8 or data_width > 32 or data_width % 8:
        print("ERROR: Data Width must be a byte multiple from 8 through 32 bits")
        sys.exit(1)
    if protocol_key in {'APB', 'APB4'} and data_width not in {8, 16, 32}:
        print("ERROR: APB4 Data Width must be 8, 16, or 32 bits")
        sys.exit(1)
    if protocol_key not in {'APB', 'APB4'} and (data_width != 32 or address_width < 2):
        print("ERROR: AXI4-Lite and AHB-Lite profiles require 32-bit data and Address Width of at least 2")
        sys.exit(1)
    word_bytes = data_width // 8
    address_align_bits = word_bytes.bit_length() - 1
    if address_width < max(1, address_align_bits):
        print(f"ERROR: Address Width must be at least {max(1, address_align_bits)} bits for {data_width}-bit data")
        sys.exit(1)
    max_address = (1 << address_width) - 1

    def validate_identifier(name, label):
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_$]*", name):
            print(f"ERROR: {label} must be a valid SystemVerilog identifier; got {name!r}")
            sys.exit(1)

    validate_identifier(cfg['module_name'], "Module Name")
    if cfg['module_name'] in SV_KEYWORDS:
        parser.error(f"Module Name {cfg['module_name']!r} is a reserved SystemVerilog keyword")

    def add_address_range(name, base, stride, count):
        for index in range(count):
            address = base + (index * stride)
            if address > max_address:
                print(f"ERROR: register {name}_{index} address {offset_text(address)} exceeds Address Width {address_width}")
                sys.exit(1)
            if address % word_bytes:
                print(f"ERROR: register {name}_{index} address {offset_text(address)} is not aligned to {word_bytes} bytes")
                sys.exit(1)
            if address in address_slots:
                print(f"ERROR: register address {offset_text(address)} overlaps another register or repeated group")
                sys.exit(1)
            address_slots.add(address)

    for rr in raw_regs:
        base_name = str(rr["name"]).strip()
        validate_identifier(base_name, "Register name")
        base_offset = parse_number(rr["offset"], f"offset of register {base_name}")
        mode = str(rr.get("repeat_mode") or "NONE").strip().upper()
        if mode == "":
            mode = "NONE"
        if mode not in {"NONE", "FIXED", "PARAMETERIZED"}:
            print(f"ERROR: register {base_name} REPEAT MODE must be NONE, FIXED, or PARAMETERIZED; got {mode!r}")
            sys.exit(1)
        metadata = rr["safety"]
        safety_class = str(metadata.get("SAFETY_CLASS") or "QM").strip().upper()
        if safety_class not in {"QM", "SAFETY"}:
            parser.error(f"{base_name}: SAFETY_CLASS must be QM or SAFETY")
        if safety_class == "SAFETY" and mode != "NONE":
            parser.error(f"{base_name}: protected words cannot be repeated")
        if safety_class == "QM" and any(meta not in (None, "") for key, meta in metadata.items() if key != "SAFETY_CLASS"):
            parser.error(f"{base_name}: safety word metadata requires SAFETY_CLASS=SAFETY")
        safety_metadata = {
            "class": safety_class,
            "safe_value": metadata.get("SAFE_VALUE"),
            "requirement": str(metadata.get("SAFETY_REQ_ID") or "").strip(),
            "owner": str(metadata.get("SAFETY_OWNER") or "").strip(),
            "consumer": str(metadata.get("SAFETY_CONSUMER") or "").strip(),
        }

        repeat_count = rr.get("repeat_count")
        stride_value = rr.get("offset_stride")
        max_count_value = rr.get("max_count")
        if mode == "NONE":
            if any(value not in (None, "") for value in (repeat_count, stride_value, max_count_value)):
                print(f"ERROR: register {base_name} has repeat metadata but REPEAT MODE is NONE")
                sys.exit(1)
            count = 1
            max_count = 1
            stride = word_bytes
        elif mode == "FIXED":
            if repeat_count in (None, ""):
                print(f"ERROR: register {base_name} FIXED mode requires COUNT / DEFAULT")
                sys.exit(1)
            count = parse_number(repeat_count, f"count of register {base_name}")
            if count < 1:
                print(f"ERROR: register {base_name} count must be at least 1")
                sys.exit(1)
            if count > 1 and stride_value in (None, ""):
                print(f"ERROR: register {base_name} FIXED mode with count > 1 requires OFFSET STRIDE")
                sys.exit(1)
            stride = parse_number(stride_value, f"offset stride of register {base_name}") if stride_value not in (None, "") else word_bytes
            max_count = count
            if max_count_value not in (None, ""):
                print(f"ERROR: register {base_name} FIXED mode must leave MAX COUNT blank")
                sys.exit(1)
        else:
            if repeat_count in (None, "") or max_count_value in (None, "") or stride_value in (None, ""):
                print(f"ERROR: register {base_name} PARAMETERIZED mode requires COUNT / DEFAULT, OFFSET STRIDE, and MAX COUNT")
                sys.exit(1)
            count = parse_number(repeat_count, f"default count of register {base_name}")
            max_count = parse_number(max_count_value, f"maximum count of register {base_name}")
            stride = parse_number(stride_value, f"offset stride of register {base_name}")
            if count < 1 or max_count < count:
                print(f"ERROR: register {base_name} requires 1 <= default count <= maximum count")
                sys.exit(1)

        if base_offset % word_bytes:
            print(f"ERROR: base offset of register {base_name} must be aligned to {word_bytes} bytes")
            sys.exit(1)
        if stride < word_bytes or stride % word_bytes:
            print(f"ERROR: register {base_name} OFFSET STRIDE must be a multiple of {word_bytes} bytes and at least one register wide")
            sys.exit(1)
        address_count = max_count if mode == "PARAMETERIZED" else count
        add_address_range(base_name, base_offset, stride, address_count)

        def make_bit_list(register_name):
            result = []
            seen_fields = set()
            used_bits = 0
            for bit_name, bit_field, bit_type, bit_reset, bit_des in rr["bits"]:
                if bit_name is None or bit_field is None:
                    print(f"ERROR: register {register_name} contains a field without a name or bit range")
                    sys.exit(1)
                field_name = str(bit_name).strip()
                validate_identifier(field_name, f"Field name in {register_name}")
                if field_name in seen_fields and field_name != RSVD_KEY:     # several reserved ranges are legal
                    print(f"ERROR: register {register_name} has duplicate field name {field_name}")
                    sys.exit(1)
                seen_fields.add(field_name)
                try:
                    field_msb, field_lsb = parse_bit_range(bit_field)
                except ValueError as exc:
                    print(f"ERROR: register {register_name} field {field_name}: {exc}")
                    sys.exit(1)
                if field_msb >= data_width:
                    print(f"ERROR: register {register_name} field {field_name} range {bit_field!r} exceeds Data Width {data_width}")
                    sys.exit(1)
                field_mask = ((1 << (field_msb - field_lsb + 1)) - 1) << field_lsb
                if used_bits & field_mask:
                    print(f"ERROR: register {register_name} field {field_name} overlaps another field at range {bit_field}")
                    sys.exit(1)
                used_bits |= field_mask
                normalized_field = f"[{field_msb}]" if field_msb == field_lsb else f"[{field_msb}:{field_lsb}]"
                normalized_type = str(bit_type).strip().lower()
                if field_name == RSVD_KEY and normalized_type != 'ro':
                    parser.error(f"{register_name}: reserved fields must be read-only (ro)")
                if normalized_type not in VALID_BIT_TYPES:
                    print(f"ERROR: unsupported bit type {bit_type!r}; supported types: {', '.join(sorted(VALID_BIT_TYPES))}")
                    sys.exit(1)
                print("Register: ", register_name, ", Bit name: ", field_name, ", Bit Type: ", normalized_type)
                result.append(bit(name=field_name, field=normalized_field, type=normalized_type,
                                  reset_val=bit_reset, description=bit_des, reg_group=register_name,
                                  async_option=cfg['async_option']))
            if not result:
                print(f"ERROR: register {register_name} must define at least one field")
                sys.exit(1)
            return result

        if mode == "FIXED":
            for index in range(count):
                register_name = f"{base_name}_{index}"
                validate_identifier(register_name, "Generated register name")
                if register_name in generated_names:
                    print(f"ERROR: generated register name {register_name} is duplicated")
                    sys.exit(1)
                generated_names.add(register_name)
                reg = register(name=register_name, offset=offset_text(base_offset + index * stride),
                               reset=rr["reset"], description=rr["description"],
                               bit_list=make_bit_list(register_name), clock=clock, reset_n=reset_n)
                reg.repeat_mode = mode
                reg.safety_metadata = safety_metadata
                reg.count_default = count
                reg.offset_stride = stride
                reg.max_count = count
                reg_list.append(reg)
        elif mode == "PARAMETERIZED":
            if base_name in generated_names:
                print(f"ERROR: generated register group name {base_name} is duplicated")
                sys.exit(1)
            count_parameter = f"PARA_{base_name.upper()}_COUNT"
            if count_parameter in generated_parameter_names:
                print(f"ERROR: generated parameter name {count_parameter} is duplicated")
                sys.exit(1)
            generated_parameter_names.add(count_parameter)
            generated_names.add(base_name)
            reg = parameterized_register(name=base_name, offset=base_offset, reset=rr["reset"],
                                         description=rr["description"], bit_list=make_bit_list(base_name),
                                         clock=clock, reset_n=reset_n, count_default=count,
                                         offset_stride=stride, max_count=max_count,
                                         vlsit_style=args.vlsit_style)
            reg.repeat_mode = mode
            reg.safety_metadata = safety_metadata
            reg_list.append(reg)
        else:
            if base_name in generated_names:
                print(f"ERROR: register name {base_name} is duplicated")
                sys.exit(1)
            generated_names.add(base_name)
            reg = register(name=base_name, offset=offset_text(base_offset), reset=rr["reset"],
                           description=rr["description"], bit_list=make_bit_list(base_name),
                           clock=clock, reset_n=reset_n)
            reg.repeat_mode = mode
            reg.safety_metadata = safety_metadata
            reg.count_default = 1
            reg.offset_stride = word_bytes
            reg.max_count = 1
            reg_list.append(reg)
    localparam_names = {"LPARA_ADDR_W", "LPARA_DATA_W", "LPARA_STRB_W", "LPARA_SYNC_STAGES"}
    for reg in reg_list:
        if isinstance(reg, parameterized_register):
            names = {reg.base_parameter, reg.stride_parameter, reg.max_parameter}
        else:
            names = {f"LPARA_{reg.name.upper()}_OFFSET"}
        collisions = localparam_names & names
        if collisions:
            print(f"ERROR: generated localparam name collision: {', '.join(sorted(collisions))}")
            sys.exit(1)
        localparam_names.update(names)
    try:
        cfg["safety"] = checked_profile(cfg["safety_config"], address_width, data_width, address_slots, reg_list, parse_number)
    except ValueError as exc:
        parser.error(str(exc))
    fifo_modules = ()
    if protocol_key not in {"APB", "APB4"}:
        fifo_modules = (ASYNC_FIFO_MODULE, SYNC_FIFO_MODULE)
        if cfg["safety"]:
            fifo_modules = tuple(name.replace("m_csr_", "m_csr_safe_", 1) for name in fifo_modules)
    support_modules = {SYNC_MODULE, *fifo_modules}
    if cfg["safety"]:
        support_modules.add("m_csr_safety_guard")
    if cfg["module_name"] in support_modules:
        parser.error(f"Module Name {cfg['module_name']!r} collides with a generated support module")
    s = sfr(cfg['module_name'], cfg['addr_wd'], cfg['data_wd'], reg_list, cfg['protocol'], cfg['async_option'],
            sheet=args.sheet, project=args.project, author=args.author, config=cfg)
    s.gen_rtl()
    if args.vlsit_style:
        rtl = s.rtl
        if s.safety:
            # The top formatter also translates legacy FIFO formal names.
            # Keep the shared safety models' ABI independent of the top format.
            rtl = re.sub(
                r"\bm_csr_(?:safe_(?:async|sync)_fifo|safety_guard)\b[^;]+;",
                lambda match: re.sub(r"\.(\w+)\s*\(", r".csr_safety_formal_\1(", match[0]),
                rtl,
            )
        s.rtl = apply_vlsit_rtl_style(rtl, args.project, s.author, safety=bool(s.safety))
        if s.safety:
            s.rtl = s.rtl.replace(".csr_safety_formal_", ".")

    out = os.path.abspath(args.out)
    print("The output path: ", out)
    print("The tool path: ", script_path)
    rtl_path = out + "/RTL"
    os.makedirs(rtl_path, exist_ok=True)
    with open(rtl_path + '/' + s.module_name + '.sv', 'w') as f:
        f.write(s.rtl)
    models_path = rtl_path + '/models'
    os.makedirs(models_path, exist_ok=True)
    if s.safety:
        guard = Path(script_path) / "models" / "m_csr_safety_guard.sv"
        (Path(models_path) / guard.name).write_bytes(guard.read_bytes())
    sync_model = SYNC_MODEL
    if args.vlsit_style:
        sync_model = apply_vlsit_sync_model_style(sync_model, args.project, s.author)
    # Keep any library wrapper already installed at this path; otherwise create the model.
    sync_model_path = models_path + '/' + SYNC_MODULE + '.sv'
    if os.path.exists(sync_model_path):
        with open(sync_model_path, 'r') as f:
            existing_sync_model = f.read()
        if args.vlsit_style and "Behavioral synchronizer model of the generated CSR." in existing_sync_model:
            with open(sync_model_path, 'w') as f:
                f.write(sync_model)
            print(f"Regenerated built-in models/{SYNC_MODULE}.sv")
        else:
            print(f"Keep the existing models/{SYNC_MODULE}.sv")
    else:
        with open(sync_model_path, 'w') as f:
            f.write(sync_model)
    with open(rtl_path + '/filelist.f', 'w') as f:
        f.write('// filelist.f - generated by APB-CSR-Generator; paths are relative to the folder of this file.\n')
        f.write(f'models/{SYNC_MODULE}.sv\n')
        if s.safety:
            f.write('models/m_csr_safety_guard.sv\n')
        for name in fifo_modules:
            f.write(f'models/{name}.sv\n')
        f.write(s.module_name + '.sv\n')
    if fifo_modules:
        async_name, sync_name = fifo_modules
        fifo_model_path = models_path + '/' + async_name + '.sv'
        with open(fifo_model_path, 'w') as f:
            fifo_rtl = ASYNC_FIFO_MODEL
            if s.safety:
                fifo_rtl = add_fifo_checks(fifo_rtl, asynchronous=True)
            if args.vlsit_style and not s.safety:
                fifo_rtl = apply_vlsit_fifo_model_style(
                    fifo_rtl, args.project, s.author,
                    "Dual-clock first-word-fall-through FIFO for CSR bus requests and responses.", True)
            f.write(fifo_rtl)
        sync_fifo_model_path = models_path + '/' + sync_name + '.sv'
        with open(sync_fifo_model_path, 'w') as f:
            fifo_rtl = SYNC_FIFO_MODEL
            if s.safety:
                fifo_rtl = add_fifo_checks(fifo_rtl, asynchronous=False)
            if args.vlsit_style and not s.safety:
                fifo_rtl = apply_vlsit_fifo_model_style(
                    fifo_rtl, args.project, s.author,
                    "Single-clock first-word-fall-through FIFO for CSR bus requests and responses.", False)
            f.write(fifo_rtl)

    s.gen_json()
    debug_path = out + "/Debug"
    os.makedirs(debug_path, exist_ok=True)
    with open(debug_path + '/debug.json', 'w') as f:
        f.write(s.json)
    if s.safety:
        manifest = dict(module=s.module_name, address_width=address_width, **s.safety.manifest())
        (Path(debug_path) / "safety_manifest.json").write_text(
            json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print("End of the CSR generation! Thank you.")


if __name__ == "__main__":
    main()
