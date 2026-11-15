// BUGGY VARIANT: SRA performs a logical shift (sign bit not replicated).
module alu #(
    parameter int WIDTH = 32
) (
    input  logic [3:0]       op,
    input  logic [WIDTH-1:0] a,
    input  logic [WIDTH-1:0] b,
    output logic [WIDTH-1:0] y,
    output logic             zero
);
    localparam int SHW = $clog2(WIDTH);

    localparam logic [3:0] OP_ADD  = 4'd0;
    localparam logic [3:0] OP_SUB  = 4'd1;
    localparam logic [3:0] OP_AND  = 4'd2;
    localparam logic [3:0] OP_OR   = 4'd3;
    localparam logic [3:0] OP_XOR  = 4'd4;
    localparam logic [3:0] OP_SLL  = 4'd5;
    localparam logic [3:0] OP_SRL  = 4'd6;
    localparam logic [3:0] OP_SRA  = 4'd7;
    localparam logic [3:0] OP_SLT  = 4'd8;
    localparam logic [3:0] OP_SLTU = 4'd9;

    always_comb begin
        unique case (op)
            OP_ADD:  y = a + b;
            OP_SUB:  y = a - b;
            OP_AND:  y = a & b;
            OP_OR:   y = a | b;
            OP_XOR:  y = a ^ b;
            OP_SLL:  y = a << b[SHW-1:0];
            OP_SRL:  y = a >> b[SHW-1:0];
            OP_SRA:  y = a >> b[SHW-1:0];  // BUG: logical instead of arithmetic shift
            OP_SLT:  y = {{(WIDTH-1){1'b0}}, $signed(a) < $signed(b)};
            OP_SLTU: y = {{(WIDTH-1){1'b0}}, a < b};
            default: y = '0;
        endcase
    end

    assign zero = (y == '0);
endmodule
