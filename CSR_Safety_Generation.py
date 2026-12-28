"""Emit safety-profile interfaces and protocol adapters for the CSR generator."""

import re


SAFETY_KEYS = {
    "Safety Profile": "profile",
    "Safety Instance ID": "instance",
    "Safety CSR Base": "base",
    "Safety Access Timeout Cycles": "access_timeout",
    "Safety Stage Timeout Cycles": "stage_timeout",
    "Safety PPROT Mask": "prot_mask",
    "Safety PPROT Value": "prot_value",
    "Safety Injection": "injection",
}


def checked_profile(values, addr_width, width, slots, regs, parse_number):
    values = {name: value for name, value in values.items() if value not in (None, "")}
    profile = str(values.get("profile", "OFF")).strip().upper()
    if profile not in {"OFF", "ASIL_B", "ASIL_D"}:
        raise ValueError("Safety Profile must be OFF, ASIL_B or ASIL_D")
    selected = [r for r in regs if r.safety_metadata.get("class") == "SAFETY"]
    if profile == "OFF":
        if selected or (set(values) - {"profile"}):
            raise ValueError("OFF cannot contain safety word or safety configuration metadata")
        return None
    if not 1 <= len(selected) <= 256:
        raise ValueError("A safety profile requires 1 through 256 protected words")
    if any(r.name.lower().startswith("saf_") for r in regs):
        raise ValueError("Register names starting with saf_ are reserved in safety profiles")

    def bounded(key, low, high, default=None):
        number = parse_number(values.get(key, default), f"safety {key}")
        if not low <= number <= high:
            raise ValueError(f"safety {key} must be in {low}..{high}")
        return number

    result = dict(profile=profile, instance=bounded("instance", 1, 65535),
                  base=bounded("base", 0, (1 << addr_width) - 1),
                  access_timeout=bounded("access_timeout", 4, 65535),
                  stage_timeout=bounded("stage_timeout", 4, 65535) if profile == "ASIL_D" else 0,
                  prot_mask=bounded("prot_mask", 0, 7, 0),
                  prot_value=bounded("prot_value", 0, 7, 0),
                  injection=str(values.get("injection", "GUARDED")).strip().upper())
    if profile == "ASIL_B" and "stage_timeout" in values:
        raise ValueError("Safety Stage Timeout Cycles applies only to ASIL_D")
    if result["prot_value"] & ~result["prot_mask"]:
        raise ValueError("Safety PPROT Value contains bits outside Safety PPROT Mask")
    if result["injection"] not in {"OFF", "GUARDED"}:
        raise ValueError("Safety Injection must be OFF or GUARDED")

    step = width // 8
    base = result["base"]
    diag_addresses = set(range(base, base + 8 * step, step))
    if base % step or base + 8 * step > (1 << addr_width) or slots & diag_addresses:
        raise ValueError("Safety CSR Base is misaligned, out of range or overlaps a register")
    for ordinal, reg in enumerate(sorted(selected, key=lambda r: int(r.offset, 16))):
        metadata = reg.safety_metadata
        if reg.repeat_mode != "NONE" or not reg.has_we:
            raise ValueError(f"{reg.name}: protected words must be fixed, non-repeated static rw")
        writable = 0
        reset = 0
        for field in reg.bit:
            if field.type == "ro" and field.name == "reserved" and parse_number(field.reset_val or 0, "reserved reset") == 0:
                continue
            if field.type != "rw":
                raise ValueError(f"{reg.name}.{field.name}: protected word only allows rw and reserved-zero fields")
            lsb = int(re.findall(r"\d+", field.field)[-1])
            writable |= ((1 << field.width) - 1) << lsb
            reset |= parse_number(field.reset_val, f"reset of {reg.name}.{field.name}") << lsb
        value = parse_number(metadata.get("safe_value"), f"SAFE_VALUE of {reg.name}")
        if value < 0 or (value & ~writable):
            raise ValueError(f"{reg.name}: SAFE_VALUE may only set writable bits")
        if not metadata.get("requirement"):
            raise ValueError(f"{reg.name}: protected word requires SAFETY_REQ_ID")
        metadata.update(safe_value=value, writable_mask=writable, reset=reset, ordinal=ordinal)
    return result


def command(prefix, epoch=None, bad="1'b0"):
    fields = [prefix + "_vld", prefix + "_phase", prefix + "_seq", epoch or prefix + "_epoch", prefix + "_crc", bad]
    return "{" + ", ".join(fields) + "}"


def extend_fifo(text, instance, stem, tail_width, asil_d):
    """Carry safety metadata in the same FIFO entry as the legacy payload."""
    pattern = (rf"(m_csr_(?:a?sync)_fifo\s+#\(\.PARA_DATA_W\()([^)]+)"
               rf"(\),\s*\.PARA_DEPTH\([^)]*\)\)\s+{instance}\s*\(.*?\);)")
    def extend(match):
        head, width, body = match.groups()
        legacy_stem = stem[4:] if stem.startswith("axi_") else stem
        for port_name, path, signal in (("i_w_data", "w", "w"), ("o_r_data", "r", "r")):
            orig = f"w_{legacy_stem}_{signal}_data"
            extended = f"{{w_saf_{stem}_{path}, {orig}}}"
            old = f".{port_name}({orig})"
            if old not in body:
                raise ValueError(f"Missing legacy {port_name} in {instance}")
            body = body.replace(old, f".{port_name}({extended})")
        fault_ports = f", .o_saf_fault_wr(w_saf_{stem}_wr_fault), .o_saf_fault_rd(w_saf_{stem}_rd_fault));"
        safety_parameters = f".PARA_SAFETY_D(1'b{int(asil_d)}), "
        if not asil_d and stem.endswith("_rsp") and "m_csr_sync_fifo" in head:
            safety_parameters += ".PARA_SAFETY_RESPONSE(1'b1), "
        safe_head = head.replace("m_csr_", "m_csr_safe_", 1).replace(
            ".PARA_DATA_W(", safety_parameters + ".PARA_DATA_W(")
        return f"{safe_head}{width} + 32'd{tail_width}{body[:-2]}{fault_ports}"
    result, count = re.subn(pattern, extend, text, flags=re.S)
    if count != 2:
        raise ValueError(f"Missing sync/async safety attachment for {instance}: {count} instances")
    return result


def declare_module_signals(text):
    """Place adapter and guard declarations ahead of both sets of assignments."""
    declarations = []

    def separate(match):
        kind, width, tail = match.groups()
        name, equals, expression = tail.partition("=")
        declarations.append(f"  {kind} {width or ''}{name.strip()};\n")
        return f"  assign {name.strip()} = {expression.strip()};" if equals else ""

    body = re.sub(r"^  (wire|logic) (\[[^\]]+\] )?([^;]+);", separate, text, flags=re.M)
    return "".join(declarations), body


def fifo_fault_paths(stems):
    """Command writes and response reads occur in the native bus domain."""
    declarations = []
    bus_faults = []
    register_faults = []
    for stem in stems:
        wr, rd = f"w_saf_{stem}_wr_fault", f"w_saf_{stem}_rd_fault"
        declarations.append(f"  wire {wr}, {rd};")
        if stem.endswith("_cmd"):
            bus_faults.append(wr)
            register_faults.append(rd)
        else:
            bus_faults.append(rd)
            register_faults.append(wr)
    declarations.append(f"  wire w_saf_fifo_bus_fault = {' | '.join(bus_faults)};")
    declarations.append(f"  wire w_saf_fifo_reg_fault = {' | '.join(register_faults)};")
    return "\n".join(declarations) + "\n"


class SafetyProfile:
    def __init__(self, config, protocol, width, async_option, regs):
        self.config = config
        self.protocol = protocol
        self.width = width
        self.lanes = width // 8
        self.async_option = async_option
        self.regs = regs
        self.protected = [r for r in regs if r.safety_metadata.get("class") == "SAFETY"]
        self.asil_d = config["profile"] == "ASIL_D"
        self.injection = config["injection"] == "GUARDED"

    def ports(self, port):
        def inputs(prefix, full=True, include_epoch=True):
            pins = [(prefix + "_vld", 1), (prefix + "_phase", 2), (prefix + "_seq", 16)]
            if include_epoch:
                pins.append((prefix + "_epoch", 16))
            if full:
                pins.append((prefix + "_crc", 16))
            return [port(name, "input", width) for name, width in pins]

        def outputs(prefix):
            return [port(prefix + suffix, "output", width) for suffix, width in
                    (("_vld", 1), ("_seq", 16), ("_epoch", 16), ("_crc", 16), ("_take", 1), ("_kind", 2))]

        pins = [port(name, direction, width) for name, direction, width in (
            ("i_saf_inh", "input", 1), ("i_saf_kill", "input", 1), ("i_saf_arm", "input", 1),
            ("i_saf_epoch", "input", 16), ("o_saf_cfg_valid", "output", 1), ("o_saf_inhibit", "output", 1),
            ("o_saf_alarm", "output", 2), ("o_saf_diag", "output", 1), ("o_saf_cause", "output", 8),
            ("o_saf_first_addr", "output", 32), ("o_saf_first_seq", "output", 16))]
        if self.protocol == "AXI4-Lite":
            pins += inputs("i_saf_aw") + inputs("i_saf_w", full=False) + inputs("i_saf_ar")
            pins += outputs("o_saf_b") + outputs("o_saf_r")
        else:
            pins += inputs("i_saf_req", include_epoch=True) + outputs("o_saf_rsp")
            if self.protocol == "AHB-Lite":
                pins += inputs("i_saf_data", full=False)
        if self.injection:
            pins.append(port("i_saf_test_en", "input", 1))
            if self.width < 32:
                pins += [port("i_saf_test_key", "input", 32), port("i_saf_inject", "input", 1),
                         port("i_saf_test_sel", "input", 3), port("i_saf_test_word", "input", 8),
                         port("i_saf_test_bit", "input", 6)]
        return pins

    def output_ports(self, register, port):
        if not self.asil_d or register not in self.protected:
            return []
        return [port(f"o_{register.name}_{field.name}_inv", "output", field.width)
                for field in register.bit if field.type == "rw"]

    def manifest(self):
        return dict(self.config, protocol=self.protocol, asynchronous=self.async_option, data_width=self.width,
                    packet="APB32_HDS" if self.protocol == "APB4" and self.width == 32 and not self.async_option
                    else "MULTI_PROTOCOL_V1", words=[dict(name=r.name, offset=r.offset, **r.safety_metadata) for r in self.protected],
                    diagnostic_offsets=[self.config["base"] + self.lanes * i for i in range(8)],
                    clock_reset_contract="SoC synchronizes supervisor controls, holds epoch constant until reset, and fences both endpoints on unilateral reset or progress fault.",
                    diagnostic_credit=0)

    def protected_state(self):
        chunks = []
        for r in self.protected:
            n = r.name
            meta = r.safety_metadata
            index = meta["ordinal"]
            write = f"w_we_{n}"
            value = f"w_{n}_value"
            mirror = f"reg_saf_{n}_inv"
            selector = 4 if self.asil_d else 3
            observe = f"w_saf_test & (w_saf_test_sel == 3'd{selector}) & (w_saf_test_word == 8'd{index})" if self.injection else "1'b0"
            mask = f"{self.width}'h{meta['writable_mask']:x}"
            hit = f"(w_saf_expected_addr == 32'h{int(r.offset, 16):08x})"
            chunks.append(f"""
  logic reg_saf_{n}_written;
  logic reg_saf_{n}_commit_fault;
  wire w_saf_commit_{n} = w_saf_guard_wr && w_saf_protected && {hit};
  always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
    if (!w_rst_n_reg) begin
      reg_saf_{n}_written <= 1'b0;
      reg_saf_{n}_commit_fault <= 1'b0;
    end else begin
      if ({write} && w_saf_commit_{n}) reg_saf_{n}_written <= 1'b1;
      if ({write} != w_saf_commit_{n}) reg_saf_{n}_commit_fault <= 1'b1;
    end
  end
  assign w_saf_written[{index}] = reg_saf_{n}_written;
""")
            if self.asil_d:
                chunks.append(f"""
  (* keep = "true" *) logic [LPARA_DATA_W-1:0] {mirror};
  always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
    if (!w_rst_n_reg) {mirror} <= ~{self.width}'h{meta['reset']:x};
    else if (w_saf_mirror_wr && {hit} && (32'(reg_addr) == 32'h{int(r.offset, 16):08x}))
      {mirror} <= w_saf_mirror_data[LPARA_DATA_W-1:0] | ~{mask};
  end
  assign w_saf_state_bad[{index}] =
      reg_saf_{n}_commit_fault ||
      ({value} != (~{mirror} ^ (({observe}) ? (LPARA_DATA_W'(1) << w_saf_test_bit) : '0)));
""")
                for field in r.bit:
                    if field.type == "rw":
                        chunks.append(f"  assign o_{n}_{field.name}_inv = {mirror}{field.field};\n")
            else:
                parity = bin(meta["reset"]).count("1") % 2
                chunks.append(f"""
  (* keep = "true" *) logic reg_saf_{n}_parity;
  always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
    if (!w_rst_n_reg) reg_saf_{n}_parity <= 1'b{parity};
    else if (w_saf_commit_{n}) reg_saf_{n}_parity <= ^(reg_wdata & {mask});
  end
  assign w_saf_state_bad[{index}] = reg_saf_{n}_commit_fault || (^{value} ^ ({observe}) ^ reg_saf_{n}_parity);
""")
        return "".join(chunks)

    def independent_decode(self):
        selection = []
        for r in self.regs:
            if r.repeat_mode == "PARAMETERIZED":
                for index in range(r.max_count):
                    addr = r.offset + index * r.offset_stride
                    enabled = f"({r.count_parameter} > 32'd{index}) && ({r.count_parameter} <= {r.max_parameter})"
                    selection.append((addr, enabled, f"w_{r.name}_value[{index}]", None, None))
            else:
                meta = r.safety_metadata if r in self.protected else None
                selection.append((int(r.offset, 16), "1'b1", f"w_{r.name}_value",
                                  meta["writable_mask"] if meta else None, None))
        info = 0x01000000 | (int(self.injection) << 18) | ((2 if self.asil_d else 1) << 16) | self.config["instance"]
        diag = {
            0: f"32'h{info:08x}",
            1: "{24'b0, w_saf_test_pending, w_saf_fatal, (&w_saf_written), w_saf_stage_valid, o_saf_cfg_valid, w_saf_armed, w_saf_recoverable, w_saf_fatal}",
            2: "{16'b0, (o_saf_cause & 8'hfb), 1'b0, 4'b0, w_saf_recoverable, 2'b0}",
            3: "o_saf_first_addr",
            4: "{5'b0, {2{w_saf_fatal}}, 9'b0, o_saf_first_seq}",
        }
        if self.asil_d:
            diag[5] = "32'b0"
        if self.injection and self.width == 32:
            diag.update({6: "32'b0", 7: "w_saf_test_status"})
        for index, value in diag.items():
            selection.append((self.config["base"] + index * self.lanes, "1'b1", value, None, index))

        lines = []
        for i, (addr, enabled, data, mask, diag_index) in enumerate(selection):
            match = f"(w_saf_expected_addr == 32'h{addr:08x}) && {enabled}"
            lines.append(f"    w_saf_select[{i}] = {match};")
            if diag_index is None:
                info = f"32'({data});"
                lines.append(f"    if (w_saf_select[{i}]) begin")
                lines.append(f"      w_saf_checked_rdata |= {info}")
                if mask is not None:
                    lines.extend(("      w_saf_protected = 1'b1;", f"      w_saf_writable_mask = 32'h{mask:08x};"))
                lines.append("    end")
            else:
                lines.append(f"    if (w_saf_select[{i}]) begin")
                lines.append("      w_saf_diagsel = 1'b1;")
                lines.append(f"      w_saf_diag_index = 3'd{diag_index};")
                lines.append("    end")
        diag_cases = "\n".join(f"      3'd{index}: w_saf_diag_rdata = 32'(LPARA_DATA_W'({value}));"
                               for index, value in diag.items())
        return f"""
  logic [{len(selection)-1}:0] w_saf_select;
  logic [31:0] w_saf_checked_rdata, w_saf_writable_mask;
  logic [31:0] w_saf_diag_rdata;
  logic w_saf_protected, w_saf_diagsel;
  logic [2:0] w_saf_diag_index;
  always_comb begin : p_com_safety_select
    w_saf_checked_rdata = '0;
    w_saf_writable_mask = '0;
    w_saf_protected = 1'b0;
    w_saf_diagsel = 1'b0;
    w_saf_diag_index = '0;
{chr(10).join(lines)}
  end
  // Status can depend on the guard. Keep it out of the admission decoder.
  always_comb begin : p_com_safety_diagnostic
    case (w_saf_diag_index)
{diag_cases}
      default: w_saf_diag_rdata = '0;
    endcase
  end
  wire [31:0] w_saf_read_view = w_saf_diagsel ? w_saf_diag_rdata : w_saf_checked_rdata;
  wire w_saf_decoded = (|w_saf_select) && ((w_saf_select & (w_saf_select - 1'b1)) == '0);
"""

    def injection_logic(self):
        if not self.injection:
            return """
  wire w_saf_test_pending = 1'b0;
  wire [5:0] w_saf_test_bit = 6'd0;
  wire [15:0] w_saf_corrupt_check = 16'b0;
  wire [31:0] w_saf_corrupt_stage = 32'b0;
  wire [31:0] w_saf_corrupt_decode = 32'b0;
  wire [15:0] w_saf_corrupt_reply = 16'b0;
  wire w_saf_hold_completion = 1'b0;
  wire w_saf_test_abort = 1'b0;
  wire w_saf_diag_test_ok = 1'b0;
"""
        control = """
  logic reg_saf_inject_dly;
  always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
    if (!w_rst_n_reg) reg_saf_inject_dly <= 1'b0;
    else reg_saf_inject_dly <= i_saf_inject;
  end
  wire w_saf_test = w_saf_test_permit && i_saf_inject && !reg_saf_inject_dly &&
                    (i_saf_test_key == 32'hc5af5a3c) && (32'(i_saf_test_word) < WORDS) &&
                    (32'(i_saf_test_bit) < LPARA_DATA_W) && (i_saf_test_sel == (ASIL_D ? 3'd4 : 3'd3));
  wire [2:0] w_saf_test_sel = i_saf_test_sel;
  wire [7:0] w_saf_test_word = i_saf_test_word;
  wire [5:0] w_saf_test_bit = i_saf_test_bit;
  wire w_saf_test_pending = 1'b0;
  wire w_saf_hold_completion = 1'b0;
  wire w_saf_test_abort = 1'b0;
  wire w_saf_diag_test_ok = 1'b0;
""" if self.width < 32 else """
  logic [4:0] reg_saf_fi_key_age;
  logic [15:0] reg_saf_fi_age;
  logic [21:0] reg_saf_fi_select;
  logic reg_saf_fi_pending, reg_saf_fi_fired, reg_saf_fi_rejected;
  wire w_saf_test_pending = reg_saf_fi_pending;
  wire [2:0] w_saf_test_sel = reg_saf_fi_select[2:0];
  wire [7:0] w_saf_test_word = reg_saf_fi_select[21:14];
  wire [5:0] w_saf_test_bit = reg_saf_fi_select[13:8];
  wire w_saf_test = w_saf_test_permit && reg_saf_fi_pending &&
      ((((w_saf_test_sel == 3'd1) || (w_saf_test_sel == 3'd7)) && w_saf_fire && !w_saf_diagsel) ||
       ((w_saf_test_sel == 3'd2) && w_saf_fire && w_saf_write && !w_saf_diagsel) ||
       (((w_saf_test_sel == 3'd3) || (w_saf_test_sel == 3'd4)) && !w_saf_fire) ||
       ((w_saf_test_sel == 3'd5) && w_saf_stage_valid) ||
       ((w_saf_test_sel == 3'd6) && w_saf_reg_progress));
  wire w_saf_hold_completion = (w_saf_test_sel == 3'd6) && reg_saf_fi_pending &&
      !w_saf_reg_progress;
  wire w_saf_test_abort = reg_saf_fi_pending && !i_saf_test_en;
  wire w_saf_fi_key = w_saf_diagsel && (w_saf_diag_index == 3'd6);
  wire w_saf_fi_ctrl = w_saf_diagsel && (w_saf_diag_index == 3'd7);
  wire w_saf_fi_target = (((reg_wdata[7:0] == 8'd1) || (reg_wdata[7:0] == 8'd7)) &&
                         (reg_wdata[13:8] < 6'd16)) ||
    ((reg_wdata[7:0] == 8'd2) && (reg_wdata[13:8] < 6'd32)) ||
    ((reg_wdata[7:0] == (ASIL_D ? 8'd4 : 8'd3)) && (32'(reg_wdata[21:14]) < WORDS) && (reg_wdata[13:8] < 6'd32)) ||
    (ASIL_D && (reg_wdata[7:0] == 8'd5) && (reg_wdata[13:8] < 6'd32)) ||
    ((reg_wdata[7:0] == 8'd6) && (reg_wdata[13:8] == 6'd0));
  wire w_saf_diag_test_ok = w_saf_test_permit && !w_saf_stage_valid && !reg_saf_fi_pending &&
     ((w_saf_fi_key && (reg_wdata == 32'hc5af5a3c)) ||
      (w_saf_fi_ctrl && (reg_saf_fi_key_age != 0) &&
       reg_wdata[31] && (reg_wdata[30:22] == 0) && w_saf_fi_target));
  wire [31:0] w_saf_test_status = {reg_saf_fi_pending, reg_saf_fi_fired, reg_saf_fi_rejected,
                                     7'b0, reg_saf_fi_select};
  always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
    if (!w_rst_n_reg) begin
      reg_saf_fi_key_age <= '0;
      reg_saf_fi_age <= '0;
      reg_saf_fi_select <= '0;
      reg_saf_fi_pending <= 1'b0;
      reg_saf_fi_fired <= 1'b0;
      reg_saf_fi_rejected <= 1'b0;
    end else begin
      if (!w_saf_test_permit) reg_saf_fi_key_age <= '0;
      else if (w_saf_guard_wr && w_saf_fi_key) reg_saf_fi_key_age <= 5'd16;
      else if (w_saf_fire && w_saf_write) reg_saf_fi_key_age <= '0;
      else if (reg_saf_fi_key_age != 0) reg_saf_fi_key_age <= reg_saf_fi_key_age - 5'd1;

      if (!w_saf_test_permit) begin
        reg_saf_fi_pending <= 1'b0;
        reg_saf_fi_age <= '0;
      end else if (w_saf_test) begin
        reg_saf_fi_pending <= 1'b0;
        reg_saf_fi_fired <= 1'b1;
      end else if ((reg_saf_fi_age >= TIMEOUT) && !(w_saf_hold_completion && w_saf_any_pending)) begin
        reg_saf_fi_pending <= 1'b0;
        reg_saf_fi_age <= '0;
      end else if (w_saf_guard_wr && w_saf_fi_ctrl) begin
        reg_saf_fi_pending <= 1'b1;
        reg_saf_fi_age <= '0;
        reg_saf_fi_select <= reg_wdata[21:0];
      end else if (reg_saf_fi_pending) reg_saf_fi_age <= reg_saf_fi_age + 16'd1;
      if (w_saf_fire && w_saf_write && (w_saf_fi_key || w_saf_fi_ctrl) && !w_saf_diag_test_ok)
        reg_saf_fi_rejected <= 1'b1;
    end
  end
"""
        control = control.replace("WORDS", str(len(self.protected))).replace("ASIL_D", f"1'b{int(self.asil_d)}")
        control = control.replace("TIMEOUT", f"16'd{self.config['access_timeout']}")
        return """
  wire w_saf_test_permit = i_saf_test_en && i_saf_inh && !w_saf_fatal && !w_saf_armed && !i_saf_kill;
""" + control + """
  wire [15:0] w_saf_corrupt_check = (w_saf_test && (w_saf_test_sel == 3'd1)) ? (16'b1 << w_saf_test_bit) : '0;
  wire [31:0] w_saf_corrupt_stage = (w_saf_test && (w_saf_test_sel == 3'd5)) ? (32'b1 << w_saf_test_bit) : '0;
  wire [31:0] w_saf_corrupt_decode = (w_saf_test && (w_saf_test_sel == 3'd2)) ? (32'b1 << w_saf_test_bit) : '0;
  wire [15:0] w_saf_corrupt_reply = (w_saf_test && (w_saf_test_sel == 3'd7)) ? (16'b1 << w_saf_test_bit) : '0;
"""

    def guard(self):
        cfg = self.config
        dual = int(self.asil_d)
        is_axi = int(self.protocol == "AXI4-Lite")
        apb_packet = "(PARA_ASYNCHRONOUS == 0)" if self.protocol == "APB4" and self.width == 32 else "1'b0"
        ahb = self.protocol == "AHB-Lite"
        policy = "(!w_saf_write || (w_saf_attr == 8'h50))" if ahb else f"((w_saf_attr[2:0] & 3'd{cfg['prot_mask']}) == 3'd{cfg['prot_value']})"
        expected_addr = "w_saf_addr & 32'hfffffffc" if ahb else "w_saf_addr"
        protected_address_ok = "(w_saf_addr == w_saf_expected_addr)" if ahb else "1'b1"
        return f"""
  wire [31:0] w_saf_expected_addr = {expected_addr};
  wire [{len(self.protected)-1}:0] w_saf_written, w_saf_state_bad;
  wire w_saf_stage_valid, w_saf_mirror_wr, w_saf_error;
  wire [31:0] w_saf_bank_rsp, w_saf_mirror_data;
  wire [51:0] w_saf_checked_reply;
  wire [51:0] w_saf_reply = w_saf_checked_reply ^ {{33'b0, w_saf_corrupt_reply, 3'b0}};
  wire [15:0] w_saf_expected_rd, w_saf_expected_wr;
  wire w_saf_guard_rd, w_saf_guard_wr;
  wire w_saf_fatal, w_saf_armed;
  wire w_saf_recoverable = o_saf_cause[2];
{self.independent_decode()}{self.injection_logic()}
  wire w_saf_decode_bad = w_saf_decoded && (((32'(reg_addr) ^ w_saf_corrupt_decode) != w_saf_expected_addr) ||
      (!w_saf_diagsel && !w_saf_write && (32'(w_rdata_nxt) != w_saf_checked_rdata)));
  wire w_saf_word_access = w_saf_protected || w_saf_diagsel;
  wire w_saf_word_policy = {protected_address_ok} && {policy} &&
       (!w_saf_write || ((&w_saf_mask[LPARA_STRB_W-1:0]) &&
        (w_saf_diagsel || ((32'(reg_wdata) & ~w_saf_writable_mask) == 0))));
  wire w_saf_diag_clear = (w_saf_diag_index == 3'd2) && ((32'(reg_wdata) & 32'hfffffff0) == 0);
  wire w_saf_diag_abort = 1'b{dual} && (w_saf_diag_index == 3'd5) && (32'(reg_wdata) == 1);
  wire w_saf_diag_writable = w_saf_diag_clear || w_saf_diag_abort || w_saf_diag_test_ok;
  wire w_saf_ok = w_saf_native_ok && (!w_saf_word_access || w_saf_word_policy) &&
                  (!w_saf_diagsel || !w_saf_write || w_saf_diag_writable);
  wire [7:0] w_saf_clear = (w_saf_diagsel && w_saf_diag_clear && w_saf_guard_wr && reg_wdata[2])
                         ? 8'h04 : 8'b0;
  assign w_wr_en = w_saf_guard_wr && !w_saf_diagsel;
  assign w_rd_en = w_saf_guard_rd && !w_saf_diagsel;
  assign o_saf_diag = |o_saf_cause;
  assign o_saf_inhibit = !o_saf_cfg_valid || i_saf_kill || !w_saf_link_rst_n || w_saf_bus_progress;
  m_csr_safety_guard #(
    .PARA_ASIL_D(1'b{dual}), .PARA_SPLIT_SEQ(1'b{is_axi}), .PARA_APB_PACKET({apb_packet}),
    .PARA_INSTANCE(16'd{cfg['instance']}), .PARA_STAGE_TIMEOUT(16'd{cfg['stage_timeout']})
  ) u_safety_guard (
    .i_clk(w_clk_reg), .i_rst_n(w_rst_n_reg), .i_fire(w_saf_fire), .i_write(w_saf_write),
    .i_addr(w_saf_addr), .i_payload(w_saf_payload), .i_bank_data(32'(reg_wdata)),
    .i_strb(w_saf_mask), .i_attr(w_saf_attr), .i_cmd(w_saf_command),
    .i_policy_ok(w_saf_ok), .i_decode_ok(w_saf_decoded && !w_saf_decode_bad), .i_protected(w_saf_protected),
    .i_read_data(w_saf_return_data), .i_all_written(&w_saf_written), .i_state_bad(|w_saf_state_bad),
    .i_diagnostic(w_saf_diagsel), .i_abort_stage(w_saf_diagsel && w_saf_diag_abort && w_saf_guard_wr),
    .i_inh(i_saf_inh), .i_kill(i_saf_kill), .i_arm(i_saf_arm && !w_saf_test_pending), .i_epoch(i_saf_epoch),
    .i_progress_fault(w_saf_reg_progress), .i_protocol_fault(w_saf_reg_proto || w_saf_test_abort ||
                                                            (w_saf_fire && w_saf_decode_bad)),
    .i_corrupt_check(w_saf_corrupt_check), .i_corrupt_stage(w_saf_corrupt_stage), .i_clear_diag(w_saf_clear),
    .o_wr(w_saf_guard_wr), .o_rd(w_saf_guard_rd), .o_mirror_wr(w_saf_mirror_wr), .o_mirror_data(w_saf_mirror_data),
    .o_error(w_saf_error), .o_response_data(w_saf_bank_rsp), .o_response(w_saf_checked_reply),
    .o_cfg_valid(o_saf_cfg_valid), .o_alarm(o_saf_alarm), .o_cause(o_saf_cause),
    .o_first_addr(o_saf_first_addr), .o_first_seq(o_saf_first_seq),
    .o_expected_rd(w_saf_expected_rd), .o_expected_wr(w_saf_expected_wr), .o_stage_valid(w_saf_stage_valid),
    .o_fatal(w_saf_fatal), .o_armed(w_saf_armed)
  );
{self.protected_state()}"""

    def reset_and_progress(self, clk, reset, outstanding, completion, bus_proto, register_proto="1'b0"):
        timeout = self.config["access_timeout"]
        sync_proto = register_proto if self.protocol == "APB4" else f"w_saf_bus_proto || {register_proto}"
        return f"""
  // Joint assertion flushes transport state. Each clock domain releases locally.
  wire w_saf_link_rst_n = {reset} && ((PARA_ASYNCHRONOUS == 0) || i_rst_n_reg);
  wire w_saf_bus_rst_n;
  m_csr_sync #(.PARA_LEVELS(2)) u_safety_bus_reset (
    .i_clk_dst({clk}), .i_rst_n_dst(w_saf_link_rst_n), .i_d(1'b1), .o_q(w_saf_bus_rst_n));
  if (PARA_ASYNCHRONOUS == 1) begin : g_saf_reg_reset
    m_csr_sync #(.PARA_LEVELS(2)) u_safety_reg_reset (
      .i_clk_dst(i_clk_reg), .i_rst_n_dst(w_saf_link_rst_n), .i_d(1'b1), .o_q(w_rst_n_reg));
  end else begin : g_saf_same_reset
    assign w_rst_n_reg = w_saf_bus_rst_n;
  end

  logic [15:0] reg_saf_bus_age;
  logic reg_saf_bus_fault;
  wire w_saf_bus_pending = {outstanding};
  wire w_saf_any_pending;
  wire w_saf_bus_proto = {bus_proto};
  wire w_saf_bus_progress = reg_saf_bus_fault ||
      (w_saf_bus_pending && (reg_saf_bus_age >= 16'd{timeout - 1}));
  wire w_saf_reg_progress, w_saf_reg_proto;
  always_ff @(posedge {clk} or negedge w_saf_bus_rst_n) begin
    if (!w_saf_bus_rst_n) begin
      reg_saf_bus_age <= '0;
      reg_saf_bus_fault <= 1'b0;
    end else begin
      if (w_saf_bus_progress || w_saf_bus_proto) reg_saf_bus_fault <= 1'b1;
      if (!w_saf_bus_pending || ({completion})) reg_saf_bus_age <= '0;
      else if (reg_saf_bus_age != 16'hffff) reg_saf_bus_age <= reg_saf_bus_age + 16'd1;
    end
  end
  if (PARA_ASYNCHRONOUS == 1) begin : g_saf_fault_cdc
    m_csr_sync #(.PARA_LEVELS(2)) u_safety_fault_sync (
      .i_clk_dst(w_clk_reg), .i_rst_n_dst(w_rst_n_reg), .i_d(reg_saf_bus_fault), .o_q(w_saf_reg_progress));
    m_csr_sync #(.PARA_LEVELS(2)) u_safety_pending_sync (
      .i_clk_dst(w_clk_reg), .i_rst_n_dst(w_rst_n_reg), .i_d(w_saf_bus_pending), .o_q(w_saf_any_pending));
    assign w_saf_reg_proto = {register_proto};
  end else begin : g_saf_fault_local
    assign w_saf_reg_progress = w_saf_bus_progress;
    assign w_saf_any_pending = w_saf_bus_pending;
    assign w_saf_reg_proto = {sync_proto};
  end
"""

    @staticmethod
    def reply_ports(prefix, signal, valid):
        return f"""
  assign {prefix}_vld = ({valid}) && {signal}[51];
  assign {{{prefix}_seq, {prefix}_epoch, {prefix}_crc, {prefix}_take, {prefix}_kind}} = {signal}[50:0];
"""


    def apb(self):
        reset_progress = self.reset_and_progress("i_clk_apb", "i_rst_n_apb", "(reg_saf_apb_state != SAF_APB_IDLE)",
                                                  "o_apb_pready", "w_saf_apb_protocol_fault", "w_saf_apb_live_fault")
        meta = command("i_saf_req")
        return f"""
  localparam logic [1:0] SAF_APB_IDLE = 2'd0, SAF_APB_EVAL = 2'd1, SAF_APB_REPLY = 2'd2;
  logic [1:0] reg_saf_apb_state;
  logic reg_saf_apb_write, reg_saf_apb_req;
  logic [2:0] reg_saf_apb_prot;
  logic [51:0] reg_saf_apb_cmd;
  wire w_saf_apb_ack, w_saf_fire;
  wire [51:0] w_saf_apb_reply;
  wire [31:0] w_saf_apb_rdata;
  wire w_saf_apb_error;
  wire w_saf_apb_setup = i_apb_psel && !i_apb_penable;
  wire w_saf_apb_access = i_apb_psel && i_apb_penable;
  wire w_saf_apb_context_same = (i_apb_paddr == reg_addr) && (i_apb_pwrite == reg_saf_apb_write) &&
      (i_apb_pprot == reg_saf_apb_prot) && (i_apb_pstrb == reg_wstrb) &&
      (!i_apb_pwrite || (i_apb_pwdata == reg_wdata)) && ({meta} == reg_saf_apb_cmd);
  wire w_saf_apb_protocol_fault = (reg_saf_apb_state != SAF_APB_IDLE) &&
      (!w_saf_apb_access || !w_saf_apb_context_same);
  wire w_saf_apb_live_fault = (reg_saf_apb_state == SAF_APB_REPLY) &&
      w_saf_apb_access && !w_saf_apb_context_same;
  wire w_saf_apb_timed_out = w_saf_bus_progress && (reg_saf_apb_state != SAF_APB_IDLE);
{reset_progress}
  always_ff @(posedge i_clk_apb or negedge w_saf_bus_rst_n) begin
    if (!w_saf_bus_rst_n) begin
      reg_saf_apb_state <= SAF_APB_IDLE;
      reg_saf_apb_req <= 1'b0;
      reg_addr <= '0;
      reg_wdata <= '0;
      reg_wstrb <= '0;
      reg_saf_apb_write <= 1'b0;
      reg_saf_apb_prot <= '0;
      reg_saf_apb_cmd <= '0;
    end else begin
      case (reg_saf_apb_state)
        SAF_APB_IDLE: if (w_saf_apb_setup) begin
          reg_addr <= i_apb_paddr;
          reg_wdata <= i_apb_pwdata;
          reg_wstrb <= i_apb_pstrb;
          reg_saf_apb_write <= i_apb_pwrite;
          reg_saf_apb_prot <= i_apb_pprot;
          reg_saf_apb_cmd <= {meta};
          reg_saf_apb_state <= SAF_APB_EVAL;
        end
        SAF_APB_EVAL: begin
          if (o_apb_pready) begin
            reg_saf_apb_state <= SAF_APB_IDLE;
          end else if (w_saf_apb_access && !w_saf_apb_ack) begin
            reg_saf_apb_req <= (PARA_ASYNCHRONOUS == 1) && w_saf_apb_context_same;
            reg_saf_apb_state <= SAF_APB_REPLY;
          end else if (!w_saf_apb_access) reg_saf_apb_state <= SAF_APB_IDLE;
        end
        SAF_APB_REPLY: if (o_apb_pready || (!w_saf_apb_access && (w_saf_apb_ack || w_saf_apb_timed_out))) begin
          reg_saf_apb_req <= 1'b0;
          reg_saf_apb_state <= SAF_APB_IDLE;
        end
        default: begin
          reg_saf_apb_req <= 1'b0;
          reg_saf_apb_state <= SAF_APB_IDLE;
        end
      endcase
    end
  end

  if (PARA_ASYNCHRONOUS == 1) begin : g_safety_apb_mailbox
    wire w_req_reg;
    logic reg_ack, reg_error;
    logic [51:0] reg_receipt;
    logic [31:0] reg_response_data;
    m_csr_sync #(.PARA_LEVELS(2)) u_request (
      .i_clk_dst(w_clk_reg), .i_rst_n_dst(w_rst_n_reg), .i_d(reg_saf_apb_req), .o_q(w_req_reg));
    m_csr_sync #(.PARA_LEVELS(2)) u_ack (
      .i_clk_dst(i_clk_apb), .i_rst_n_dst(w_saf_bus_rst_n), .i_d(reg_ack), .o_q(w_saf_apb_ack));
    assign w_saf_fire = w_req_reg && !reg_ack && w_rst_n_reg && !w_saf_hold_completion;
    always_ff @(posedge w_clk_reg or negedge w_rst_n_reg) begin
      if (!w_rst_n_reg) begin
        reg_ack <= 1'b0;
        reg_error <= 1'b0;
        reg_receipt <= '0;
        reg_response_data <= '0;
      end else if (!w_req_reg) reg_ack <= 1'b0;
      else if (w_saf_fire) begin
        reg_ack <= 1'b1;
        reg_error <= w_saf_error;
        reg_receipt <= w_saf_reply;
        reg_response_data <= w_saf_bank_rsp;
      end
    end
    assign w_saf_apb_error = reg_error;
    assign w_saf_apb_reply = reg_receipt;
    assign w_saf_apb_rdata = reg_response_data;
  end else begin : g_safety_apb_sync
    assign w_saf_apb_ack = 1'b0;
    assign w_saf_fire = o_apb_pready;
    assign w_saf_apb_error = w_saf_error;
    assign w_saf_apb_reply = w_saf_reply;
    assign w_saf_apb_rdata = w_saf_bank_rsp;
  end
  // Async request and receipt bundles stay stable until the opposite-side acknowledge.
  assign o_apb_pready = w_saf_bus_rst_n && w_saf_apb_access &&
      (((reg_saf_apb_state == SAF_APB_REPLY) && ((PARA_ASYNCHRONOUS == 1) || !w_saf_hold_completion) &&
        ((PARA_ASYNCHRONOUS == 0) || w_saf_apb_ack)) ||
       w_saf_apb_timed_out);
  assign o_apb_pslverr = o_apb_pready && (w_saf_apb_error || !w_saf_apb_context_same ||
                         w_saf_apb_timed_out);
  assign o_apb_prdata = (o_apb_pready && !o_apb_pslverr) ? LPARA_DATA_W'(w_saf_apb_rdata) : '0;
{self.reply_ports("o_saf_rsp", "w_saf_apb_reply", "o_apb_pready && w_saf_apb_context_same && !w_saf_apb_timed_out && (reg_saf_apb_state == SAF_APB_REPLY)")}
  wire w_saf_write = reg_saf_apb_write;
  wire [31:0] w_saf_addr = 32'(reg_addr);
  wire [31:0] w_saf_payload = w_saf_write ? 32'(reg_wdata) : 32'b0;
  wire [3:0] w_saf_mask = 4'(reg_wstrb);
  wire [7:0] w_saf_attr = {{5'b0, reg_saf_apb_prot}};
  wire [51:0] w_saf_command = reg_saf_apb_cmd;
  wire w_saf_native_ok = ((w_saf_addr & 32'd{self.lanes - 1}) == 0) &&
      (w_saf_write || (w_saf_mask == 0)) &&
      (!i_protect_en || !w_saf_attr[1] || w_saf_protected || w_saf_diagsel) &&
      (!i_slverr_en || !w_saf_write || (&reg_wstrb) || w_saf_protected || w_saf_diagsel);
  wire [31:0] w_saf_return_data = w_saf_read_view;
  for (genvar lane = 0; lane < LPARA_STRB_W; lane++) begin : g_safety_apb_mask
    assign w_wmask[lane*8 +: 8] = {{8{{reg_wstrb[lane]}}}};
  end
"""

    def axil(self, text):
        text = re.sub(r"\bi_rst_n_axi\b", "w_saf_bus_rst_n", text)
        for stem, width in (("axi_rd_cmd", 55), ("axi_wr_cmd", 55),
                            ("axi_rd_rsp", 52), ("axi_wr_rsp", 52)):
            text = extend_fifo(text, "u_" + stem + "_fifo", stem, width, self.asil_d)
        start = text.index("  assign w_issue_resp =")
        end = text.index("  assign w_rd_rsp_w_valid", start)
        text = text[:start] + "  assign w_issue_resp = w_saf_error ? 2'(LPARA_AXI_RESP_SLVERR) : 2'(LPARA_AXI_RESP_OKAY);\n" + text[end:]
        text = text.replace("(w_rd_en ? w_rdata_nxt : '0)", "w_saf_bank_rsp")
        text = text.replace("if (w_rd_cmd_r_valid &", "if (~w_saf_hold_completion & w_rd_cmd_r_valid &")
        text = text.replace("if (w_wr_cmd_r_valid &", "if (~w_saf_hold_completion & w_wr_cmd_r_valid &")
        # Set READY low throughout joint reset recovery.
        text = re.sub(r"(assign o_axi_(?:aw|w|ar)ready = )", r"\1w_saf_bus_rst_n & ", text)
        progress = self.reset_and_progress("i_clk_axi", "i_rst_n_axi",
            "(reg_rd_count != 0) || (reg_wr_count != 0)", "w_r_hs || w_b_hs",
            "w_saf_axi_ledger_bad || w_saf_fifo_bus_fault", "w_saf_fifo_reg_fault")
        checks = fifo_fault_paths(("axi_rd_cmd", "axi_wr_cmd", "axi_rd_rsp", "axi_wr_rsp"))
        return text + checks + progress + f"""
  logic [51:0] reg_saf_aw_cmd, reg_saf_w_cmd;
  logic [2:0] reg_saf_aw_prot;
  logic [15:0] reg_saf_half_age, reg_saf_read_age, reg_saf_write_age;
  wire [54:0] w_saf_axi_rd_cmd_r, w_saf_axi_wr_cmd_r;
  wire [54:0] w_saf_axi_rd_cmd_w = {{i_axi_arprot, {command("i_saf_ar")}}};
  wire w_saf_pair_bad = !reg_saf_w_cmd[51] || (reg_saf_aw_cmd[50:17] != reg_saf_w_cmd[50:17]);
  wire [54:0] w_saf_axi_wr_cmd_w = {{reg_saf_aw_prot, reg_saf_aw_cmd[51:1], w_saf_pair_bad}};
  wire [51:0] w_saf_axi_rd_rsp_w = w_saf_reply;
  wire [51:0] w_saf_axi_wr_rsp_w = w_saf_reply;
  wire [51:0] w_saf_axi_rd_rsp_r, w_saf_axi_wr_rsp_r;
  wire w_saf_axi_ledger_bad = (32'(reg_rd_count) > LPARA_AXI_RD_LIMIT) ||
      (32'(reg_wr_count) > LPARA_AXI_WR_LIMIT) ||
      ((reg_aw_pending || reg_w_pending) && (reg_wr_count == 0)) ||
      ((reg_aw_pending ^ reg_w_pending) && (reg_saf_half_age >= 16'd{self.config["access_timeout"] - 1})) ||
      ((reg_rd_count != 0) && (reg_saf_read_age >= 16'd{self.config["access_timeout"] - 1})) ||
      ((reg_wr_count != 0) && (reg_saf_write_age >= 16'd{self.config["access_timeout"] - 1}));
  always_ff @(posedge i_clk_axi or negedge w_saf_bus_rst_n) begin
    if (!w_saf_bus_rst_n) begin
      reg_saf_aw_cmd <= '0;
      reg_saf_w_cmd <= '0;
      reg_saf_aw_prot <= '0;
      reg_saf_half_age <= '0;
      reg_saf_read_age <= '0;
      reg_saf_write_age <= '0;
    end else begin
      if (w_aw_hs) begin
        reg_saf_aw_cmd <= {command("i_saf_aw")};
        reg_saf_aw_prot <= i_axi_awprot;
      end
      if (w_w_hs) reg_saf_w_cmd <= {command("i_saf_w").replace("i_saf_w_crc", "16'b0")};
      if (!(reg_aw_pending ^ reg_w_pending)) reg_saf_half_age <= '0;
      else if (reg_saf_half_age != 16'hffff) reg_saf_half_age <= reg_saf_half_age + 16'd1;
      if ((reg_rd_count == 0) || w_r_hs) reg_saf_read_age <= '0;
      else if (reg_saf_read_age != 16'hffff) reg_saf_read_age <= reg_saf_read_age + 16'd1;
      if ((reg_wr_count == 0) || w_b_hs) reg_saf_write_age <= '0;
      else if (reg_saf_write_age != 16'hffff) reg_saf_write_age <= reg_saf_write_age + 16'd1;
    end
  end
  wire [54:0] w_saf_axi_issue_cmd = w_issue_write ? w_saf_axi_wr_cmd_r : w_saf_axi_rd_cmd_r;
  wire w_saf_fire = (w_issue_read || w_issue_write) && w_rst_n_reg;
  wire w_saf_write = w_issue_write;
  wire [31:0] w_saf_addr = 32'(w_issue_addr);
  wire [31:0] w_saf_payload = w_issue_write ? w_issue_wdata : 32'b0;
  wire [3:0] w_saf_mask = w_issue_write ? w_issue_wstrb : 4'b0;
  wire [7:0] w_saf_attr = {{5'b0, w_saf_axi_issue_cmd[54:52]}};
  wire [51:0] w_saf_command = w_saf_axi_issue_cmd[51:0];
  wire w_saf_native_ok = (w_issue_addr[1:0] == 0) &&
      (!w_issue_write || (PARA_WRITE_STROBE_MODE == 0) || (&w_issue_wstrb));
  wire [31:0] w_saf_return_data = w_saf_read_view;
{self.reply_ports("o_saf_b", "w_saf_axi_wr_rsp_r", "o_axi_bvalid")}
{self.reply_ports("o_saf_r", "w_saf_axi_rd_rsp_r", "o_axi_rvalid")}
"""

    def ahb(self, text):
        text = re.sub(r"\bi_rst_n_ahb\b", "w_saf_bus_rst_n", text)
        text = extend_fifo(text, "u_ahb_cmd_fifo", "ahb_cmd", 93, self.asil_d)
        text = extend_fifo(text, "u_ahb_rsp_fifo", "ahb_rsp", 52, self.asil_d)
        text = text.replace(" & ~w_ahb_bad_access;", ";")
        text = text.replace("if (w_ahb_bad_access)\n            reg_ahb_state <= LPARA_AHB_ERROR_1;\n          else if (w_ahb_cmd_w_ready)",
                            "if (w_ahb_cmd_w_ready)")
        text = re.sub(r"(reg_ahb_hsize <= i_ahb_hsize;)", r"\1" + "\n            reg_saf_ahb_cmd <= @SAF_AHB_CMD@;\n            reg_saf_ahb_ctx <= {i_ahb_hsize, i_ahb_htrans, i_ahb_hburst};", text)
        text = text.replace("@SAF_AHB_CMD@", command("i_saf_req"))
        text = text.replace("reg_ahb_hsize <= '0;", "reg_ahb_hsize <= '0;\n      reg_saf_ahb_cmd <= '0;\n      reg_saf_ahb_ctx <= '0;")
        start = text.index("  assign o_ahb_hrdata =")
        end = text.index("  // Register-clock execution", start)
        text = text[:start] + (
            "  assign o_ahb_hrdata = ((reg_ahb_state == LPARA_AHB_WAIT) && w_ahb_rsp_r_valid && !o_ahb_hresp)"
            " ? w_ahb_rsp_r_data[31:0] : 32'b0;\n\n"
        ) + text[end:]
        start = text.index("  assign w_rd_en =")
        end = text.index("  assign w_ahb_rsp_w_valid", start)
        text = text[:start] + (
            "  assign w_ahb_issue_resp = w_saf_error ? 2'(LPARA_AHB_RESP_ERROR) : 2'(LPARA_AHB_RESP_OKAY);\n"
        ) + text[end:]
        text = text.replace("(w_rd_en ? w_rdata_nxt : '0)", "w_saf_bank_rsp")
        text = text.replace("w_ahb_cmd_r_valid & w_ahb_rsp_w_ready;",
                            "w_ahb_cmd_r_valid & w_ahb_rsp_w_ready & ~w_saf_hold_completion;")
        progress = self.reset_and_progress("i_clk_ahb", "i_rst_n_ahb", "reg_ahb_state != LPARA_AHB_IDLE",
            "o_ahb_hreadyout", "w_saf_ahb_bad_state || w_saf_fifo_bus_fault", "w_saf_fifo_reg_fault")
        checks = fifo_fault_paths(("ahb_cmd", "ahb_rsp"))
        return text + checks + progress + f"""
  logic [51:0] reg_saf_ahb_cmd, reg_saf_ahb_error_reply;
  logic [7:0] reg_saf_ahb_ctx;
  wire [92:0] w_saf_ahb_cmd_r;
  wire w_saf_beat_bad = reg_ahb_hwrite && (!i_saf_data_vld ||
      (reg_saf_ahb_cmd[50:17] != {{i_saf_data_phase, i_saf_data_seq, i_saf_data_epoch}}));
  wire [92:0] w_saf_ahb_cmd_w = {{reg_saf_ahb_cmd[51:1], w_saf_beat_bad, reg_saf_ahb_ctx,
                  w_ahb_bad_access, (reg_ahb_hwrite ? i_ahb_hwdata : 32'b0)}};
  wire [51:0] w_saf_ahb_rsp_w = w_saf_reply;
  wire [51:0] w_saf_ahb_rsp_r;
  wire w_saf_ahb_bad_state = (reg_ahb_state != LPARA_AHB_IDLE) &&
      (reg_ahb_state != LPARA_AHB_DATA) && (reg_ahb_state != LPARA_AHB_WAIT) &&
      (reg_ahb_state != LPARA_AHB_ERROR_1) && (reg_ahb_state != LPARA_AHB_ERROR_2);
  always_ff @(posedge i_clk_ahb or negedge w_saf_bus_rst_n) begin
    if (!w_saf_bus_rst_n) reg_saf_ahb_error_reply <= '0;
    else if ((reg_ahb_state == LPARA_AHB_WAIT) && w_ahb_rsp_r_valid && o_ahb_hresp)
      reg_saf_ahb_error_reply <= w_saf_ahb_rsp_r;
  end
  wire [51:0] w_saf_ahb_visible_rsp = (reg_ahb_state == LPARA_AHB_ERROR_2)
      ? reg_saf_ahb_error_reply : w_saf_ahb_rsp_r;
{self.reply_ports("o_saf_rsp", "w_saf_ahb_visible_rsp", "o_ahb_hreadyout && ((reg_ahb_state == LPARA_AHB_WAIT) || (reg_ahb_state == LPARA_AHB_ERROR_2))")}
  wire w_saf_fire = w_ahb_issue && w_rst_n_reg;
  wire w_saf_write = w_ahb_issue_write;
  wire [31:0] w_saf_addr = 32'(w_ahb_cmd_r_data[LPARA_ADDR_W-1:0]);
  wire [31:0] w_saf_payload = w_saf_ahb_cmd_r[31:0];
  wire [3:0] w_saf_mask = w_saf_write ? reg_wstrb : 4'b0;
  wire [7:0] w_saf_attr = w_saf_ahb_cmd_r[40:33];
  wire [51:0] w_saf_command = w_saf_ahb_cmd_r[92:41];
  wire [3:0] w_saf_ahb_lanes = (w_saf_attr[7:5] == 3'd2) ? 4'hf :
      (w_saf_attr[7:5] == 3'd1) ? (4'h3 << {{w_saf_addr[1], 1'b0}}) : (4'h1 << w_saf_addr[1:0]);
  wire [3:0] w_saf_expected_lanes = (PARA_AHB_ENDIAN == 0) ? w_saf_ahb_lanes :
      {{w_saf_ahb_lanes[0], w_saf_ahb_lanes[1], w_saf_ahb_lanes[2], w_saf_ahb_lanes[3]}};
  wire [31:0] w_saf_ahb_expected_data = (PARA_AHB_ENDIAN == LPARA_AHB_ENDIAN_BE8)
      ? {{w_saf_payload[7:0], w_saf_payload[15:8], w_saf_payload[23:16], w_saf_payload[31:24]}} : w_saf_payload;
  wire w_saf_native_ok = !w_saf_ahb_cmd_r[32] && (w_saf_attr[7:5] <= 3'd2) &&
      ((w_saf_attr[7:5] != 3'd2) || (w_saf_addr[1:0] == 0)) &&
      ((w_saf_attr[7:5] != 3'd1) || (w_saf_addr[0] == 0)) &&
      (!w_saf_write || ((reg_wstrb == w_saf_expected_lanes) && (reg_wdata == w_saf_ahb_expected_data)));
  wire [31:0] w_saf_return_data = (PARA_AHB_ENDIAN == LPARA_AHB_ENDIAN_BE8)
      ? {{w_saf_read_view[7:0], w_saf_read_view[15:8], w_saf_read_view[23:16], w_saf_read_view[31:24]}}
      : w_saf_read_view;
"""



def add_fifo_checks(rtl, asynchronous):
    """Extend only the emitted safety FIFO with occupancy and pointer monitors."""
    rtl, count = re.subn(r"(\bo_r_data)\s*\n\);",
                         r"\1,\n  output wire o_saf_fault_wr,\n  output wire o_saf_fault_rd\n);", rtl, count=1)
    if count != 1:
        raise ValueError("Missing FIFO output port for safety monitoring")
    rtl = rtl.replace("module m_csr_", "module m_csr_safe_", 1)
    safety_parameters = "  parameter bit PARA_SAFETY_D = 1'b0,\n"
    if not asynchronous:
        safety_parameters += "  parameter bit PARA_SAFETY_RESPONSE = 1'b0,\n"
    rtl = rtl.replace("  parameter logic [31:0] PARA_DATA_W",
                      safety_parameters + "  parameter logic [31:0] PARA_DATA_W", 1)
    if asynchronous:
        shadow = """
  wire w_saf_wr_independent, w_saf_rd_independent;
  if (PARA_SAFETY_D) begin : g_saf_shadow
  (* keep = "true" *) logic [LPARA_PTR_W-1:0] reg_saf_wr_inv, reg_saf_rd_inv;
  wire [LPARA_PTR_W-1:0] w_saf_wr_shadow_distance = ~reg_saf_wr_inv - reg_rd_bin_wr_sync;
  wire w_saf_shadow_empty = (~reg_saf_rd_inv == reg_wr_bin_rd_sync);
  wire w_saf_shadow_full = (w_saf_wr_shadow_distance >= LPARA_PTR_W'(PARA_DEPTH));
  always_ff @(posedge i_clk_wr or negedge i_rst_n_wr) begin
    if (!i_rst_n_wr) reg_saf_wr_inv <= '1;
    else if (i_w_valid && !w_saf_shadow_full) reg_saf_wr_inv <= reg_saf_wr_inv - 1'b1;
  end
  always_ff @(posedge i_clk_rd or negedge i_rst_n_rd) begin
    if (!i_rst_n_rd) reg_saf_rd_inv <= '1;
    else if (i_r_ready && !w_saf_shadow_empty) reg_saf_rd_inv <= reg_saf_rd_inv - 1'b1;
  end
  assign w_saf_wr_independent = (reg_wr_bin != ~reg_saf_wr_inv) || (o_w_ready == w_saf_shadow_full);
  assign w_saf_rd_independent = (reg_rd_bin != ~reg_saf_rd_inv) || (o_r_valid == w_saf_shadow_empty);
  end else begin : g_saf_no_shadow
    assign w_saf_wr_independent = 1'b0;
    assign w_saf_rd_independent = 1'b0;
  end
"""
        monitor = f"""
{shadow}
  wire [LPARA_PTR_W-1:0] w_saf_wr_used = reg_wr_bin - reg_rd_bin_wr_sync;
  wire [LPARA_PTR_W-1:0] w_saf_rd_used = reg_wr_bin_rd_sync - reg_rd_bin;
  wire w_saf_wr_error = (reg_wr_gray != ((reg_wr_bin >> 1) ^ reg_wr_bin)) ||
      (w_saf_wr_used > LPARA_PTR_W'(PARA_DEPTH)) ||
      (o_w_ready != (w_saf_wr_used < LPARA_PTR_W'(PARA_DEPTH))) || w_saf_wr_independent;
  wire w_saf_rd_error = (reg_rd_gray != ((reg_rd_bin >> 1) ^ reg_rd_bin)) ||
      (w_saf_rd_used > LPARA_PTR_W'(PARA_DEPTH)) ||
      (o_r_valid != (w_saf_rd_used != '0)) || w_saf_rd_independent;
  logic reg_saf_wr_fault, reg_saf_rd_fault;
  always_ff @(posedge i_clk_wr or negedge i_rst_n_wr) begin
    if (!i_rst_n_wr) reg_saf_wr_fault <= 1'b0;
    else if (w_saf_wr_error) reg_saf_wr_fault <= 1'b1;
  end
  always_ff @(posedge i_clk_rd or negedge i_rst_n_rd) begin
    if (!i_rst_n_rd) reg_saf_rd_fault <= 1'b0;
    else if (w_saf_rd_error) reg_saf_rd_fault <= 1'b1;
  end
  assign o_saf_fault_wr = i_rst_n_wr && (w_saf_wr_error || reg_saf_wr_fault);
  assign o_saf_fault_rd = i_rst_n_rd && (w_saf_rd_error || reg_saf_rd_fault);
"""
    else:
        rtl = rtl.replace("  assign o_r_valid = (reg_count != '0);",
                          "  wire [LPARA_CNT_W-1:0] w_saf_flow_count;\n"
                          "  assign o_r_valid = (w_saf_flow_count != '0);", 1)
        rtl = rtl.replace("  assign o_w_ready = (reg_count <",
                          "  assign o_w_ready = (w_saf_flow_count <", 1)
        shadow = """
  wire w_saf_independent;
  if (PARA_SAFETY_D) begin : g_saf_shadow
  (* keep = "true" *) logic [LPARA_PTR_W-1:0] reg_saf_wr_inv, reg_saf_rd_inv;
  (* keep = "true" *) logic [LPARA_CNT_W-1:0] reg_saf_count_inv;
  wire [LPARA_CNT_W-1:0] w_saf_ref_count = ~reg_saf_count_inv;
  wire w_saf_ref_valid = (w_saf_ref_count != '0);
  wire w_saf_ref_pop = w_saf_ref_valid && i_r_ready;
  wire w_saf_ref_ready = (w_saf_ref_count < LPARA_CNT_W'(PARA_DEPTH)) || w_saf_ref_pop;
  wire w_saf_ref_push = w_saf_ref_ready && i_w_valid;
  always_ff @(posedge i_clk or negedge i_rst_n) begin
    if (!i_rst_n) begin
      reg_saf_wr_inv <= '1;
      reg_saf_rd_inv <= '1;
      reg_saf_count_inv <= '1;
    end else begin
      if (w_saf_ref_push) reg_saf_wr_inv <= reg_saf_wr_inv - 1'b1;
      if (w_saf_ref_pop) reg_saf_rd_inv <= reg_saf_rd_inv - 1'b1;
      case ({w_saf_ref_push, w_saf_ref_pop})
        2'b10: reg_saf_count_inv <= reg_saf_count_inv - 1'b1;
        2'b01: reg_saf_count_inv <= reg_saf_count_inv + 1'b1;
        default: ;
      endcase
    end
  end
  assign w_saf_independent = (reg_wr_ptr != ~reg_saf_wr_inv) || (reg_rd_ptr != ~reg_saf_rd_inv) ||
      (reg_count != w_saf_ref_count) || (o_w_ready != w_saf_ref_ready) || (o_r_valid != w_saf_ref_valid);
  assign w_saf_flow_count = reg_count;
  end else if (PARA_SAFETY_RESPONSE) begin : g_saf_response_phase
    (* keep = "true" *) logic reg_saf_wrap_phase, reg_saf_wrap_phase_inv;
    wire w_saf_wr_wrap = w_wr_hs && (reg_wr_ptr == LPARA_PTR_W'(PARA_DEPTH - 32'd1));
    wire w_saf_rd_wrap = w_rd_hs && (reg_rd_ptr == LPARA_PTR_W'(PARA_DEPTH - 32'd1));
    wire w_saf_phase_bad = (reg_saf_wrap_phase == reg_saf_wrap_phase_inv);
    wire w_saf_full = (reg_count == LPARA_CNT_W'(PARA_DEPTH));
    wire w_saf_alias_boundary = (reg_wr_ptr == reg_rd_ptr) && ((reg_count == '0) || w_saf_full);

    // Equal pointers alias empty and full. The relative wrap phase distinguishes them.
    always_ff @(posedge i_clk or negedge i_rst_n) begin
      if (!i_rst_n) begin
        reg_saf_wrap_phase <= 1'b0;
        reg_saf_wrap_phase_inv <= 1'b1;
      end else if (w_saf_wr_wrap ^ w_saf_rd_wrap) begin
        reg_saf_wrap_phase <= ~reg_saf_wrap_phase;
        reg_saf_wrap_phase_inv <= ~reg_saf_wrap_phase_inv;
      end
    end

    assign w_saf_independent = w_saf_phase_bad || (w_saf_alias_boundary &&
        (reg_saf_wrap_phase != w_saf_full));
    // A healthy phase code preserves the original handshake for a count alias in either direction.
    assign w_saf_flow_count = (w_saf_alias_boundary && !w_saf_phase_bad)
        ? (reg_saf_wrap_phase ? LPARA_CNT_W'(PARA_DEPTH) : '0) : reg_count;
  end else begin : g_saf_no_shadow
    assign w_saf_independent = 1'b0;
    assign w_saf_flow_count = reg_count;
  end
"""
        monitor = f"""
{shadow}
  wire [LPARA_PTR_W-1:0] w_saf_distance = reg_wr_ptr - reg_rd_ptr;
  wire w_saf_fifo_error = (reg_count > LPARA_CNT_W'(PARA_DEPTH)) ||
      (w_saf_distance != LPARA_PTR_W'(reg_count)) || w_saf_independent;
  logic reg_saf_fifo_fault;
  always_ff @(posedge i_clk or negedge i_rst_n) begin
    if (!i_rst_n) reg_saf_fifo_fault <= 1'b0;
    else if (w_saf_fifo_error) reg_saf_fifo_fault <= 1'b1;
  end
  assign o_saf_fault_wr = i_rst_n && (w_saf_fifo_error || reg_saf_fifo_fault);
  assign o_saf_fault_rd = o_saf_fault_wr;
"""
    return rtl.replace("endmodule", monitor + "endmodule", 1)

