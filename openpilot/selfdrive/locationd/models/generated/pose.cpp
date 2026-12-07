#include "pose.h"

namespace {
#define DIM 18
#define EDIM 18
#define MEDIM 18
typedef void (*Hfun)(double *, double *, double *);
const static double MAHA_THRESH_4 = 7.814727903251177;
const static double MAHA_THRESH_10 = 7.814727903251177;
const static double MAHA_THRESH_13 = 7.814727903251177;
const static double MAHA_THRESH_14 = 7.814727903251177;

/******************************************************************************
 *                      Code generated with SymPy 1.14.0                      *
 *                                                                            *
 *              See http://www.sympy.org/ for more information.               *
 *                                                                            *
 *                         This file is part of 'ekf'                         *
 ******************************************************************************/
void err_fun(double *nom_x, double *delta_x, double *out_6931681367023696577) {
   out_6931681367023696577[0] = delta_x[0] + nom_x[0];
   out_6931681367023696577[1] = delta_x[1] + nom_x[1];
   out_6931681367023696577[2] = delta_x[2] + nom_x[2];
   out_6931681367023696577[3] = delta_x[3] + nom_x[3];
   out_6931681367023696577[4] = delta_x[4] + nom_x[4];
   out_6931681367023696577[5] = delta_x[5] + nom_x[5];
   out_6931681367023696577[6] = delta_x[6] + nom_x[6];
   out_6931681367023696577[7] = delta_x[7] + nom_x[7];
   out_6931681367023696577[8] = delta_x[8] + nom_x[8];
   out_6931681367023696577[9] = delta_x[9] + nom_x[9];
   out_6931681367023696577[10] = delta_x[10] + nom_x[10];
   out_6931681367023696577[11] = delta_x[11] + nom_x[11];
   out_6931681367023696577[12] = delta_x[12] + nom_x[12];
   out_6931681367023696577[13] = delta_x[13] + nom_x[13];
   out_6931681367023696577[14] = delta_x[14] + nom_x[14];
   out_6931681367023696577[15] = delta_x[15] + nom_x[15];
   out_6931681367023696577[16] = delta_x[16] + nom_x[16];
   out_6931681367023696577[17] = delta_x[17] + nom_x[17];
}
void inv_err_fun(double *nom_x, double *true_x, double *out_2102722400985648564) {
   out_2102722400985648564[0] = -nom_x[0] + true_x[0];
   out_2102722400985648564[1] = -nom_x[1] + true_x[1];
   out_2102722400985648564[2] = -nom_x[2] + true_x[2];
   out_2102722400985648564[3] = -nom_x[3] + true_x[3];
   out_2102722400985648564[4] = -nom_x[4] + true_x[4];
   out_2102722400985648564[5] = -nom_x[5] + true_x[5];
   out_2102722400985648564[6] = -nom_x[6] + true_x[6];
   out_2102722400985648564[7] = -nom_x[7] + true_x[7];
   out_2102722400985648564[8] = -nom_x[8] + true_x[8];
   out_2102722400985648564[9] = -nom_x[9] + true_x[9];
   out_2102722400985648564[10] = -nom_x[10] + true_x[10];
   out_2102722400985648564[11] = -nom_x[11] + true_x[11];
   out_2102722400985648564[12] = -nom_x[12] + true_x[12];
   out_2102722400985648564[13] = -nom_x[13] + true_x[13];
   out_2102722400985648564[14] = -nom_x[14] + true_x[14];
   out_2102722400985648564[15] = -nom_x[15] + true_x[15];
   out_2102722400985648564[16] = -nom_x[16] + true_x[16];
   out_2102722400985648564[17] = -nom_x[17] + true_x[17];
}
void H_mod_fun(double *state, double *out_4966833653285825043) {
   out_4966833653285825043[0] = 1.0;
   out_4966833653285825043[1] = 0.0;
   out_4966833653285825043[2] = 0.0;
   out_4966833653285825043[3] = 0.0;
   out_4966833653285825043[4] = 0.0;
   out_4966833653285825043[5] = 0.0;
   out_4966833653285825043[6] = 0.0;
   out_4966833653285825043[7] = 0.0;
   out_4966833653285825043[8] = 0.0;
   out_4966833653285825043[9] = 0.0;
   out_4966833653285825043[10] = 0.0;
   out_4966833653285825043[11] = 0.0;
   out_4966833653285825043[12] = 0.0;
   out_4966833653285825043[13] = 0.0;
   out_4966833653285825043[14] = 0.0;
   out_4966833653285825043[15] = 0.0;
   out_4966833653285825043[16] = 0.0;
   out_4966833653285825043[17] = 0.0;
   out_4966833653285825043[18] = 0.0;
   out_4966833653285825043[19] = 1.0;
   out_4966833653285825043[20] = 0.0;
   out_4966833653285825043[21] = 0.0;
   out_4966833653285825043[22] = 0.0;
   out_4966833653285825043[23] = 0.0;
   out_4966833653285825043[24] = 0.0;
   out_4966833653285825043[25] = 0.0;
   out_4966833653285825043[26] = 0.0;
   out_4966833653285825043[27] = 0.0;
   out_4966833653285825043[28] = 0.0;
   out_4966833653285825043[29] = 0.0;
   out_4966833653285825043[30] = 0.0;
   out_4966833653285825043[31] = 0.0;
   out_4966833653285825043[32] = 0.0;
   out_4966833653285825043[33] = 0.0;
   out_4966833653285825043[34] = 0.0;
   out_4966833653285825043[35] = 0.0;
   out_4966833653285825043[36] = 0.0;
   out_4966833653285825043[37] = 0.0;
   out_4966833653285825043[38] = 1.0;
   out_4966833653285825043[39] = 0.0;
   out_4966833653285825043[40] = 0.0;
   out_4966833653285825043[41] = 0.0;
   out_4966833653285825043[42] = 0.0;
   out_4966833653285825043[43] = 0.0;
   out_4966833653285825043[44] = 0.0;
   out_4966833653285825043[45] = 0.0;
   out_4966833653285825043[46] = 0.0;
   out_4966833653285825043[47] = 0.0;
   out_4966833653285825043[48] = 0.0;
   out_4966833653285825043[49] = 0.0;
   out_4966833653285825043[50] = 0.0;
   out_4966833653285825043[51] = 0.0;
   out_4966833653285825043[52] = 0.0;
   out_4966833653285825043[53] = 0.0;
   out_4966833653285825043[54] = 0.0;
   out_4966833653285825043[55] = 0.0;
   out_4966833653285825043[56] = 0.0;
   out_4966833653285825043[57] = 1.0;
   out_4966833653285825043[58] = 0.0;
   out_4966833653285825043[59] = 0.0;
   out_4966833653285825043[60] = 0.0;
   out_4966833653285825043[61] = 0.0;
   out_4966833653285825043[62] = 0.0;
   out_4966833653285825043[63] = 0.0;
   out_4966833653285825043[64] = 0.0;
   out_4966833653285825043[65] = 0.0;
   out_4966833653285825043[66] = 0.0;
   out_4966833653285825043[67] = 0.0;
   out_4966833653285825043[68] = 0.0;
   out_4966833653285825043[69] = 0.0;
   out_4966833653285825043[70] = 0.0;
   out_4966833653285825043[71] = 0.0;
   out_4966833653285825043[72] = 0.0;
   out_4966833653285825043[73] = 0.0;
   out_4966833653285825043[74] = 0.0;
   out_4966833653285825043[75] = 0.0;
   out_4966833653285825043[76] = 1.0;
   out_4966833653285825043[77] = 0.0;
   out_4966833653285825043[78] = 0.0;
   out_4966833653285825043[79] = 0.0;
   out_4966833653285825043[80] = 0.0;
   out_4966833653285825043[81] = 0.0;
   out_4966833653285825043[82] = 0.0;
   out_4966833653285825043[83] = 0.0;
   out_4966833653285825043[84] = 0.0;
   out_4966833653285825043[85] = 0.0;
   out_4966833653285825043[86] = 0.0;
   out_4966833653285825043[87] = 0.0;
   out_4966833653285825043[88] = 0.0;
   out_4966833653285825043[89] = 0.0;
   out_4966833653285825043[90] = 0.0;
   out_4966833653285825043[91] = 0.0;
   out_4966833653285825043[92] = 0.0;
   out_4966833653285825043[93] = 0.0;
   out_4966833653285825043[94] = 0.0;
   out_4966833653285825043[95] = 1.0;
   out_4966833653285825043[96] = 0.0;
   out_4966833653285825043[97] = 0.0;
   out_4966833653285825043[98] = 0.0;
   out_4966833653285825043[99] = 0.0;
   out_4966833653285825043[100] = 0.0;
   out_4966833653285825043[101] = 0.0;
   out_4966833653285825043[102] = 0.0;
   out_4966833653285825043[103] = 0.0;
   out_4966833653285825043[104] = 0.0;
   out_4966833653285825043[105] = 0.0;
   out_4966833653285825043[106] = 0.0;
   out_4966833653285825043[107] = 0.0;
   out_4966833653285825043[108] = 0.0;
   out_4966833653285825043[109] = 0.0;
   out_4966833653285825043[110] = 0.0;
   out_4966833653285825043[111] = 0.0;
   out_4966833653285825043[112] = 0.0;
   out_4966833653285825043[113] = 0.0;
   out_4966833653285825043[114] = 1.0;
   out_4966833653285825043[115] = 0.0;
   out_4966833653285825043[116] = 0.0;
   out_4966833653285825043[117] = 0.0;
   out_4966833653285825043[118] = 0.0;
   out_4966833653285825043[119] = 0.0;
   out_4966833653285825043[120] = 0.0;
   out_4966833653285825043[121] = 0.0;
   out_4966833653285825043[122] = 0.0;
   out_4966833653285825043[123] = 0.0;
   out_4966833653285825043[124] = 0.0;
   out_4966833653285825043[125] = 0.0;
   out_4966833653285825043[126] = 0.0;
   out_4966833653285825043[127] = 0.0;
   out_4966833653285825043[128] = 0.0;
   out_4966833653285825043[129] = 0.0;
   out_4966833653285825043[130] = 0.0;
   out_4966833653285825043[131] = 0.0;
   out_4966833653285825043[132] = 0.0;
   out_4966833653285825043[133] = 1.0;
   out_4966833653285825043[134] = 0.0;
   out_4966833653285825043[135] = 0.0;
   out_4966833653285825043[136] = 0.0;
   out_4966833653285825043[137] = 0.0;
   out_4966833653285825043[138] = 0.0;
   out_4966833653285825043[139] = 0.0;
   out_4966833653285825043[140] = 0.0;
   out_4966833653285825043[141] = 0.0;
   out_4966833653285825043[142] = 0.0;
   out_4966833653285825043[143] = 0.0;
   out_4966833653285825043[144] = 0.0;
   out_4966833653285825043[145] = 0.0;
   out_4966833653285825043[146] = 0.0;
   out_4966833653285825043[147] = 0.0;
   out_4966833653285825043[148] = 0.0;
   out_4966833653285825043[149] = 0.0;
   out_4966833653285825043[150] = 0.0;
   out_4966833653285825043[151] = 0.0;
   out_4966833653285825043[152] = 1.0;
   out_4966833653285825043[153] = 0.0;
   out_4966833653285825043[154] = 0.0;
   out_4966833653285825043[155] = 0.0;
   out_4966833653285825043[156] = 0.0;
   out_4966833653285825043[157] = 0.0;
   out_4966833653285825043[158] = 0.0;
   out_4966833653285825043[159] = 0.0;
   out_4966833653285825043[160] = 0.0;
   out_4966833653285825043[161] = 0.0;
   out_4966833653285825043[162] = 0.0;
   out_4966833653285825043[163] = 0.0;
   out_4966833653285825043[164] = 0.0;
   out_4966833653285825043[165] = 0.0;
   out_4966833653285825043[166] = 0.0;
   out_4966833653285825043[167] = 0.0;
   out_4966833653285825043[168] = 0.0;
   out_4966833653285825043[169] = 0.0;
   out_4966833653285825043[170] = 0.0;
   out_4966833653285825043[171] = 1.0;
   out_4966833653285825043[172] = 0.0;
   out_4966833653285825043[173] = 0.0;
   out_4966833653285825043[174] = 0.0;
   out_4966833653285825043[175] = 0.0;
   out_4966833653285825043[176] = 0.0;
   out_4966833653285825043[177] = 0.0;
   out_4966833653285825043[178] = 0.0;
   out_4966833653285825043[179] = 0.0;
   out_4966833653285825043[180] = 0.0;
   out_4966833653285825043[181] = 0.0;
   out_4966833653285825043[182] = 0.0;
   out_4966833653285825043[183] = 0.0;
   out_4966833653285825043[184] = 0.0;
   out_4966833653285825043[185] = 0.0;
   out_4966833653285825043[186] = 0.0;
   out_4966833653285825043[187] = 0.0;
   out_4966833653285825043[188] = 0.0;
   out_4966833653285825043[189] = 0.0;
   out_4966833653285825043[190] = 1.0;
   out_4966833653285825043[191] = 0.0;
   out_4966833653285825043[192] = 0.0;
   out_4966833653285825043[193] = 0.0;
   out_4966833653285825043[194] = 0.0;
   out_4966833653285825043[195] = 0.0;
   out_4966833653285825043[196] = 0.0;
   out_4966833653285825043[197] = 0.0;
   out_4966833653285825043[198] = 0.0;
   out_4966833653285825043[199] = 0.0;
   out_4966833653285825043[200] = 0.0;
   out_4966833653285825043[201] = 0.0;
   out_4966833653285825043[202] = 0.0;
   out_4966833653285825043[203] = 0.0;
   out_4966833653285825043[204] = 0.0;
   out_4966833653285825043[205] = 0.0;
   out_4966833653285825043[206] = 0.0;
   out_4966833653285825043[207] = 0.0;
   out_4966833653285825043[208] = 0.0;
   out_4966833653285825043[209] = 1.0;
   out_4966833653285825043[210] = 0.0;
   out_4966833653285825043[211] = 0.0;
   out_4966833653285825043[212] = 0.0;
   out_4966833653285825043[213] = 0.0;
   out_4966833653285825043[214] = 0.0;
   out_4966833653285825043[215] = 0.0;
   out_4966833653285825043[216] = 0.0;
   out_4966833653285825043[217] = 0.0;
   out_4966833653285825043[218] = 0.0;
   out_4966833653285825043[219] = 0.0;
   out_4966833653285825043[220] = 0.0;
   out_4966833653285825043[221] = 0.0;
   out_4966833653285825043[222] = 0.0;
   out_4966833653285825043[223] = 0.0;
   out_4966833653285825043[224] = 0.0;
   out_4966833653285825043[225] = 0.0;
   out_4966833653285825043[226] = 0.0;
   out_4966833653285825043[227] = 0.0;
   out_4966833653285825043[228] = 1.0;
   out_4966833653285825043[229] = 0.0;
   out_4966833653285825043[230] = 0.0;
   out_4966833653285825043[231] = 0.0;
   out_4966833653285825043[232] = 0.0;
   out_4966833653285825043[233] = 0.0;
   out_4966833653285825043[234] = 0.0;
   out_4966833653285825043[235] = 0.0;
   out_4966833653285825043[236] = 0.0;
   out_4966833653285825043[237] = 0.0;
   out_4966833653285825043[238] = 0.0;
   out_4966833653285825043[239] = 0.0;
   out_4966833653285825043[240] = 0.0;
   out_4966833653285825043[241] = 0.0;
   out_4966833653285825043[242] = 0.0;
   out_4966833653285825043[243] = 0.0;
   out_4966833653285825043[244] = 0.0;
   out_4966833653285825043[245] = 0.0;
   out_4966833653285825043[246] = 0.0;
   out_4966833653285825043[247] = 1.0;
   out_4966833653285825043[248] = 0.0;
   out_4966833653285825043[249] = 0.0;
   out_4966833653285825043[250] = 0.0;
   out_4966833653285825043[251] = 0.0;
   out_4966833653285825043[252] = 0.0;
   out_4966833653285825043[253] = 0.0;
   out_4966833653285825043[254] = 0.0;
   out_4966833653285825043[255] = 0.0;
   out_4966833653285825043[256] = 0.0;
   out_4966833653285825043[257] = 0.0;
   out_4966833653285825043[258] = 0.0;
   out_4966833653285825043[259] = 0.0;
   out_4966833653285825043[260] = 0.0;
   out_4966833653285825043[261] = 0.0;
   out_4966833653285825043[262] = 0.0;
   out_4966833653285825043[263] = 0.0;
   out_4966833653285825043[264] = 0.0;
   out_4966833653285825043[265] = 0.0;
   out_4966833653285825043[266] = 1.0;
   out_4966833653285825043[267] = 0.0;
   out_4966833653285825043[268] = 0.0;
   out_4966833653285825043[269] = 0.0;
   out_4966833653285825043[270] = 0.0;
   out_4966833653285825043[271] = 0.0;
   out_4966833653285825043[272] = 0.0;
   out_4966833653285825043[273] = 0.0;
   out_4966833653285825043[274] = 0.0;
   out_4966833653285825043[275] = 0.0;
   out_4966833653285825043[276] = 0.0;
   out_4966833653285825043[277] = 0.0;
   out_4966833653285825043[278] = 0.0;
   out_4966833653285825043[279] = 0.0;
   out_4966833653285825043[280] = 0.0;
   out_4966833653285825043[281] = 0.0;
   out_4966833653285825043[282] = 0.0;
   out_4966833653285825043[283] = 0.0;
   out_4966833653285825043[284] = 0.0;
   out_4966833653285825043[285] = 1.0;
   out_4966833653285825043[286] = 0.0;
   out_4966833653285825043[287] = 0.0;
   out_4966833653285825043[288] = 0.0;
   out_4966833653285825043[289] = 0.0;
   out_4966833653285825043[290] = 0.0;
   out_4966833653285825043[291] = 0.0;
   out_4966833653285825043[292] = 0.0;
   out_4966833653285825043[293] = 0.0;
   out_4966833653285825043[294] = 0.0;
   out_4966833653285825043[295] = 0.0;
   out_4966833653285825043[296] = 0.0;
   out_4966833653285825043[297] = 0.0;
   out_4966833653285825043[298] = 0.0;
   out_4966833653285825043[299] = 0.0;
   out_4966833653285825043[300] = 0.0;
   out_4966833653285825043[301] = 0.0;
   out_4966833653285825043[302] = 0.0;
   out_4966833653285825043[303] = 0.0;
   out_4966833653285825043[304] = 1.0;
   out_4966833653285825043[305] = 0.0;
   out_4966833653285825043[306] = 0.0;
   out_4966833653285825043[307] = 0.0;
   out_4966833653285825043[308] = 0.0;
   out_4966833653285825043[309] = 0.0;
   out_4966833653285825043[310] = 0.0;
   out_4966833653285825043[311] = 0.0;
   out_4966833653285825043[312] = 0.0;
   out_4966833653285825043[313] = 0.0;
   out_4966833653285825043[314] = 0.0;
   out_4966833653285825043[315] = 0.0;
   out_4966833653285825043[316] = 0.0;
   out_4966833653285825043[317] = 0.0;
   out_4966833653285825043[318] = 0.0;
   out_4966833653285825043[319] = 0.0;
   out_4966833653285825043[320] = 0.0;
   out_4966833653285825043[321] = 0.0;
   out_4966833653285825043[322] = 0.0;
   out_4966833653285825043[323] = 1.0;
}
void f_fun(double *state, double dt, double *out_6005566551500974118) {
   out_6005566551500974118[0] = atan2((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), -(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]));
   out_6005566551500974118[1] = asin(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]));
   out_6005566551500974118[2] = atan2(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), -(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]));
   out_6005566551500974118[3] = dt*state[12] + state[3];
   out_6005566551500974118[4] = dt*state[13] + state[4];
   out_6005566551500974118[5] = dt*state[14] + state[5];
   out_6005566551500974118[6] = state[6];
   out_6005566551500974118[7] = state[7];
   out_6005566551500974118[8] = state[8];
   out_6005566551500974118[9] = state[9];
   out_6005566551500974118[10] = state[10];
   out_6005566551500974118[11] = state[11];
   out_6005566551500974118[12] = state[12];
   out_6005566551500974118[13] = state[13];
   out_6005566551500974118[14] = state[14];
   out_6005566551500974118[15] = state[15];
   out_6005566551500974118[16] = state[16];
   out_6005566551500974118[17] = state[17];
}
void F_fun(double *state, double dt, double *out_4394437620437030086) {
   out_4394437620437030086[0] = ((-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*cos(state[0])*cos(state[1]) - sin(state[0])*cos(dt*state[6])*cos(dt*state[7])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + ((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*cos(state[0])*cos(state[1]) - sin(dt*state[6])*sin(state[0])*cos(dt*state[7])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4394437620437030086[1] = ((-sin(dt*state[6])*sin(dt*state[8]) - sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*cos(state[1]) - (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*sin(state[1]) - sin(state[1])*cos(dt*state[6])*cos(dt*state[7])*cos(state[0]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*sin(state[1]) + (-sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) + sin(dt*state[8])*cos(dt*state[6]))*cos(state[1]) - sin(dt*state[6])*sin(state[1])*cos(dt*state[7])*cos(state[0]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4394437620437030086[2] = 0;
   out_4394437620437030086[3] = 0;
   out_4394437620437030086[4] = 0;
   out_4394437620437030086[5] = 0;
   out_4394437620437030086[6] = (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(dt*cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*sin(dt*state[8]) - dt*sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-dt*sin(dt*state[6])*cos(dt*state[8]) + dt*sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) - dt*cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (dt*sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4394437620437030086[7] = (-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[6])*sin(dt*state[7])*cos(state[0])*cos(state[1]) + dt*sin(dt*state[6])*sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) - dt*sin(dt*state[6])*sin(state[1])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + (-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))*(-dt*sin(dt*state[7])*cos(dt*state[6])*cos(state[0])*cos(state[1]) + dt*sin(dt*state[8])*sin(state[0])*cos(dt*state[6])*cos(dt*state[7])*cos(state[1]) - dt*sin(state[1])*cos(dt*state[6])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4394437620437030086[8] = ((dt*sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + dt*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (dt*sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]))*(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2)) + ((dt*sin(dt*state[6])*sin(dt*state[8]) + dt*sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (-dt*sin(dt*state[6])*cos(dt*state[8]) + dt*sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]))*(-(sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) + (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) - sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/(pow(-(sin(dt*state[6])*sin(dt*state[8]) + sin(dt*state[7])*cos(dt*state[6])*cos(dt*state[8]))*sin(state[1]) + (-sin(dt*state[6])*cos(dt*state[8]) + sin(dt*state[7])*sin(dt*state[8])*cos(dt*state[6]))*sin(state[0])*cos(state[1]) + cos(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2) + pow((sin(dt*state[6])*sin(dt*state[7])*sin(dt*state[8]) + cos(dt*state[6])*cos(dt*state[8]))*sin(state[0])*cos(state[1]) - (sin(dt*state[6])*sin(dt*state[7])*cos(dt*state[8]) - sin(dt*state[8])*cos(dt*state[6]))*sin(state[1]) + sin(dt*state[6])*cos(dt*state[7])*cos(state[0])*cos(state[1]), 2));
   out_4394437620437030086[9] = 0;
   out_4394437620437030086[10] = 0;
   out_4394437620437030086[11] = 0;
   out_4394437620437030086[12] = 0;
   out_4394437620437030086[13] = 0;
   out_4394437620437030086[14] = 0;
   out_4394437620437030086[15] = 0;
   out_4394437620437030086[16] = 0;
   out_4394437620437030086[17] = 0;
   out_4394437620437030086[18] = (-sin(dt*state[7])*sin(state[0])*cos(state[1]) - sin(dt*state[8])*cos(dt*state[7])*cos(state[0])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4394437620437030086[19] = (-sin(dt*state[7])*sin(state[1])*cos(state[0]) + sin(dt*state[8])*sin(state[0])*sin(state[1])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4394437620437030086[20] = 0;
   out_4394437620437030086[21] = 0;
   out_4394437620437030086[22] = 0;
   out_4394437620437030086[23] = 0;
   out_4394437620437030086[24] = 0;
   out_4394437620437030086[25] = (dt*sin(dt*state[7])*sin(dt*state[8])*sin(state[0])*cos(state[1]) - dt*sin(dt*state[7])*sin(state[1])*cos(dt*state[8]) + dt*cos(dt*state[7])*cos(state[0])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4394437620437030086[26] = (-dt*sin(dt*state[8])*sin(state[1])*cos(dt*state[7]) - dt*sin(state[0])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/sqrt(1 - pow(sin(dt*state[7])*cos(state[0])*cos(state[1]) - sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1]) + sin(state[1])*cos(dt*state[7])*cos(dt*state[8]), 2));
   out_4394437620437030086[27] = 0;
   out_4394437620437030086[28] = 0;
   out_4394437620437030086[29] = 0;
   out_4394437620437030086[30] = 0;
   out_4394437620437030086[31] = 0;
   out_4394437620437030086[32] = 0;
   out_4394437620437030086[33] = 0;
   out_4394437620437030086[34] = 0;
   out_4394437620437030086[35] = 0;
   out_4394437620437030086[36] = ((sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[7]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[7]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4394437620437030086[37] = (-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(-sin(dt*state[7])*sin(state[2])*cos(state[0])*cos(state[1]) + sin(dt*state[8])*sin(state[0])*sin(state[2])*cos(dt*state[7])*cos(state[1]) - sin(state[1])*sin(state[2])*cos(dt*state[7])*cos(dt*state[8]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*(-sin(dt*state[7])*cos(state[0])*cos(state[1])*cos(state[2]) + sin(dt*state[8])*sin(state[0])*cos(dt*state[7])*cos(state[1])*cos(state[2]) - sin(state[1])*cos(dt*state[7])*cos(dt*state[8])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4394437620437030086[38] = ((-sin(state[0])*sin(state[2]) - sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (-sin(state[0])*sin(state[1])*sin(state[2]) - cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4394437620437030086[39] = 0;
   out_4394437620437030086[40] = 0;
   out_4394437620437030086[41] = 0;
   out_4394437620437030086[42] = 0;
   out_4394437620437030086[43] = (-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))*(dt*(sin(state[0])*cos(state[2]) - sin(state[1])*sin(state[2])*cos(state[0]))*cos(dt*state[7]) - dt*(sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[7])*sin(dt*state[8]) - dt*sin(dt*state[7])*sin(state[2])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + ((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))*(dt*(-sin(state[0])*sin(state[2]) - sin(state[1])*cos(state[0])*cos(state[2]))*cos(dt*state[7]) - dt*(sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[7])*sin(dt*state[8]) - dt*sin(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4394437620437030086[44] = (dt*(sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*cos(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*sin(state[2])*cos(dt*state[7])*cos(state[1]))*(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2)) + (dt*(sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*cos(dt*state[7])*cos(dt*state[8]) - dt*sin(dt*state[8])*cos(dt*state[7])*cos(state[1])*cos(state[2]))*((-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) - (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) - sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]))/(pow(-(sin(state[0])*sin(state[2]) + sin(state[1])*cos(state[0])*cos(state[2]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*cos(state[2]) - sin(state[2])*cos(state[0]))*sin(dt*state[8])*cos(dt*state[7]) + cos(dt*state[7])*cos(dt*state[8])*cos(state[1])*cos(state[2]), 2) + pow(-(-sin(state[0])*cos(state[2]) + sin(state[1])*sin(state[2])*cos(state[0]))*sin(dt*state[7]) + (sin(state[0])*sin(state[1])*sin(state[2]) + cos(state[0])*cos(state[2]))*sin(dt*state[8])*cos(dt*state[7]) + sin(state[2])*cos(dt*state[7])*cos(dt*state[8])*cos(state[1]), 2));
   out_4394437620437030086[45] = 0;
   out_4394437620437030086[46] = 0;
   out_4394437620437030086[47] = 0;
   out_4394437620437030086[48] = 0;
   out_4394437620437030086[49] = 0;
   out_4394437620437030086[50] = 0;
   out_4394437620437030086[51] = 0;
   out_4394437620437030086[52] = 0;
   out_4394437620437030086[53] = 0;
   out_4394437620437030086[54] = 0;
   out_4394437620437030086[55] = 0;
   out_4394437620437030086[56] = 0;
   out_4394437620437030086[57] = 1;
   out_4394437620437030086[58] = 0;
   out_4394437620437030086[59] = 0;
   out_4394437620437030086[60] = 0;
   out_4394437620437030086[61] = 0;
   out_4394437620437030086[62] = 0;
   out_4394437620437030086[63] = 0;
   out_4394437620437030086[64] = 0;
   out_4394437620437030086[65] = 0;
   out_4394437620437030086[66] = dt;
   out_4394437620437030086[67] = 0;
   out_4394437620437030086[68] = 0;
   out_4394437620437030086[69] = 0;
   out_4394437620437030086[70] = 0;
   out_4394437620437030086[71] = 0;
   out_4394437620437030086[72] = 0;
   out_4394437620437030086[73] = 0;
   out_4394437620437030086[74] = 0;
   out_4394437620437030086[75] = 0;
   out_4394437620437030086[76] = 1;
   out_4394437620437030086[77] = 0;
   out_4394437620437030086[78] = 0;
   out_4394437620437030086[79] = 0;
   out_4394437620437030086[80] = 0;
   out_4394437620437030086[81] = 0;
   out_4394437620437030086[82] = 0;
   out_4394437620437030086[83] = 0;
   out_4394437620437030086[84] = 0;
   out_4394437620437030086[85] = dt;
   out_4394437620437030086[86] = 0;
   out_4394437620437030086[87] = 0;
   out_4394437620437030086[88] = 0;
   out_4394437620437030086[89] = 0;
   out_4394437620437030086[90] = 0;
   out_4394437620437030086[91] = 0;
   out_4394437620437030086[92] = 0;
   out_4394437620437030086[93] = 0;
   out_4394437620437030086[94] = 0;
   out_4394437620437030086[95] = 1;
   out_4394437620437030086[96] = 0;
   out_4394437620437030086[97] = 0;
   out_4394437620437030086[98] = 0;
   out_4394437620437030086[99] = 0;
   out_4394437620437030086[100] = 0;
   out_4394437620437030086[101] = 0;
   out_4394437620437030086[102] = 0;
   out_4394437620437030086[103] = 0;
   out_4394437620437030086[104] = dt;
   out_4394437620437030086[105] = 0;
   out_4394437620437030086[106] = 0;
   out_4394437620437030086[107] = 0;
   out_4394437620437030086[108] = 0;
   out_4394437620437030086[109] = 0;
   out_4394437620437030086[110] = 0;
   out_4394437620437030086[111] = 0;
   out_4394437620437030086[112] = 0;
   out_4394437620437030086[113] = 0;
   out_4394437620437030086[114] = 1;
   out_4394437620437030086[115] = 0;
   out_4394437620437030086[116] = 0;
   out_4394437620437030086[117] = 0;
   out_4394437620437030086[118] = 0;
   out_4394437620437030086[119] = 0;
   out_4394437620437030086[120] = 0;
   out_4394437620437030086[121] = 0;
   out_4394437620437030086[122] = 0;
   out_4394437620437030086[123] = 0;
   out_4394437620437030086[124] = 0;
   out_4394437620437030086[125] = 0;
   out_4394437620437030086[126] = 0;
   out_4394437620437030086[127] = 0;
   out_4394437620437030086[128] = 0;
   out_4394437620437030086[129] = 0;
   out_4394437620437030086[130] = 0;
   out_4394437620437030086[131] = 0;
   out_4394437620437030086[132] = 0;
   out_4394437620437030086[133] = 1;
   out_4394437620437030086[134] = 0;
   out_4394437620437030086[135] = 0;
   out_4394437620437030086[136] = 0;
   out_4394437620437030086[137] = 0;
   out_4394437620437030086[138] = 0;
   out_4394437620437030086[139] = 0;
   out_4394437620437030086[140] = 0;
   out_4394437620437030086[141] = 0;
   out_4394437620437030086[142] = 0;
   out_4394437620437030086[143] = 0;
   out_4394437620437030086[144] = 0;
   out_4394437620437030086[145] = 0;
   out_4394437620437030086[146] = 0;
   out_4394437620437030086[147] = 0;
   out_4394437620437030086[148] = 0;
   out_4394437620437030086[149] = 0;
   out_4394437620437030086[150] = 0;
   out_4394437620437030086[151] = 0;
   out_4394437620437030086[152] = 1;
   out_4394437620437030086[153] = 0;
   out_4394437620437030086[154] = 0;
   out_4394437620437030086[155] = 0;
   out_4394437620437030086[156] = 0;
   out_4394437620437030086[157] = 0;
   out_4394437620437030086[158] = 0;
   out_4394437620437030086[159] = 0;
   out_4394437620437030086[160] = 0;
   out_4394437620437030086[161] = 0;
   out_4394437620437030086[162] = 0;
   out_4394437620437030086[163] = 0;
   out_4394437620437030086[164] = 0;
   out_4394437620437030086[165] = 0;
   out_4394437620437030086[166] = 0;
   out_4394437620437030086[167] = 0;
   out_4394437620437030086[168] = 0;
   out_4394437620437030086[169] = 0;
   out_4394437620437030086[170] = 0;
   out_4394437620437030086[171] = 1;
   out_4394437620437030086[172] = 0;
   out_4394437620437030086[173] = 0;
   out_4394437620437030086[174] = 0;
   out_4394437620437030086[175] = 0;
   out_4394437620437030086[176] = 0;
   out_4394437620437030086[177] = 0;
   out_4394437620437030086[178] = 0;
   out_4394437620437030086[179] = 0;
   out_4394437620437030086[180] = 0;
   out_4394437620437030086[181] = 0;
   out_4394437620437030086[182] = 0;
   out_4394437620437030086[183] = 0;
   out_4394437620437030086[184] = 0;
   out_4394437620437030086[185] = 0;
   out_4394437620437030086[186] = 0;
   out_4394437620437030086[187] = 0;
   out_4394437620437030086[188] = 0;
   out_4394437620437030086[189] = 0;
   out_4394437620437030086[190] = 1;
   out_4394437620437030086[191] = 0;
   out_4394437620437030086[192] = 0;
   out_4394437620437030086[193] = 0;
   out_4394437620437030086[194] = 0;
   out_4394437620437030086[195] = 0;
   out_4394437620437030086[196] = 0;
   out_4394437620437030086[197] = 0;
   out_4394437620437030086[198] = 0;
   out_4394437620437030086[199] = 0;
   out_4394437620437030086[200] = 0;
   out_4394437620437030086[201] = 0;
   out_4394437620437030086[202] = 0;
   out_4394437620437030086[203] = 0;
   out_4394437620437030086[204] = 0;
   out_4394437620437030086[205] = 0;
   out_4394437620437030086[206] = 0;
   out_4394437620437030086[207] = 0;
   out_4394437620437030086[208] = 0;
   out_4394437620437030086[209] = 1;
   out_4394437620437030086[210] = 0;
   out_4394437620437030086[211] = 0;
   out_4394437620437030086[212] = 0;
   out_4394437620437030086[213] = 0;
   out_4394437620437030086[214] = 0;
   out_4394437620437030086[215] = 0;
   out_4394437620437030086[216] = 0;
   out_4394437620437030086[217] = 0;
   out_4394437620437030086[218] = 0;
   out_4394437620437030086[219] = 0;
   out_4394437620437030086[220] = 0;
   out_4394437620437030086[221] = 0;
   out_4394437620437030086[222] = 0;
   out_4394437620437030086[223] = 0;
   out_4394437620437030086[224] = 0;
   out_4394437620437030086[225] = 0;
   out_4394437620437030086[226] = 0;
   out_4394437620437030086[227] = 0;
   out_4394437620437030086[228] = 1;
   out_4394437620437030086[229] = 0;
   out_4394437620437030086[230] = 0;
   out_4394437620437030086[231] = 0;
   out_4394437620437030086[232] = 0;
   out_4394437620437030086[233] = 0;
   out_4394437620437030086[234] = 0;
   out_4394437620437030086[235] = 0;
   out_4394437620437030086[236] = 0;
   out_4394437620437030086[237] = 0;
   out_4394437620437030086[238] = 0;
   out_4394437620437030086[239] = 0;
   out_4394437620437030086[240] = 0;
   out_4394437620437030086[241] = 0;
   out_4394437620437030086[242] = 0;
   out_4394437620437030086[243] = 0;
   out_4394437620437030086[244] = 0;
   out_4394437620437030086[245] = 0;
   out_4394437620437030086[246] = 0;
   out_4394437620437030086[247] = 1;
   out_4394437620437030086[248] = 0;
   out_4394437620437030086[249] = 0;
   out_4394437620437030086[250] = 0;
   out_4394437620437030086[251] = 0;
   out_4394437620437030086[252] = 0;
   out_4394437620437030086[253] = 0;
   out_4394437620437030086[254] = 0;
   out_4394437620437030086[255] = 0;
   out_4394437620437030086[256] = 0;
   out_4394437620437030086[257] = 0;
   out_4394437620437030086[258] = 0;
   out_4394437620437030086[259] = 0;
   out_4394437620437030086[260] = 0;
   out_4394437620437030086[261] = 0;
   out_4394437620437030086[262] = 0;
   out_4394437620437030086[263] = 0;
   out_4394437620437030086[264] = 0;
   out_4394437620437030086[265] = 0;
   out_4394437620437030086[266] = 1;
   out_4394437620437030086[267] = 0;
   out_4394437620437030086[268] = 0;
   out_4394437620437030086[269] = 0;
   out_4394437620437030086[270] = 0;
   out_4394437620437030086[271] = 0;
   out_4394437620437030086[272] = 0;
   out_4394437620437030086[273] = 0;
   out_4394437620437030086[274] = 0;
   out_4394437620437030086[275] = 0;
   out_4394437620437030086[276] = 0;
   out_4394437620437030086[277] = 0;
   out_4394437620437030086[278] = 0;
   out_4394437620437030086[279] = 0;
   out_4394437620437030086[280] = 0;
   out_4394437620437030086[281] = 0;
   out_4394437620437030086[282] = 0;
   out_4394437620437030086[283] = 0;
   out_4394437620437030086[284] = 0;
   out_4394437620437030086[285] = 1;
   out_4394437620437030086[286] = 0;
   out_4394437620437030086[287] = 0;
   out_4394437620437030086[288] = 0;
   out_4394437620437030086[289] = 0;
   out_4394437620437030086[290] = 0;
   out_4394437620437030086[291] = 0;
   out_4394437620437030086[292] = 0;
   out_4394437620437030086[293] = 0;
   out_4394437620437030086[294] = 0;
   out_4394437620437030086[295] = 0;
   out_4394437620437030086[296] = 0;
   out_4394437620437030086[297] = 0;
   out_4394437620437030086[298] = 0;
   out_4394437620437030086[299] = 0;
   out_4394437620437030086[300] = 0;
   out_4394437620437030086[301] = 0;
   out_4394437620437030086[302] = 0;
   out_4394437620437030086[303] = 0;
   out_4394437620437030086[304] = 1;
   out_4394437620437030086[305] = 0;
   out_4394437620437030086[306] = 0;
   out_4394437620437030086[307] = 0;
   out_4394437620437030086[308] = 0;
   out_4394437620437030086[309] = 0;
   out_4394437620437030086[310] = 0;
   out_4394437620437030086[311] = 0;
   out_4394437620437030086[312] = 0;
   out_4394437620437030086[313] = 0;
   out_4394437620437030086[314] = 0;
   out_4394437620437030086[315] = 0;
   out_4394437620437030086[316] = 0;
   out_4394437620437030086[317] = 0;
   out_4394437620437030086[318] = 0;
   out_4394437620437030086[319] = 0;
   out_4394437620437030086[320] = 0;
   out_4394437620437030086[321] = 0;
   out_4394437620437030086[322] = 0;
   out_4394437620437030086[323] = 1;
}
void h_4(double *state, double *unused, double *out_3216286549444932287) {
   out_3216286549444932287[0] = state[6] + state[9];
   out_3216286549444932287[1] = state[7] + state[10];
   out_3216286549444932287[2] = state[8] + state[11];
}
void H_4(double *state, double *unused, double *out_8738640863129732615) {
   out_8738640863129732615[0] = 0;
   out_8738640863129732615[1] = 0;
   out_8738640863129732615[2] = 0;
   out_8738640863129732615[3] = 0;
   out_8738640863129732615[4] = 0;
   out_8738640863129732615[5] = 0;
   out_8738640863129732615[6] = 1;
   out_8738640863129732615[7] = 0;
   out_8738640863129732615[8] = 0;
   out_8738640863129732615[9] = 1;
   out_8738640863129732615[10] = 0;
   out_8738640863129732615[11] = 0;
   out_8738640863129732615[12] = 0;
   out_8738640863129732615[13] = 0;
   out_8738640863129732615[14] = 0;
   out_8738640863129732615[15] = 0;
   out_8738640863129732615[16] = 0;
   out_8738640863129732615[17] = 0;
   out_8738640863129732615[18] = 0;
   out_8738640863129732615[19] = 0;
   out_8738640863129732615[20] = 0;
   out_8738640863129732615[21] = 0;
   out_8738640863129732615[22] = 0;
   out_8738640863129732615[23] = 0;
   out_8738640863129732615[24] = 0;
   out_8738640863129732615[25] = 1;
   out_8738640863129732615[26] = 0;
   out_8738640863129732615[27] = 0;
   out_8738640863129732615[28] = 1;
   out_8738640863129732615[29] = 0;
   out_8738640863129732615[30] = 0;
   out_8738640863129732615[31] = 0;
   out_8738640863129732615[32] = 0;
   out_8738640863129732615[33] = 0;
   out_8738640863129732615[34] = 0;
   out_8738640863129732615[35] = 0;
   out_8738640863129732615[36] = 0;
   out_8738640863129732615[37] = 0;
   out_8738640863129732615[38] = 0;
   out_8738640863129732615[39] = 0;
   out_8738640863129732615[40] = 0;
   out_8738640863129732615[41] = 0;
   out_8738640863129732615[42] = 0;
   out_8738640863129732615[43] = 0;
   out_8738640863129732615[44] = 1;
   out_8738640863129732615[45] = 0;
   out_8738640863129732615[46] = 0;
   out_8738640863129732615[47] = 1;
   out_8738640863129732615[48] = 0;
   out_8738640863129732615[49] = 0;
   out_8738640863129732615[50] = 0;
   out_8738640863129732615[51] = 0;
   out_8738640863129732615[52] = 0;
   out_8738640863129732615[53] = 0;
}
void h_10(double *state, double *unused, double *out_1485295377563256003) {
   out_1485295377563256003[0] = 9.8100000000000005*sin(state[1]) - state[4]*state[8] + state[5]*state[7] + state[12] + state[15];
   out_1485295377563256003[1] = -9.8100000000000005*sin(state[0])*cos(state[1]) + state[3]*state[8] - state[5]*state[6] + state[13] + state[16];
   out_1485295377563256003[2] = -9.8100000000000005*cos(state[0])*cos(state[1]) - state[3]*state[7] + state[4]*state[6] + state[14] + state[17];
}
void H_10(double *state, double *unused, double *out_2798469991907288497) {
   out_2798469991907288497[0] = 0;
   out_2798469991907288497[1] = 9.8100000000000005*cos(state[1]);
   out_2798469991907288497[2] = 0;
   out_2798469991907288497[3] = 0;
   out_2798469991907288497[4] = -state[8];
   out_2798469991907288497[5] = state[7];
   out_2798469991907288497[6] = 0;
   out_2798469991907288497[7] = state[5];
   out_2798469991907288497[8] = -state[4];
   out_2798469991907288497[9] = 0;
   out_2798469991907288497[10] = 0;
   out_2798469991907288497[11] = 0;
   out_2798469991907288497[12] = 1;
   out_2798469991907288497[13] = 0;
   out_2798469991907288497[14] = 0;
   out_2798469991907288497[15] = 1;
   out_2798469991907288497[16] = 0;
   out_2798469991907288497[17] = 0;
   out_2798469991907288497[18] = -9.8100000000000005*cos(state[0])*cos(state[1]);
   out_2798469991907288497[19] = 9.8100000000000005*sin(state[0])*sin(state[1]);
   out_2798469991907288497[20] = 0;
   out_2798469991907288497[21] = state[8];
   out_2798469991907288497[22] = 0;
   out_2798469991907288497[23] = -state[6];
   out_2798469991907288497[24] = -state[5];
   out_2798469991907288497[25] = 0;
   out_2798469991907288497[26] = state[3];
   out_2798469991907288497[27] = 0;
   out_2798469991907288497[28] = 0;
   out_2798469991907288497[29] = 0;
   out_2798469991907288497[30] = 0;
   out_2798469991907288497[31] = 1;
   out_2798469991907288497[32] = 0;
   out_2798469991907288497[33] = 0;
   out_2798469991907288497[34] = 1;
   out_2798469991907288497[35] = 0;
   out_2798469991907288497[36] = 9.8100000000000005*sin(state[0])*cos(state[1]);
   out_2798469991907288497[37] = 9.8100000000000005*sin(state[1])*cos(state[0]);
   out_2798469991907288497[38] = 0;
   out_2798469991907288497[39] = -state[7];
   out_2798469991907288497[40] = state[6];
   out_2798469991907288497[41] = 0;
   out_2798469991907288497[42] = state[4];
   out_2798469991907288497[43] = -state[3];
   out_2798469991907288497[44] = 0;
   out_2798469991907288497[45] = 0;
   out_2798469991907288497[46] = 0;
   out_2798469991907288497[47] = 0;
   out_2798469991907288497[48] = 0;
   out_2798469991907288497[49] = 0;
   out_2798469991907288497[50] = 1;
   out_2798469991907288497[51] = 0;
   out_2798469991907288497[52] = 0;
   out_2798469991907288497[53] = 1;
}
void h_13(double *state, double *unused, double *out_3056419184435093224) {
   out_3056419184435093224[0] = state[3];
   out_3056419184435093224[1] = state[4];
   out_3056419184435093224[2] = state[5];
}
void H_13(double *state, double *unused, double *out_2097472002263118072) {
   out_2097472002263118072[0] = 0;
   out_2097472002263118072[1] = 0;
   out_2097472002263118072[2] = 0;
   out_2097472002263118072[3] = 1;
   out_2097472002263118072[4] = 0;
   out_2097472002263118072[5] = 0;
   out_2097472002263118072[6] = 0;
   out_2097472002263118072[7] = 0;
   out_2097472002263118072[8] = 0;
   out_2097472002263118072[9] = 0;
   out_2097472002263118072[10] = 0;
   out_2097472002263118072[11] = 0;
   out_2097472002263118072[12] = 0;
   out_2097472002263118072[13] = 0;
   out_2097472002263118072[14] = 0;
   out_2097472002263118072[15] = 0;
   out_2097472002263118072[16] = 0;
   out_2097472002263118072[17] = 0;
   out_2097472002263118072[18] = 0;
   out_2097472002263118072[19] = 0;
   out_2097472002263118072[20] = 0;
   out_2097472002263118072[21] = 0;
   out_2097472002263118072[22] = 1;
   out_2097472002263118072[23] = 0;
   out_2097472002263118072[24] = 0;
   out_2097472002263118072[25] = 0;
   out_2097472002263118072[26] = 0;
   out_2097472002263118072[27] = 0;
   out_2097472002263118072[28] = 0;
   out_2097472002263118072[29] = 0;
   out_2097472002263118072[30] = 0;
   out_2097472002263118072[31] = 0;
   out_2097472002263118072[32] = 0;
   out_2097472002263118072[33] = 0;
   out_2097472002263118072[34] = 0;
   out_2097472002263118072[35] = 0;
   out_2097472002263118072[36] = 0;
   out_2097472002263118072[37] = 0;
   out_2097472002263118072[38] = 0;
   out_2097472002263118072[39] = 0;
   out_2097472002263118072[40] = 0;
   out_2097472002263118072[41] = 1;
   out_2097472002263118072[42] = 0;
   out_2097472002263118072[43] = 0;
   out_2097472002263118072[44] = 0;
   out_2097472002263118072[45] = 0;
   out_2097472002263118072[46] = 0;
   out_2097472002263118072[47] = 0;
   out_2097472002263118072[48] = 0;
   out_2097472002263118072[49] = 0;
   out_2097472002263118072[50] = 0;
   out_2097472002263118072[51] = 0;
   out_2097472002263118072[52] = 0;
   out_2097472002263118072[53] = 0;
}
void h_14(double *state, double *unused, double *out_5466532981860171350) {
   out_5466532981860171350[0] = state[6];
   out_5466532981860171350[1] = state[7];
   out_5466532981860171350[2] = state[8];
}
void H_14(double *state, double *unused, double *out_5655852430834360319) {
   out_5655852430834360319[0] = 0;
   out_5655852430834360319[1] = 0;
   out_5655852430834360319[2] = 0;
   out_5655852430834360319[3] = 0;
   out_5655852430834360319[4] = 0;
   out_5655852430834360319[5] = 0;
   out_5655852430834360319[6] = 1;
   out_5655852430834360319[7] = 0;
   out_5655852430834360319[8] = 0;
   out_5655852430834360319[9] = 0;
   out_5655852430834360319[10] = 0;
   out_5655852430834360319[11] = 0;
   out_5655852430834360319[12] = 0;
   out_5655852430834360319[13] = 0;
   out_5655852430834360319[14] = 0;
   out_5655852430834360319[15] = 0;
   out_5655852430834360319[16] = 0;
   out_5655852430834360319[17] = 0;
   out_5655852430834360319[18] = 0;
   out_5655852430834360319[19] = 0;
   out_5655852430834360319[20] = 0;
   out_5655852430834360319[21] = 0;
   out_5655852430834360319[22] = 0;
   out_5655852430834360319[23] = 0;
   out_5655852430834360319[24] = 0;
   out_5655852430834360319[25] = 1;
   out_5655852430834360319[26] = 0;
   out_5655852430834360319[27] = 0;
   out_5655852430834360319[28] = 0;
   out_5655852430834360319[29] = 0;
   out_5655852430834360319[30] = 0;
   out_5655852430834360319[31] = 0;
   out_5655852430834360319[32] = 0;
   out_5655852430834360319[33] = 0;
   out_5655852430834360319[34] = 0;
   out_5655852430834360319[35] = 0;
   out_5655852430834360319[36] = 0;
   out_5655852430834360319[37] = 0;
   out_5655852430834360319[38] = 0;
   out_5655852430834360319[39] = 0;
   out_5655852430834360319[40] = 0;
   out_5655852430834360319[41] = 0;
   out_5655852430834360319[42] = 0;
   out_5655852430834360319[43] = 0;
   out_5655852430834360319[44] = 1;
   out_5655852430834360319[45] = 0;
   out_5655852430834360319[46] = 0;
   out_5655852430834360319[47] = 0;
   out_5655852430834360319[48] = 0;
   out_5655852430834360319[49] = 0;
   out_5655852430834360319[50] = 0;
   out_5655852430834360319[51] = 0;
   out_5655852430834360319[52] = 0;
   out_5655852430834360319[53] = 0;
}
#include <eigen3/Eigen/Dense>
#include <iostream>

typedef Eigen::Matrix<double, DIM, DIM, Eigen::RowMajor> DDM;
typedef Eigen::Matrix<double, EDIM, EDIM, Eigen::RowMajor> EEM;
typedef Eigen::Matrix<double, DIM, EDIM, Eigen::RowMajor> DEM;

void predict(double *in_x, double *in_P, double *in_Q, double dt) {
  typedef Eigen::Matrix<double, MEDIM, MEDIM, Eigen::RowMajor> RRM;

  double nx[DIM] = {0};
  double in_F[EDIM*EDIM] = {0};

  // functions from sympy
  f_fun(in_x, dt, nx);
  F_fun(in_x, dt, in_F);


  EEM F(in_F);
  EEM P(in_P);
  EEM Q(in_Q);

  RRM F_main = F.topLeftCorner(MEDIM, MEDIM);
  P.topLeftCorner(MEDIM, MEDIM) = (F_main * P.topLeftCorner(MEDIM, MEDIM)) * F_main.transpose();
  P.topRightCorner(MEDIM, EDIM - MEDIM) = F_main * P.topRightCorner(MEDIM, EDIM - MEDIM);
  P.bottomLeftCorner(EDIM - MEDIM, MEDIM) = P.bottomLeftCorner(EDIM - MEDIM, MEDIM) * F_main.transpose();

  P = P + dt*Q;

  // copy out state
  memcpy(in_x, nx, DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
}

// note: extra_args dim only correct when null space projecting
// otherwise 1
template <int ZDIM, int EADIM, bool MAHA_TEST>
void update(double *in_x, double *in_P, Hfun h_fun, Hfun H_fun, Hfun Hea_fun, double *in_z, double *in_R, double *in_ea, double MAHA_THRESHOLD) {
  typedef Eigen::Matrix<double, ZDIM, ZDIM, Eigen::RowMajor> ZZM;
  typedef Eigen::Matrix<double, ZDIM, DIM, Eigen::RowMajor> ZDM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, EDIM, Eigen::RowMajor> XEM;
  //typedef Eigen::Matrix<double, EDIM, ZDIM, Eigen::RowMajor> EZM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, 1> X1M;
  typedef Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> XXM;

  double in_hx[ZDIM] = {0};
  double in_H[ZDIM * DIM] = {0};
  double in_H_mod[EDIM * DIM] = {0};
  double delta_x[EDIM] = {0};
  double x_new[DIM] = {0};


  // state x, P
  Eigen::Matrix<double, ZDIM, 1> z(in_z);
  EEM P(in_P);
  ZZM pre_R(in_R);

  // functions from sympy
  h_fun(in_x, in_ea, in_hx);
  H_fun(in_x, in_ea, in_H);
  ZDM pre_H(in_H);

  // get y (y = z - hx)
  Eigen::Matrix<double, ZDIM, 1> pre_y(in_hx); pre_y = z - pre_y;
  X1M y; XXM H; XXM R;
  if (Hea_fun){
    typedef Eigen::Matrix<double, ZDIM, EADIM, Eigen::RowMajor> ZAM;
    double in_Hea[ZDIM * EADIM] = {0};
    Hea_fun(in_x, in_ea, in_Hea);
    ZAM Hea(in_Hea);
    XXM A = Hea.transpose().fullPivLu().kernel();


    y = A.transpose() * pre_y;
    H = A.transpose() * pre_H;
    R = A.transpose() * pre_R * A;
  } else {
    y = pre_y;
    H = pre_H;
    R = pre_R;
  }
  // get modified H
  H_mod_fun(in_x, in_H_mod);
  DEM H_mod(in_H_mod);
  XEM H_err = H * H_mod;

  // Do mahalobis distance test
  if (MAHA_TEST){
    XXM a = (H_err * P * H_err.transpose() + R).inverse();
    double maha_dist = y.transpose() * a * y;
    if (maha_dist > MAHA_THRESHOLD){
      R = 1.0e16 * R;
    }
  }

  // Outlier resilient weighting
  double weight = 1;//(1.5)/(1 + y.squaredNorm()/R.sum());

  // kalman gains and I_KH
  XXM S = ((H_err * P) * H_err.transpose()) + R/weight;
  XEM KT = S.fullPivLu().solve(H_err * P.transpose());
  //EZM K = KT.transpose(); TODO: WHY DOES THIS NOT COMPILE?
  //EZM K = S.fullPivLu().solve(H_err * P.transpose()).transpose();
  //std::cout << "Here is the matrix rot:\n" << K << std::endl;
  EEM I_KH = Eigen::Matrix<double, EDIM, EDIM>::Identity() - (KT.transpose() * H_err);

  // update state by injecting dx
  Eigen::Matrix<double, EDIM, 1> dx(delta_x);
  dx  = (KT.transpose() * y);
  memcpy(delta_x, dx.data(), EDIM * sizeof(double));
  err_fun(in_x, delta_x, x_new);
  Eigen::Matrix<double, DIM, 1> x(x_new);

  // update cov
  P = ((I_KH * P) * I_KH.transpose()) + ((KT.transpose() * R) * KT);

  // copy out state
  memcpy(in_x, x.data(), DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
  memcpy(in_z, y.data(), y.rows() * sizeof(double));
}




}
extern "C" {

void pose_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_4, H_4, NULL, in_z, in_R, in_ea, MAHA_THRESH_4);
}
void pose_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_10, H_10, NULL, in_z, in_R, in_ea, MAHA_THRESH_10);
}
void pose_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_13, H_13, NULL, in_z, in_R, in_ea, MAHA_THRESH_13);
}
void pose_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<3, 3, 0>(in_x, in_P, h_14, H_14, NULL, in_z, in_R, in_ea, MAHA_THRESH_14);
}
void pose_err_fun(double *nom_x, double *delta_x, double *out_6931681367023696577) {
  err_fun(nom_x, delta_x, out_6931681367023696577);
}
void pose_inv_err_fun(double *nom_x, double *true_x, double *out_2102722400985648564) {
  inv_err_fun(nom_x, true_x, out_2102722400985648564);
}
void pose_H_mod_fun(double *state, double *out_4966833653285825043) {
  H_mod_fun(state, out_4966833653285825043);
}
void pose_f_fun(double *state, double dt, double *out_6005566551500974118) {
  f_fun(state,  dt, out_6005566551500974118);
}
void pose_F_fun(double *state, double dt, double *out_4394437620437030086) {
  F_fun(state,  dt, out_4394437620437030086);
}
void pose_h_4(double *state, double *unused, double *out_3216286549444932287) {
  h_4(state, unused, out_3216286549444932287);
}
void pose_H_4(double *state, double *unused, double *out_8738640863129732615) {
  H_4(state, unused, out_8738640863129732615);
}
void pose_h_10(double *state, double *unused, double *out_1485295377563256003) {
  h_10(state, unused, out_1485295377563256003);
}
void pose_H_10(double *state, double *unused, double *out_2798469991907288497) {
  H_10(state, unused, out_2798469991907288497);
}
void pose_h_13(double *state, double *unused, double *out_3056419184435093224) {
  h_13(state, unused, out_3056419184435093224);
}
void pose_H_13(double *state, double *unused, double *out_2097472002263118072) {
  H_13(state, unused, out_2097472002263118072);
}
void pose_h_14(double *state, double *unused, double *out_5466532981860171350) {
  h_14(state, unused, out_5466532981860171350);
}
void pose_H_14(double *state, double *unused, double *out_5655852430834360319) {
  H_14(state, unused, out_5655852430834360319);
}
void pose_predict(double *in_x, double *in_P, double *in_Q, double dt) {
  predict(in_x, in_P, in_Q, dt);
}
}

const EKF pose = {
  .name = "pose",
  .kinds = { 4, 10, 13, 14 },
  .feature_kinds = {  },
  .f_fun = pose_f_fun,
  .F_fun = pose_F_fun,
  .err_fun = pose_err_fun,
  .inv_err_fun = pose_inv_err_fun,
  .H_mod_fun = pose_H_mod_fun,
  .predict = pose_predict,
  .hs = {
    { 4, pose_h_4 },
    { 10, pose_h_10 },
    { 13, pose_h_13 },
    { 14, pose_h_14 },
  },
  .Hs = {
    { 4, pose_H_4 },
    { 10, pose_H_10 },
    { 13, pose_H_13 },
    { 14, pose_H_14 },
  },
  .updates = {
    { 4, pose_update_4 },
    { 10, pose_update_10 },
    { 13, pose_update_13 },
    { 14, pose_update_14 },
  },
  .Hes = {
  },
  .sets = {
  },
  .extra_routines = {
  },
};

ekf_lib_init(pose)
