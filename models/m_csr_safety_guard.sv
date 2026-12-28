/* Shared safety transaction guard for safety-enabled CSR generator builds. */
`timescale 1ns/1ps
module m_csr_safety_guard #(
  parameter bit PARA_ASIL_D = 1'b0,
  parameter bit PARA_SPLIT_SEQ = 1'b0,
  parameter bit PARA_APB_PACKET = 1'b0,
  parameter logic [15:0] PARA_INSTANCE = 16'd1,
  parameter logic [15:0] PARA_STAGE_TIMEOUT = 16'd32
) (
  input  wire         i_clk,
  input  wire         i_rst_n,
  input  wire         i_fire,
  input  wire         i_write,
  input  wire  [31:0] i_addr,
  input  wire  [31:0] i_payload,
  input  wire  [31:0] i_bank_data,
  input  wire   [3:0] i_strb,
  input  wire   [7:0] i_attr,
  input  wire  [51:0] i_cmd,
  input  wire         i_policy_ok,
  input  wire         i_decode_ok,
  input  wire         i_protected,
  input  wire         i_diagnostic,
  input  wire         i_abort_stage,
  input  wire  [31:0] i_read_data,
  input  wire         i_all_written,
  input  wire         i_state_bad,
  input  wire         i_inh,
  input  wire         i_kill,
  input  wire         i_arm,
  input  wire  [15:0] i_epoch,
  input  wire         i_progress_fault,
  input  wire         i_protocol_fault,
  input  wire  [15:0] i_corrupt_check,
  input  wire  [31:0] i_corrupt_stage,
  input  wire   [7:0] i_clear_diag,
  output wire         o_wr,
  output wire         o_rd,
  output wire         o_mirror_wr,
  output wire  [31:0] o_mirror_data,
  output wire         o_error,
  output wire  [31:0] o_response_data,
  output wire  [51:0] o_response,
  output wire         o_cfg_valid,
  output wire   [1:0] o_alarm,
  output wire         o_fatal,
  output wire         o_armed,
  output wire   [7:0] o_cause,
  output wire  [31:0] o_first_addr,
  output wire  [15:0] o_first_seq,
  output wire  [15:0] o_expected_rd,
  output wire  [15:0] o_expected_wr,
  output wire         o_stage_valid
);
  localparam logic [1:0] NORMAL = 2'b00, BEGIN_UPDATE = 2'b01, CONFIRM = 2'b10;
  localparam logic [1:0] COMPLETE = 2'b00, STAGED = 2'b01, COMMITTED = 2'b10, REJECT = 2'b11;

  logic [15:0] reg_expected_rd, reg_expected_wr;
  logic reg_armed, reg_fatal;
  (* keep = "true" *) logic reg_fatal_inv;
  logic reg_epoch_latched;
  logic [15:0] reg_epoch;
  logic [7:0] reg_cause;
  logic [31:0] reg_first_addr;
  logic [15:0] reg_first_seq;
  wire [15:0] w_seq = i_cmd[48:33];
  wire [15:0] w_epoch = i_cmd[32:17];
  wire [1:0] w_phase = i_cmd[50:49];
  wire [15:0] w_expected = (PARA_SPLIT_SEQ && i_write) ? reg_expected_wr : reg_expected_rd;

  function automatic logic [15:0] crc16(input logic [143:0] packet, input integer bits);
    logic [15:0] crc;
    begin
      crc = 16'hffff;
      for (integer index = 143; index >= 0; index = index - 1) begin
        if (index < bits)
          crc = (crc[15] ^ packet[index]) ? ((crc << 1) ^ 16'h1021) : (crc << 1);
      end
      return crc;
    end
  endfunction

  function automatic logic [15:0] crc16_bytes(input logic [143:0] packet, input integer bytes);
    logic [15:0] crc;
    begin
      crc = 16'hffff;
      for (integer index = 17; index >= 0; index = index - 1) begin
        if (index < bytes) begin
          crc = crc ^ {packet[index*8 +: 8], 8'b0};
          for (integer bit_no = 0; bit_no < 8; bit_no = bit_no + 1)
            crc = crc[15] ? ((crc << 1) ^ 16'h1021) : (crc << 1);
        end
      end
      return crc;
    end
  endfunction

  // The synchronous 32-bit APB profile retains the HDS reference packets.
  wire [143:0] w_req_packet = PARA_APB_PACKET
      ? {24'b0, 8'ha5, PARA_INSTANCE, i_addr, w_seq, i_write, i_attr[2:0], i_strb, 6'b0, w_phase, i_payload}
      : {8'ha6, PARA_INSTANCE, w_epoch, i_addr, w_seq, i_write, 3'b0, i_strb, 6'b0, w_phase, i_attr, i_payload};
  wire [15:0] w_req_crc = crc16(w_req_packet, PARA_APB_PACKET ? 120 : 144);
  wire w_shadow_code_ok;
  if (PARA_ASIL_D) begin : g_independent_code
    (* keep = "true" *) wire [15:0] w_req_crc_shadow;
    assign w_req_crc_shadow = crc16_bytes(w_req_packet, PARA_APB_PACKET ? 15 : 18);
    assign w_shadow_code_ok = (i_cmd[16:1] == w_req_crc_shadow);
  end else begin : g_no_independent_code
    assign w_shadow_code_ok = 1'b1;
  end
  wire w_envelope = i_cmd[51] && !i_cmd[0]
                 && ((i_cmd[16:1] ^ i_corrupt_check) == w_req_crc) && w_shadow_code_ok && (w_seq == w_expected)
                 && (PARA_APB_PACKET || (w_epoch == i_epoch));
  wire w_program_window = i_inh && !reg_armed;
  wire w_stage_begin, w_stage_commit, w_stage_rail_b, w_stage_bad, w_stage_expired, w_stage_integrity;
  wire w_stage_valid;

  if (PARA_ASIL_D) begin : g_stage
    (* keep = "true" *) logic [31:0] reg_stage_data, reg_stage_data_inv;
    (* keep = "true" *) logic [63:0] reg_stage_id, reg_stage_id_inv;
    logic [15:0] reg_age;
    logic reg_valid;
    wire [63:0] w_id = {i_addr, w_epoch, w_seq};
    wire [63:0] w_confirm_id = {i_addr, w_epoch, (w_seq - 16'd1)};
    wire w_normal_allowed = !i_write || !i_protected;
    assign w_stage_integrity = reg_valid &&
        (((reg_stage_data ^ i_corrupt_stage) != ~reg_stage_data_inv) ||
         (reg_stage_id != ~reg_stage_id_inv));
    assign w_stage_valid = reg_valid;
    assign w_stage_expired = reg_valid && (reg_age >= PARA_STAGE_TIMEOUT - 16'd1);
    assign w_stage_begin = !w_normal_allowed && (w_phase == BEGIN_UPDATE) && !reg_valid;
    assign w_stage_commit = !w_normal_allowed && (w_phase == CONFIRM) && reg_valid &&
        (w_confirm_id == reg_stage_id) && (i_bank_data == reg_stage_data);
    assign w_stage_rail_b = !w_normal_allowed && (w_phase == CONFIRM) && reg_valid &&
        (~w_confirm_id == reg_stage_id_inv) && (~i_bank_data == reg_stage_data_inv);
    assign w_stage_bad = w_normal_allowed
        ? ((w_phase != NORMAL) || (i_write && reg_valid && !i_diagnostic))
        : !(w_stage_begin || (w_stage_commit && w_stage_rail_b));
    assign o_mirror_data = reg_stage_data_inv;

    always_ff @(posedge i_clk or negedge i_rst_n) begin
      if (!i_rst_n) begin
        reg_stage_data <= '0;
        reg_stage_data_inv <= '1;
        reg_stage_id <= '0;
        reg_stage_id_inv <= '1;
        reg_age <= '0;
        reg_valid <= 1'b0;
      end else if (reg_fatal || i_kill || i_progress_fault || i_protocol_fault || i_abort_stage ||
                   i_state_bad || w_stage_integrity || w_stage_expired || !i_inh ||
                   (i_fire && (!w_envelope || w_stage_bad))) begin
        reg_valid <= 1'b0;
      end else if (i_fire && !o_error && w_stage_begin) begin
        reg_stage_data <= i_bank_data;
        reg_stage_data_inv <= ~i_bank_data;
        reg_stage_id <= w_id;
        reg_stage_id_inv <= ~w_id;
        reg_age <= '0;
        reg_valid <= 1'b1;
      end else if (i_fire && !o_error && w_stage_commit) begin
        reg_valid <= 1'b0;
      end else if (reg_valid && reg_age != 16'hffff) begin
        reg_age <= reg_age + 16'd1;
      end
    end
  end else begin : g_no_stage
    assign w_stage_begin = 1'b0;
    assign w_stage_commit = 1'b0;
    assign w_stage_rail_b = 1'b0;
    assign w_stage_bad = (w_phase != NORMAL);
    assign w_stage_expired = 1'b0;
    assign w_stage_integrity = 1'b0;
    assign w_stage_valid = 1'b0;
    assign o_mirror_data = '0;
  end

  wire w_epoch_changed = reg_epoch_latched && (i_epoch != reg_epoch);
  wire w_fatal_rail_bad = PARA_ASIL_D && (reg_fatal == reg_fatal_inv);
  wire w_fence = !i_rst_n || i_kill || i_progress_fault || i_protocol_fault ||
                 i_state_bad || w_stage_integrity || w_stage_expired || reg_fatal ||
                 w_epoch_changed || w_fatal_rail_bad;
  // A coherent diagnostic transaction does not clear fatal state or enable the consumer.
  wire w_diagnostic_only = i_diagnostic && i_rst_n && !i_kill && !i_progress_fault &&
                           !i_protocol_fault && !w_epoch_changed;
  wire w_take = i_fire && w_envelope && (!w_fence || w_diagnostic_only);
  wire w_succeeded = w_take && i_policy_ok && i_decode_ok && !w_stage_bad &&
                    (!i_protected || !i_write || w_program_window);
  wire [1:0] w_kind = !w_succeeded ? REJECT : w_stage_begin ? STAGED
                  : (i_protected && i_write) ? COMMITTED : COMPLETE;
  wire [15:0] w_rsp_crc = PARA_APB_PACKET
      ? crc16({32'b0, 8'h5a, PARA_INSTANCE, i_addr, w_seq, i_write, o_error,
               w_take, w_kind, 3'b0, o_response_data}, 112)
      : crc16({16'b0, 8'h5b, PARA_INSTANCE, w_epoch, i_addr, w_seq, i_write, o_error,
               w_take, w_kind, 3'b0, o_response_data}, 128);

  assign o_error = !w_succeeded;
  assign o_wr = w_succeeded && i_write && !w_stage_begin;
  assign o_rd = w_succeeded && !i_write;
  assign o_mirror_wr = w_take && !w_fence && i_write && i_policy_ok && i_decode_ok &&
      w_program_window && PARA_ASIL_D && w_stage_commit && w_stage_rail_b;
  assign o_response_data = o_rd ? i_read_data : 32'b0;
  assign o_response = {i_fire, w_seq, w_epoch, w_rsp_crc, w_take, w_kind};
  assign o_cfg_valid = reg_armed && !i_inh && !w_fence && i_all_written;
  wire w_rail_b_healthy = i_rst_n && !i_kill && !i_progress_fault && !i_protocol_fault &&
                         !i_state_bad && !w_stage_integrity && !w_stage_expired &&
                         reg_fatal_inv && !w_epoch_changed;
  assign o_alarm = PARA_ASIL_D ? {w_fence, w_rail_b_healthy} : {w_fence, 1'b0};
  assign o_fatal = reg_fatal;
  assign o_armed = reg_armed;
  assign o_cause = reg_cause;
  assign o_first_addr = reg_first_addr;
  assign o_first_seq = reg_first_seq;
  assign o_expected_rd = reg_expected_rd;
  assign o_expected_wr = PARA_SPLIT_SEQ ? reg_expected_wr : reg_expected_rd;
  assign o_stage_valid = w_stage_valid;

  wire [7:0] w_faults = {i_state_bad, i_kill, i_progress_fault || w_stage_expired,
      w_stage_integrity || (w_take && w_stage_bad), i_protocol_fault || w_epoch_changed || w_fatal_rail_bad,
      w_take && (!i_policy_ok || !i_decode_ok || (i_protected && i_write && !w_program_window)),
      i_fire && !w_envelope && (w_seq != w_expected), i_fire && !w_envelope};
  wire w_fatal_event = (|(w_faults & 8'hfb));

  always_ff @(posedge i_clk or negedge i_rst_n) begin
    if (!i_rst_n) begin
      reg_armed <= 1'b0;
      reg_fatal <= 1'b0;
      reg_fatal_inv <= 1'b1;
      reg_epoch_latched <= 1'b0;
      reg_epoch <= '0;
      reg_cause <= '0;
      reg_first_addr <= '0;
      reg_first_seq <= '0;
      reg_expected_rd <= '0;
      reg_expected_wr <= '0;
    end else begin
      if (!reg_epoch_latched) begin
        reg_epoch_latched <= 1'b1;
        reg_epoch <= i_epoch;
      end
      if (w_fatal_event) reg_fatal_inv <= 1'b0;
      if (w_take) begin
        if (PARA_SPLIT_SEQ && i_write) reg_expected_wr <= reg_expected_wr + 16'd1;
        else reg_expected_rd <= reg_expected_rd + 16'd1;
      end
      if (i_inh || w_fence || w_fatal_event)
        reg_armed <= 1'b0;
      else if (i_arm && i_all_written && !w_stage_valid && !i_fire)
        reg_armed <= 1'b1;
      reg_cause <= (reg_cause & ~i_clear_diag) | w_faults;
      if (w_fatal_event && !reg_fatal) begin
        reg_fatal <= 1'b1;
        reg_first_addr <= i_addr;
        reg_first_seq <= w_seq;
      end
    end
  end
endmodule

