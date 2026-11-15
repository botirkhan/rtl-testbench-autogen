# Automated RTL Testbench & Simulation Log Analyzer

A Python verification workflow that reads a SystemVerilog module, asks **Claude** (Anthropic API)
for a test specification with an independent reference model, and turns it into a
**self-checking SystemVerilog testbench** plus a written test plan. It then runs the bench in
**Vivado xsim** or **Icarus Verilog** and parses the simulation logs and Vivado
**timing / power / utilization** reports into failure signatures, coverage and a regression report.

![Python](https://img.shields.io/badge/Python-3.11%2B-blue)
![HDL](https://img.shields.io/badge/HDL-SystemVerilog-blue)
![LLM](https://img.shields.io/badge/LLM-Claude%20API-orange)
![Simulators](https://img.shields.io/badge/sim-Vivado%20xsim%20%7C%20Icarus-red)
![Tests](https://img.shields.io/badge/pytest-58%20passing-brightgreen)
[![ci](https://github.com/botirkhan/rtl-testbench-autogen/actions/workflows/ci.yml/badge.svg)](https://github.com/botirkhan/rtl-testbench-autogen/actions/workflows/ci.yml)

- **Interface extraction**: a dependency-free parser pulls parameters, ANSI and non-ANSI ports,
  packed widths (including `$clog2(...)` expressions) and clock/reset polarity out of the RTL
- **LLM spec generation**: Claude gets the RTL and the parsed interface and returns a JSON test
  spec, held to a JSON Schema by structured outputs: a cycle-based reference model, directed and
  constrained-random tests, per-output checks, coverage points and a verification plan
- **Automatic repair**: if the spec fails validation, or the generated bench fails to compile in
  the simulator, the errors go back to Claude in the same conversation (up to 2 rounds by default)
- **Self-checking benches**: every output is compared against the model every cycle with `!==`,
  so X/Z are caught; seeds come from `+seed=N`, with a watchdog, functional coverage and
  per-test pass/fail
- **Log analysis**: failures are grouped into *signatures* (numbers, times and paths stripped),
  earliest divergence first; Vivado `ERROR: [VRFC ...]`, xsim assertions and Icarus messages are
  parsed too
- **Implementation reports**: WNS/TNS/WHS, failing endpoints, Fmax and the worst setup path from
  `report_timing_summary`, power breakdown from `report_power`, and LUT/FF/BRAM/DSP counts
- **Regression runner**: a TOML manifest with seeds and expected outcomes (known-bad designs
  must fail), written out as Markdown, JSON and JUnit XML; CI runs it on Linux with Icarus

Current regression in Vivado 2026.1 xsim: **3 designs × 3 seeds, 128,757 checks, 0 mismatches**. Both
injected bugs are caught, and the first signature points at the faulty signal.

---

## How it works

```mermaid
flowchart LR
    RTL[/RTL .sv/] --> P[sv_parser<br/>interface + clock/reset]
    P --> B{spec backend}
    RTL --> B
    B -- claude --> C[Claude API<br/>structured output]
    B -- offline --> O[interface-only<br/>X/Z smoke spec]
    B -- fixture --> F[stored spec JSON]
    C --> S[(TestSpec JSON)]
    O --> S
    F --> S
    S --> V{validate}
    V -- problems --> C
    V --> G[tbgen]
    G --> TB[/tb_module.sv<br/>test_plan.md/]
    TB --> SIM[xsim or Icarus]
    SIM -- compile errors --> C
    SIM --> LOG[/sim.log/]
    LOG --> A[logparse<br/>signatures, coverage]
    RPT[/Vivado timing, power,<br/>utilization reports/] --> R[reports]
    A --> OUT[summary.md<br/>results.json<br/>junit.xml]
    R --> OUT
```

### The test spec

The spec is the only thing the generator reads, so it can come from Claude, from the offline
backend, or from a person. SystemVerilog fragments run inside the generated bench, where each DUT
port is a variable of the same name and each checked output `x` has a matching `exp_x`:

| Field | Contents |
|---|---|
| `model.state` | module-scope declarations for the reference model (registers, arrays) |
| `model.reset` | statements run at time 0 and on every edge while reset is asserted |
| `model.clock` | next-state update at each active edge, using the inputs the DUT samples |
| `model.outputs` | computes `exp_*` from model state and current inputs |
| `checks` | output, `equal` (against the model) or `known` (no X/Z), optional `when` condition |
| `tests` | named steps: `{drive: [{signal, value}], repeat}`; values are SV expressions such as `$urandom_range(0, 9)` |
| `coverage` | boolean SV expressions, counted on pre-edge values |
| `plan` | feature → tests mapping, rendered into `test_plan.md` |

Generated benches follow one cycle protocol: at the **falling edge** the scoreboard runs
`model.outputs` and compares, then the next inputs are driven. At the **rising edge** the DUT
updates and the model runs `clock` (or `reset`). Inputs are stable around the active edge and
comparisons happen once both sides have settled. Combinational DUTs get an internal sequencing
clock.

### What Claude is asked for

[`rtlverify/llm.py`](rtlverify/llm.py) sends the RTL source, the parsed interface as JSON, and
optional design notes (`--notes spec.md`). The system prompt explains the cycle protocol, limits
the fragments to SystemVerilog that both xsim and Icarus accept, and asks for a model of the
**intended** behaviour derived from names, comments and conventions, not a copy of the RTL. A
model that transcribes the implementation can't catch its bugs. The request uses
`claude-opus-5-5` with adaptive thinking, streaming, `output_config.format` set to the spec's JSON
Schema, and server-side refusal fallback. Every assistant turn is kept, thinking blocks included,
so the repair rounds continue the same conversation.

---

## Results

`rtlverify regress regression.toml --simulator xsim` (full output in
[`docs/sample_regression/summary.md`](docs/sample_regression/summary.md)):

| DUT | Spec | Seeds | Checks | Errors | Expected | Verdict |
|---|---|---|---|---|---|---|
| `alu` (RV32I ops, 32-bit) | reference | 1, 7, 42 | 23,490 | 0 | pass | OK |
| `sync_fifo` (16 × 8, registered read) | reference | 1, 7, 42 | 73,992 | 0 | pass | OK |
| `uart_tx` (8N1) | reference | 1, 7, 42 | 31,275 | 0 | pass | OK |
| `uart_tx` | offline smoke | 1 | 6,207 | 0 | pass | OK |
| `sync_fifo_full_off_by_one` (bug) | reference | 1 | 24,664 | 5,973 | fail | OK, caught |
| `alu_sra_logical` (bug) | reference | 1 | 7,830 | 253 | fail | OK, caught |

Failure signatures for the FIFO bug (`full` asserts at `DEPTH-1`), earliest first:

| Signature | Hits | First occurrence |
|---|---|---|
| `equal:full` | 6 | cycle 23, `fill_to_full`: expected 0, got 1 |
| `equal:count` | 3,012 | cycle 24: expected 0x10, got 0xf |
| `equal:empty` | 3 | cycle 43, `drain_to_empty` |
| `equal:rd_data` | 2,952 | cycle 44: expected 0x21, got 0x4a |

The other three signatures follow from the first: once `full` asserts early, writes are dropped
and occupancy and data drift. Sorting by first occurrence puts the root cause on top. Sorting by
hit count would put `count` there.

### Implementation reports

Out-of-context implementation on an Artix-7 `xc7a100tcsg324-1`
([`scripts/vivado_impl.tcl`](scripts/vivado_impl.tcl)), parsed by `rtlverify analyze`:

| Design | Target | WNS | TNS (failing EP) | WHS | Fmax | Power (dyn.) | LUT / FF |
|---|---|---|---|---|---|---|---|
| `uart_tx` | 250 MHz | +0.815 ns | 0 (0) | +0.205 ns | 314 MHz | 0.085 W (0.001 W) | 23 / 25 |
| `sync_fifo` 32 × 64 | 625 MHz | −2.539 ns | −4431.6 ns (2165) | +0.255 ns | 242 MHz | 0.163 W (0.078 W) | 650 / 2110 |

The FIFO run is set deliberately tight so the parser has a violating report to read (the
regression marks it `expect_timing = "violated"`). Its worst path is `count_reg[2] → mem_reg[5][15]/CE`:
3 LUT levels, 0.89 ns of logic and 2.96 ns of routing.

---

## Usage

```bash
pip install -e ".[dev]"            # Python 3.11+; anthropic is only needed for --backend claude
export ANTHROPIC_API_KEY=...       # or: ant auth login
```

Generate, simulate and analyze one design with Claude:

```bash
rtlverify run examples/rtl/sync_fifo.sv --backend claude --seeds 1,2,3 -o build/claude
```

This writes `build/claude/sync_fifo/` with `spec.json`, `tb_sync_fifo.sv`, `test_plan.md`,
`seed_N/sim.log`, and `result.json`.

Step by step:

```bash
rtlverify parse examples/rtl/sync_fifo.sv                              # interface
rtlverify spec  examples/rtl/sync_fifo.sv --backend claude -o fifo.json # LLM test spec
rtlverify gen   examples/rtl/sync_fifo.sv --spec fifo.json -o build/gen # bench + plan
rtlverify sim   examples/rtl/sync_fifo.sv --tb build/gen/tb_sync_fifo.sv --seed 7
rtlverify analyze build/ --timing timing_summary.rpt --power power.rpt --utilization utilization.rpt
```

Without an API key, `--backend offline` builds a smoke bench from the interface alone (X/Z checks
on every output, reset, all-zeros, all-ones and random stimulus, toggle coverage).

Run the regression and tests:

```bash
scripts/run_regression.sh xsim        # or icarus / auto; sources Vivado settings64.sh if found
make test
```

`--simulator auto` uses xsim when `xvlog` is on `PATH` (or `VIVADO_BIN` / `XILINX_VIVADO` is set),
otherwise Icarus. On Windows the Vivado `.bat` wrappers are handled, including quoting of
`+seed=N` and running `xelab` from a short temp directory to stay under `MAX_PATH`.

Vivado reports for your own design:

```bash
vivado -mode batch -source scripts/vivado_impl.tcl -tclargs \
    uart_tx clk 4.0 build/impl/uart_tx xc7a100tcsg324-1 CLKS_PER_BIT:868 examples/rtl/uart_tx.sv
```

---

## Repository layout

```
rtlverify/
  sv_parser.py   module interface extraction, constant-expression evaluation
  spec.py        TestSpec dataclasses, validation, JSON Schema for structured outputs
  llm.py         Claude / offline / fixture spec backends
  tbgen.py       testbench and test-plan rendering
  sim.py         xsim and Icarus runners
  logparse.py    simulation log parsing and failure signatures
  reports.py     Vivado timing, power and utilization report parsing
  pipeline.py    per-DUT flow with repair loop; regression manifests
  report.py      Markdown / JSON / JUnit output
  cli.py         `rtlverify` command
examples/
  rtl/           alu, sync_fifo, uart_tx (+ bugs/ with two injected faults)
  specs/         reference specs in the same schema Claude returns
  generated/     benches and test plans produced from them
  reports/       real Vivado 2026.1 timing / power / utilization reports
scripts/         vivado_impl.tcl, run_regression.sh
tests/           pytest: parser, generator, log/report parsers, mocked Claude, end-to-end sims
docs/sample_regression/   summary.md, results.json, junit.xml, a failing xsim log
regression.toml  the regression manifest
```

## Notes and limits

- The specs in `examples/specs/` are hand-checked reference specs written in the schema Claude
  returns. CI has no API key, so it runs those through the same generator, simulators and
  analyzer. `--backend claude` produces new ones live, and the Claude path is unit-tested against
  a mocked API (request shape, validation repair, compile-error repair).
- The interface parser covers synthesizable module headers (ANSI and non-ANSI, parameters, packed
  dimensions). It does not handle interfaces/modports, `` `define``-generated ports, or
  unpacked-array ports.
- Generated benches stay within the SystemVerilog subset shared by xsim and Icarus: no classes,
  `randomize()` or SVA. Constrained randomness is written as `$urandom_range` expressions in the spec.
- A failing check means the DUT and the model disagree. Deciding which one is wrong is still an
  engineering call; signatures and the test plan are there to make that call quick.

## License

MIT
