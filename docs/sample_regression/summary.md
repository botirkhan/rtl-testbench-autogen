# rtlverify regression report

Simulator: `xsim`. Wall time: 71.4 s. Overall: **PASS**

## Simulation

| DUT | Module | Spec | Seeds | Checks | Errors | Status | Expected | Verdict |
|---|---|---|---|---|---|---|---|---|
| `alu` | `alu` | reference | 1,7,42 | 23490 | 0 | PASS | pass | **OK** |
| `sync_fifo` | `sync_fifo` | reference | 1,7,42 | 73992 | 0 | PASS | pass | **OK** |
| `uart_tx` | `uart_tx` | reference | 1,7,42 | 31275 | 0 | PASS | pass | **OK** |
| `uart_tx_smoke` | `uart_tx` | offline | 1 | 6207 | 0 | PASS | pass | **OK** |
| `sync_fifo_full_off_by_one` | `sync_fifo` | reference | 1 | 24664 | 5973 | FAIL | fail | **OK** |
| `alu_sra_logical` | `alu` | reference | 1 | 7830 | 253 | FAIL | fail | **OK** |

### sync_fifo_full_off_by_one (seed 1)

**FAIL**: 24664 checks, 5973 errors, 6170 cycles, seed 1

| Test | Result |
|---|---|
| `reset_state` | pass |
| `fill_to_full` | 5 errors |
| `drain_to_empty` | 21 errors |
| `simultaneous_rw` | 37 errors |
| `random_fill_bias` | 5797 errors |
| `random_drain_bias` | 113 errors |
| `reset_mid_traffic` | pass |

Failure signatures:

| ID | Category | Signature | Hits | Tests | First occurrence |
|---|---|---|---|---|---|
| `50e74029` | mismatch | `equal:full` | 6 | fill_to_full, simultaneous_rw, random_fill_bias | t=230000 cycle 23: expected 0x0, got 0x1 |
| `daeefead` | mismatch | `equal:count` | 3012 | fill_to_full, drain_to_empty | t=240000 cycle 24: expected 0x10, got 0xf |
| `082ff41c` | mismatch | `equal:empty` | 3 | drain_to_empty, simultaneous_rw, random_drain_bias | t=430000 cycle 43: expected 0x0, got 0x1 |
| `db293541` | mismatch | `equal:rd_data` | 2952 | drain_to_empty, simultaneous_rw | t=440000 cycle 44: expected 0x21, got 0x4a |

Coverage: 6/6 points hit

### alu_sra_logical (seed 1)

**FAIL**: 7830 checks, 253 errors, 3916 cycles, seed 1

| Test | Result |
|---|---|
| `directed_corners` | 2 errors |
| `random_all_ops` | 76 errors |
| `random_shifts` | 175 errors |
| `signed_compare` | pass |
| `illegal_ops` | pass |

Failure signatures:

| ID | Category | Signature | Hits | Tests | First occurrence |
|---|---|---|---|---|---|
| `0cc56b0b` | mismatch | `equal:y` | 253 | directed_corners, random_all_ops | t=90000 cycle 9: expected 0xffffffff, got 0x1 |

Coverage: 9/9 points hit

## Implementation (Vivado)

| Design | Clock | WNS | TNS | Failing EP | WHS | Fmax | Total P | Dynamic P | LUTs | FFs | Check |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `uart_tx @ 250 MHz` | 250 MHz | 0.815 ns | 0.000 ns | 0 | 0.205 ns | 314.0 MHz | 0.085 W | 0.001 W | 23 | 25 | OK (met) |
| `sync_fifo 32x64 @ 625 MHz` | 625 MHz | -2.539 ns | -4431.610 ns | 2165 | 0.255 ns | 241.6 MHz | 0.163 W | 0.078 W | 650 | 2110 | OK (violation expected) |

- `uart_tx @ 250 MHz` worst setup path (MET, +0.815 ns): `FSM_sequential_state_reg[0]/C` -> `clk_cnt_reg[7]/D`, 3 logic levels (LUT2=1 LUT4=1 LUT6=1), data path 3.132 ns = 1.06 logic + 2.072 route
- `sync_fifo 32x64 @ 625 MHz` worst setup path (VIOLATED, -2.539 ns): `count_reg[2]/C` -> `mem_reg[5][15]/CE`, 3 logic levels (LUT5=1 LUT6=2), data path 3.85 ns = 0.89 logic + 2.96 route
