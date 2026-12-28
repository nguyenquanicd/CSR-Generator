# CSR functional-safety profiles

The workbook selects `OFF`, `ASIL_B`, or `ASIL_D`. Safety profiles are generated for Advanced Peripheral Bus (APB4), AXI4-Lite, and AHB-Lite, with either a common CSR clock or an asynchronous CSR clock. The names identify implementation profiles. Hardware fault rates, diagnostic coverage and time budgets are allocated and demonstrated by the integrating system.

## Workbook contract

Add these entries to the existing configuration table.

| Key | Value |
| --- | --- |
| Safety Profile | OFF by default, ASIL_B, or ASIL_D |
| Safety Instance ID | Unique nonzero 16-bit endpoint ID |
| Safety CSR Base | Base of eight diagnostic slots. Slots use the native word stride and must fit without overlapping any implemented register or legal repeated slot. |
| Safety Access Timeout Cycles | 4 through 65535 bus clock cycles |
| Safety Stage Timeout Cycles | 4 through 65535 register clock cycles, required only for ASIL_D |
| Safety PPROT Mask, Safety PPROT Value | Optional three-bit policy for the AXI PROT or APB PPROT fields. The default accepts any protection value. |
| Safety Injection | GUARDED or OFF, with GUARDED the default for safety builds |

Add columns `SAFETY_CLASS`, `SAFE_VALUE`, and `SAFETY_REQ_ID` to the register header. Mark each protected word as `SAFETY`, enter its consumer fallback value and trace ID, and leave ordinary words blank or `QM`. Optional `SAFETY_OWNER` and `SAFETY_CONSUMER` columns identify integration responsibilities. A protected word is a non-repeated static `rw` word and can include reserved-zero positions. The generator checks that the fallback fits the writable mask. The actual consumer mux or disable logic uses the fallback from the generated `Debug/safety_manifest.json` through the independent SoC inhibit path.

For example, declare `Safety Profile=ASIL_D`, `Safety Instance ID=0x0042`, `Safety CSR Base=0x0100`, and both timeouts as `64` for a test map. Tag a full-width control word at `0x0004` with `SAFETY_CLASS=SAFETY`, `SAFE_VALUE=0x0`, and `SAFETY_REQ_ID=SG-01`. Production values depend on the allocated SoC safety concept.

## Transaction companion

The trusted requester computes its request cyclic redundancy check (CRC) before the logic that decodes or splits the native request. It holds each companion with the matching native valid/control signals until the corresponding handshake. The requester verifies every response CRC, epoch, sequence, success/failure and disposition before use.

| Protocol | Request signals | Response signals |
| --- | --- | --- |
| APB4 | `i_saf_req_{vld,phase,seq,epoch,crc}` from SETUP through the ACCESS completion | `o_saf_rsp_{vld,seq,epoch,crc,take,kind}` at the completing ACCESS |
| AXI4-Lite | `i_saf_aw_{vld,phase,seq,epoch,crc}` with AW and the matching `i_saf_w_{vld,phase,seq,epoch}` with W. Reads use `i_saf_ar_*` with AR. | `o_saf_b_*` holds through BREADY and `o_saf_r_*` holds through RREADY. Read and write sequences start at zero and advance independently. |
| AHB-Lite | `i_saf_req_{vld,phase,seq,epoch,crc}` at the accepted address phase. Writes supply `i_saf_data_{vld,phase,seq,epoch}` during the data phase of the same beat. | `o_saf_rsp_*` at the completing beat, including the second error cycle. Write and read operations share a sequence. |

The CRC is CRC-16/CCITT-FALSE, polynomial 0x1021, initial 0xffff, with no reflection or final XOR. Use most-significant byte first. APB width 32 with synchronous clocks uses the HDS packets. Other configurations use the extension with an explicit epoch and attributes.

| Packet | High-to-low field order |
| --- | --- |
| APB32 sync request | Marker 0xA5, instance 16, byte address 32, sequence 16, control 8, phase 8, payload 32 |
| APB32 sync response | Marker 0x5A, instance 16, byte address 32, sequence 16, status 8, read data 32 |
| Extended request | Marker 0xA6, instance 16, epoch 16, byte address 32, sequence 16, control 8, phase 8, attributes 8, payload 32 |
| Extended response | Marker 0x5B, instance 16, epoch 16, byte address 32, sequence 16, status 8, read data 32 |

Control bit 7 is write, bits 3:0 are the byte mask. In the APB32 sync packet bits 6:4 are PPROT. In the extension those bits are zero and the separate attributes byte carries APB PPROT or AXI PROT in bits 2:0. AHB attributes concatenate HSIZE [7:5], HTRANS [4:3], and HBURST [2:0]. AHB tags the raw HWDATA and the canonical mask after byte-lane mapping. Reads use a zero write payload and mask. Write and rejected response data is zero. Response status is `{write, error, take, kind[1:0], 3'b0}`; phase is zero extended. The requester advances sequence only on a verified response with take set. Timeout or a missing/unusable response requires a fence and coordinated revalidation, including checking whether a commit occurred before receipt was lost.

`NORMAL=0`, `BEGIN=1`, and `CONFIRM=2`. Dispositions are `COMPLETE=0`, `STAGED=1`, `COMMITTED=2`, and `REJECT=3`. ASIL_B uses one checked full write to each protected word. ASIL_D uses BEGIN then CONFIRM with the next write sequence, same epoch, address and data. BEGIN has no bank write side effect. Protected AHB writes use a word-sized SINGLE/NONSEQ transaction. Normal AHB beat handling and AXI outstanding options remain available. The integration gateway controls authorized programming ownership and fencing across separately ordered AXI streams.

## SoC sequencing and diagnostic ownership

Coordinate both endpoint resets and establish `i_saf_epoch` before releasing the CSR and its trusted requester. Keep the epoch stable until the next coordinated reset. In an asynchronous build joint reset assertion flushes both transport ends and reset release is synchronized per destination. The SoC still owns the native manager's outstanding obligations during abort/recovery. Clock or reset supervision outside the CSR must remain operational if either CSR clock stops.

Hold `i_saf_inh` during programming. The supervisor checks receipts and reads back all protected words against its intended image after the last commit. Release `i_saf_inh` and pulse `i_saf_arm` in the register clock domain after the interconnect has drained. Consumer logic uses `o_saf_cfg_valid`, `o_saf_inhibit` and the independent SoC permit, with primary and complementary field checks for ASIL_D. `i_saf_kill` fences commits and drives the inhibit path. A timeout can race an async commit before the fault fence reaches the register clock. Recovery treats a lost receipt as an unknown outcome until explicit reconciliation.

The active-high fatal alarm is `o_saf_alarm[1]` in B. D presents a healthy code `01`, with all other codes requiring inhibition. `o_saf_cause`, `o_saf_first_addr`, and `o_saf_first_seq` are out-of-band diagnostics. Native PSLVERR, BRESP, RRESP and HRESP retain protocol meanings. The safety manager clears fatal state through coordinated reset and revalidates the image before rearm. Word stride offsets 0–4 expose information, status, causes, first address and first sequence. Slot 5 aborts D staging. Guarded 32-bit configurations use slots 6–7 for an authenticated proof-test key and one-shot control. Narrow APB configurations have a separate guarded maintenance input for tests that cannot carry a 32-bit key in one word.

Clock domain crossing (CDC) and reset domain crossing (RDC) constraints, latency, failure-rate allocation, fault-pair coverage and physical independence remain SoC sign-off items. In particular, APB async requires bundled-data hold and skew constraints, and async FIFOs require Gray pointer skew constraints. The request CRC is a functional safety detection code. Common-cause analysis must cover shared metadata sources, monitor clock, reset, power, synthesis merges, physical routes, and the consumer inhibit actuator.

## Verification

The existing protocol regression includes both AW-first and W-first AXI4-Lite SINGLE cases with ARVALID held. The safety regression builds real generator outputs from per-case workbooks and verifies endpoint receipts against an independent scoreboard.

```powershell
python sim/tests/safety_test/run_safety_test.py --work-dir C:\AIUsage\tmp\csr-safety-tests --negative
```

The matrix covers both profiles, clock modes, APB widths, AXI outstanding modes and AHB endian modes. The fault tests check that corrupt requests or mispaired halves/beats cannot change CSR state, that a staged update does not commit on a mismatched CONFIRM, and that state integrity faults reach alarm and inhibit. Run CDC, RDC, synthesis independence, netlist fault sampling, and system fault-to-reaction timing on the released configuration before assigning diagnostic credit.


For 32-bit guarded builds the key is `0xC5AF5A3C` in slot 6, valid for 16 register-clock edges. Slot 7 uses bits [7:0] for the selector, [13:8] for bit index, [21:14] for protected-word ordinal, and [31] for FIRE. Selector 1 disturbs request CRC, 2 tests the independent decode, 3 exercises B parity, 4 exercises D mirror compare, 5 exercises D staging, 6 delays completion to exercise progress monitoring, and 7 corrupts response CRC. The requester or supervisor must exercise the actual reaction for a corrupt response. Narrow APB guarded maintenance uses selector 3 or 4 with the independent service grant and key input.

Generated safety FIFOs use distinct module names from the legacy FIFO models. Sync monitors check pointer distance and occupancy. Async monitors check Gray encoding and occupancy bounds in both clock domains. ASIL-D enables complemented pointer/occupancy witnesses. These checks complement the per-entry end-to-end code and sequence. At SoC integration use one copy of each shared module definition.

For ASIL-B synchronous AXI4-Lite and AHB-Lite response FIFOs, a complementary pair tracks the relative wrap phase of the read and write pointers from accepted handshakes. A mismatch in the pair or between the phase and occupancy at coincident pointers sets the existing sticky FIFO fault. With a healthy phase pair, the FIFO uses the phase to distinguish empty from full at that boundary. For a count-MSB alias, an empty FIFO keeps read-valid low and a full FIFO holds read-valid and its head payload under backpressure. The generator enables this logic internally without a workbook or SoC pin change. SoC response acceptance still requires a matching outstanding transaction and valid response metadata. Verify the phase logic, shared handshake/clock/reset dependencies and fault-to-safe-state timing on the production implementation.
