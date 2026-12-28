`timescale 1ns/1ps

module test_sync_response_fifo #(parameter int DEPTH = 2)(output logic done = 0);
  localparam int COUNT_W = $clog2(DEPTH + 1);
  localparam logic [COUNT_W-1:0] FULL_COUNT = COUNT_W'(DEPTH);
  logic clk = 0;
  logic rst_n = 0;
  logic push = 0, pop = 0;
  logic [7:0] input_data = 0;
  wire write_ready, read_valid, fault_wr, fault_rd;
  wire [7:0] output_data;

  always #5 clk = ~clk;

  m_csr_safe_sync_fifo #(.PARA_DATA_W(8), .PARA_DEPTH(DEPTH), .PARA_SAFETY_RESPONSE(1'b1)) dut (
    .i_clk(clk), .i_rst_n(rst_n), .i_w_valid(push), .o_w_ready(write_ready), .i_w_data(input_data),
    .o_r_valid(read_valid), .i_r_ready(pop), .o_r_data(output_data),
    .o_saf_fault_wr(fault_wr), .o_saf_fault_rd(fault_rd)
  );

  task automatic reset_fifo;
    @(negedge clk);
    rst_n = 0;
    push = 0;
    pop = 0;
    repeat (2) @(negedge clk);
    rst_n = 1;
    #1;
    if ({fault_rd, fault_wr, read_valid, write_ready} !== 4'b0001)
      $fatal(1, "Depth %0d: FIFO did not reset to healthy empty", DEPTH);
  endtask

  task automatic transfer(input bit wr, input bit rd, input logic [7:0] sent, expected);
    @(negedge clk);
    push = wr;
    pop = rd;
    input_data = sent;
    #1;
    if ({fault_rd, fault_wr} !== 2'b00 || (wr && write_ready !== 1'b1) ||
        (rd && (read_valid !== 1'b1 || output_data !== expected)))
      $fatal(1, "Depth %0d: unexpected handshake, alarm or data on healthy transfer", DEPTH);
    @(posedge clk);
    #1;
    push = 0;
    pop = 0;
  endtask

  // Check both fault outputs and preserve the healthy handshake, including data when full.
  task automatic check_fault(input bit full, input string case_name);
    #1;
    if ({fault_rd, fault_wr, read_valid, write_ready} !== {2'b11, full, !full} ||
        (full && output_data !== 8'h40))
      $fatal(1, "Depth %0d: %s escaped or changed handshake/data", DEPTH, case_name);
    @(posedge clk);
    #1;
  endtask

  task automatic check_sticky;
    #1;
    if ({fault_rd, fault_wr} !== 2'b11)
      $fatal(1, "Depth %0d: FIFO fault was not sticky after removal of injection", DEPTH);
  endtask

  task automatic prepare_boundary(input bit full);
    reset_fifo();
    if (full)
      for (int i = 0; i < DEPTH; i++) transfer(1, 0, 8'(8'h40 + i), 0);
    @(negedge clk);
  endtask

  initial begin
    prepare_boundary(1);
    #1;
    if ({read_valid, write_ready} !== 2'b10)
      $fatal(1, "Depth %0d: full FIFO failed to assert backpressure", DEPTH);
    // Advance both pointers through a simultaneous wrap, then drain through a read-only wrap.
    for (int i = 0; i < DEPTH; i++) transfer(1, 1, 8'(8'h80 + i), 8'(8'h40 + i));
    for (int i = 0; i < DEPTH; i++) transfer(0, 1, 0, 8'(8'h80 + i));
    @(negedge clk);
    if ({fault_rd, fault_wr, read_valid, write_ready} !== 4'b0001)
      $fatal(1, "Depth %0d: FIFO failed to drain after pointer wrap", DEPTH);

    force dut.reg_count = FULL_COUNT;
    check_fault(0, "empty count reports full");
    force dut.reg_count = '0;
    release dut.reg_count;
    check_sticky();

    prepare_boundary(1);
    force dut.reg_count = '0;
    check_fault(1, "full count reports empty during backpressure");
    force dut.reg_count = FULL_COUNT;
    release dut.reg_count;
    check_sticky();

    prepare_boundary(0);
    force dut.g_saf_response_phase.reg_saf_wrap_phase = 1'b1;
    check_fault(0, "empty, phase upset");
    force dut.g_saf_response_phase.reg_saf_wrap_phase = 1'b0;
    release dut.g_saf_response_phase.reg_saf_wrap_phase;
    check_sticky();

    prepare_boundary(0);
    force dut.g_saf_response_phase.reg_saf_wrap_phase_inv = 1'b0;
    check_fault(0, "empty, inverted phase upset");
    force dut.g_saf_response_phase.reg_saf_wrap_phase_inv = 1'b1;
    release dut.g_saf_response_phase.reg_saf_wrap_phase_inv;
    check_sticky();

    prepare_boundary(1);
    force dut.g_saf_response_phase.reg_saf_wrap_phase = 1'b0;
    check_fault(1, "full, phase upset");
    force dut.g_saf_response_phase.reg_saf_wrap_phase = 1'b1;
    release dut.g_saf_response_phase.reg_saf_wrap_phase;
    check_sticky();

    prepare_boundary(1);
    force dut.g_saf_response_phase.reg_saf_wrap_phase_inv = 1'b1;
    check_fault(1, "full, inverted phase upset");
    force dut.g_saf_response_phase.reg_saf_wrap_phase_inv = 1'b0;
    release dut.g_saf_response_phase.reg_saf_wrap_phase_inv;
    check_sticky();
    done = 1;
  end
endmodule

module tb_sync_response_fifo;
  wire [2:0] done;
  test_sync_response_fifo #(.DEPTH(2)) depth_2(done[0]);
  test_sync_response_fifo #(.DEPTH(4)) depth_4(done[1]);
  test_sync_response_fifo #(.DEPTH(8)) depth_8(done[2]);

  initial begin
    wait (&done);
    $display("PASS sync ASIL-B response FIFO: 6 count aliases, 12 phase faults, depth 2/4/8 wrap and backpressure");
    $finish;
  end

  initial begin
    #5000;
    $fatal(1, "Timeout waiting for synchronous response FIFO tests");
  end
endmodule
