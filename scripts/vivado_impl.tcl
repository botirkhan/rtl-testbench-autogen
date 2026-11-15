# Out-of-context synthesis + implementation of one module, producing the
# timing, power and utilization reports that `rtlverify analyze` parses.
#
#   vivado -mode batch -source scripts/vivado_impl.tcl -tclargs \
#       <top> <clock_port> <period_ns> <out_dir> <part> "<GEN:VAL ...>" <rtl files...>
#
# Generics use NAME:VALUE (not NAME=VALUE) because vivado.bat on Windows
# splits arguments at "=" (and at "," and ";"). Separate several with "+"
# (WIDTH:32+DEPTH:64);
# pass "-" for none.
#
# Example:
#   vivado -mode batch -source scripts/vivado_impl.tcl -tclargs \
#       uart_tx clk 4.0 reports/uart_tx xc7a100tcsg324-1 "CLKS_PER_BIT:868" examples/rtl/uart_tx.sv

if {[llength $argv] < 7} {
    puts "usage: vivado_impl.tcl top clock_port period_ns out_dir part generics rtl..."
    exit 1
}

set top      [lindex $argv 0]
set clk_port [lindex $argv 1]
set period   [lindex $argv 2]
set out_dir  [lindex $argv 3]
set part     [lindex $argv 4]
set generics [lindex $argv 5]
set sources  [lrange $argv 6 end]

file mkdir $out_dir
foreach f $sources { read_verilog -sv $f }

set gen_args {}
foreach g [split $generics "+"] {
    if {$g ne "-"} { lappend gen_args -generic [string map {: =} $g] }
}

synth_design -top $top -part $part -mode out_of_context {*}$gen_args
create_clock -name $clk_port -period $period [get_ports $clk_port]

opt_design
place_design
phys_opt_design
route_design

report_timing_summary -max_paths 5 -report_unconstrained -file $out_dir/timing_summary.rpt
report_power        -file $out_dir/power.rpt
report_utilization  -file $out_dir/utilization.rpt
puts "rtlverify: reports written to $out_dir"
