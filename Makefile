# Convenience targets (Linux/macOS; on Windows call `python -m rtlverify` directly).
PYTHON    ?= python3
SIM       ?= auto
OUT       ?= build/regression

.PHONY: help install test regress smoke claude-alu impl clean

help:
	@echo "make install     install rtlverify with dev extras"
	@echo "make test        unit + simulation tests (pytest)"
	@echo "make regress     run regression.toml (SIM=auto|xsim|icarus)"
	@echo "make smoke       offline (no LLM) smoke bench for every example design"
	@echo "make claude-alu  generate the ALU spec with Claude (needs ANTHROPIC_API_KEY)"
	@echo "make impl        Vivado OOC implementation reports for uart_tx"

install:
	$(PYTHON) -m pip install -e ".[dev]"

test:
	$(PYTHON) -m pytest

regress:
	$(PYTHON) -m rtlverify regress regression.toml --simulator $(SIM) -o $(OUT)

smoke:
	for d in alu sync_fifo uart_tx; do \
	  $(PYTHON) -m rtlverify run examples/rtl/$$d.sv --backend offline --simulator $(SIM) -o build/smoke || exit 1; \
	done

claude-alu:
	$(PYTHON) -m rtlverify run examples/rtl/alu.sv --backend claude --seeds 1,2,3 \
	  --simulator $(SIM) -o build/claude

impl:
	vivado -mode batch -nojournal -nolog -source scripts/vivado_impl.tcl -tclargs \
	  uart_tx clk 4.0 build/impl/uart_tx xc7a100tcsg324-1 CLKS_PER_BIT:868 examples/rtl/uart_tx.sv
	$(PYTHON) -m rtlverify analyze --name uart_tx --timing build/impl/uart_tx/timing_summary.rpt \
	  --power build/impl/uart_tx/power.rpt --utilization build/impl/uart_tx/utilization.rpt

clean:
	rm -rf build .pytest_cache xsim.dir *.jou *.log *.pb
