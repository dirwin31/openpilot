#include "car.h"

namespace {
#define DIM 9
#define EDIM 9
#define MEDIM 9
typedef void (*Hfun)(double *, double *, double *);

double mass;

void set_mass(double x){ mass = x;}

double rotational_inertia;

void set_rotational_inertia(double x){ rotational_inertia = x;}

double center_to_front;

void set_center_to_front(double x){ center_to_front = x;}

double center_to_rear;

void set_center_to_rear(double x){ center_to_rear = x;}

double stiffness_front;

void set_stiffness_front(double x){ stiffness_front = x;}

double stiffness_rear;

void set_stiffness_rear(double x){ stiffness_rear = x;}
const static double MAHA_THRESH_25 = 3.8414588206941227;
const static double MAHA_THRESH_24 = 5.991464547107981;
const static double MAHA_THRESH_30 = 3.8414588206941227;
const static double MAHA_THRESH_26 = 3.8414588206941227;
const static double MAHA_THRESH_27 = 3.8414588206941227;
const static double MAHA_THRESH_29 = 3.8414588206941227;
const static double MAHA_THRESH_28 = 3.8414588206941227;
const static double MAHA_THRESH_31 = 3.8414588206941227;

/******************************************************************************
 *                      Code generated with SymPy 1.14.0                      *
 *                                                                            *
 *              See http://www.sympy.org/ for more information.               *
 *                                                                            *
 *                         This file is part of 'ekf'                         *
 ******************************************************************************/
void err_fun(double *nom_x, double *delta_x, double *out_3290409429449568258) {
   out_3290409429449568258[0] = delta_x[0] + nom_x[0];
   out_3290409429449568258[1] = delta_x[1] + nom_x[1];
   out_3290409429449568258[2] = delta_x[2] + nom_x[2];
   out_3290409429449568258[3] = delta_x[3] + nom_x[3];
   out_3290409429449568258[4] = delta_x[4] + nom_x[4];
   out_3290409429449568258[5] = delta_x[5] + nom_x[5];
   out_3290409429449568258[6] = delta_x[6] + nom_x[6];
   out_3290409429449568258[7] = delta_x[7] + nom_x[7];
   out_3290409429449568258[8] = delta_x[8] + nom_x[8];
}
void inv_err_fun(double *nom_x, double *true_x, double *out_7304299639467695350) {
   out_7304299639467695350[0] = -nom_x[0] + true_x[0];
   out_7304299639467695350[1] = -nom_x[1] + true_x[1];
   out_7304299639467695350[2] = -nom_x[2] + true_x[2];
   out_7304299639467695350[3] = -nom_x[3] + true_x[3];
   out_7304299639467695350[4] = -nom_x[4] + true_x[4];
   out_7304299639467695350[5] = -nom_x[5] + true_x[5];
   out_7304299639467695350[6] = -nom_x[6] + true_x[6];
   out_7304299639467695350[7] = -nom_x[7] + true_x[7];
   out_7304299639467695350[8] = -nom_x[8] + true_x[8];
}
void H_mod_fun(double *state, double *out_1102493533905265574) {
   out_1102493533905265574[0] = 1.0;
   out_1102493533905265574[1] = 0.0;
   out_1102493533905265574[2] = 0.0;
   out_1102493533905265574[3] = 0.0;
   out_1102493533905265574[4] = 0.0;
   out_1102493533905265574[5] = 0.0;
   out_1102493533905265574[6] = 0.0;
   out_1102493533905265574[7] = 0.0;
   out_1102493533905265574[8] = 0.0;
   out_1102493533905265574[9] = 0.0;
   out_1102493533905265574[10] = 1.0;
   out_1102493533905265574[11] = 0.0;
   out_1102493533905265574[12] = 0.0;
   out_1102493533905265574[13] = 0.0;
   out_1102493533905265574[14] = 0.0;
   out_1102493533905265574[15] = 0.0;
   out_1102493533905265574[16] = 0.0;
   out_1102493533905265574[17] = 0.0;
   out_1102493533905265574[18] = 0.0;
   out_1102493533905265574[19] = 0.0;
   out_1102493533905265574[20] = 1.0;
   out_1102493533905265574[21] = 0.0;
   out_1102493533905265574[22] = 0.0;
   out_1102493533905265574[23] = 0.0;
   out_1102493533905265574[24] = 0.0;
   out_1102493533905265574[25] = 0.0;
   out_1102493533905265574[26] = 0.0;
   out_1102493533905265574[27] = 0.0;
   out_1102493533905265574[28] = 0.0;
   out_1102493533905265574[29] = 0.0;
   out_1102493533905265574[30] = 1.0;
   out_1102493533905265574[31] = 0.0;
   out_1102493533905265574[32] = 0.0;
   out_1102493533905265574[33] = 0.0;
   out_1102493533905265574[34] = 0.0;
   out_1102493533905265574[35] = 0.0;
   out_1102493533905265574[36] = 0.0;
   out_1102493533905265574[37] = 0.0;
   out_1102493533905265574[38] = 0.0;
   out_1102493533905265574[39] = 0.0;
   out_1102493533905265574[40] = 1.0;
   out_1102493533905265574[41] = 0.0;
   out_1102493533905265574[42] = 0.0;
   out_1102493533905265574[43] = 0.0;
   out_1102493533905265574[44] = 0.0;
   out_1102493533905265574[45] = 0.0;
   out_1102493533905265574[46] = 0.0;
   out_1102493533905265574[47] = 0.0;
   out_1102493533905265574[48] = 0.0;
   out_1102493533905265574[49] = 0.0;
   out_1102493533905265574[50] = 1.0;
   out_1102493533905265574[51] = 0.0;
   out_1102493533905265574[52] = 0.0;
   out_1102493533905265574[53] = 0.0;
   out_1102493533905265574[54] = 0.0;
   out_1102493533905265574[55] = 0.0;
   out_1102493533905265574[56] = 0.0;
   out_1102493533905265574[57] = 0.0;
   out_1102493533905265574[58] = 0.0;
   out_1102493533905265574[59] = 0.0;
   out_1102493533905265574[60] = 1.0;
   out_1102493533905265574[61] = 0.0;
   out_1102493533905265574[62] = 0.0;
   out_1102493533905265574[63] = 0.0;
   out_1102493533905265574[64] = 0.0;
   out_1102493533905265574[65] = 0.0;
   out_1102493533905265574[66] = 0.0;
   out_1102493533905265574[67] = 0.0;
   out_1102493533905265574[68] = 0.0;
   out_1102493533905265574[69] = 0.0;
   out_1102493533905265574[70] = 1.0;
   out_1102493533905265574[71] = 0.0;
   out_1102493533905265574[72] = 0.0;
   out_1102493533905265574[73] = 0.0;
   out_1102493533905265574[74] = 0.0;
   out_1102493533905265574[75] = 0.0;
   out_1102493533905265574[76] = 0.0;
   out_1102493533905265574[77] = 0.0;
   out_1102493533905265574[78] = 0.0;
   out_1102493533905265574[79] = 0.0;
   out_1102493533905265574[80] = 1.0;
}
void f_fun(double *state, double dt, double *out_6026986413228818230) {
   out_6026986413228818230[0] = state[0];
   out_6026986413228818230[1] = state[1];
   out_6026986413228818230[2] = state[2];
   out_6026986413228818230[3] = state[3];
   out_6026986413228818230[4] = state[4];
   out_6026986413228818230[5] = dt*((-state[4] + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*state[4]))*state[6] - 9.8100000000000005*state[8] + stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(mass*state[1]) + (-stiffness_front*state[0] - stiffness_rear*state[0])*state[5]/(mass*state[4])) + state[5];
   out_6026986413228818230[6] = dt*(center_to_front*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(rotational_inertia*state[1]) + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])*state[5]/(rotational_inertia*state[4]) + (-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])*state[6]/(rotational_inertia*state[4])) + state[6];
   out_6026986413228818230[7] = state[7];
   out_6026986413228818230[8] = state[8];
}
void F_fun(double *state, double dt, double *out_5993823914534037266) {
   out_5993823914534037266[0] = 1;
   out_5993823914534037266[1] = 0;
   out_5993823914534037266[2] = 0;
   out_5993823914534037266[3] = 0;
   out_5993823914534037266[4] = 0;
   out_5993823914534037266[5] = 0;
   out_5993823914534037266[6] = 0;
   out_5993823914534037266[7] = 0;
   out_5993823914534037266[8] = 0;
   out_5993823914534037266[9] = 0;
   out_5993823914534037266[10] = 1;
   out_5993823914534037266[11] = 0;
   out_5993823914534037266[12] = 0;
   out_5993823914534037266[13] = 0;
   out_5993823914534037266[14] = 0;
   out_5993823914534037266[15] = 0;
   out_5993823914534037266[16] = 0;
   out_5993823914534037266[17] = 0;
   out_5993823914534037266[18] = 0;
   out_5993823914534037266[19] = 0;
   out_5993823914534037266[20] = 1;
   out_5993823914534037266[21] = 0;
   out_5993823914534037266[22] = 0;
   out_5993823914534037266[23] = 0;
   out_5993823914534037266[24] = 0;
   out_5993823914534037266[25] = 0;
   out_5993823914534037266[26] = 0;
   out_5993823914534037266[27] = 0;
   out_5993823914534037266[28] = 0;
   out_5993823914534037266[29] = 0;
   out_5993823914534037266[30] = 1;
   out_5993823914534037266[31] = 0;
   out_5993823914534037266[32] = 0;
   out_5993823914534037266[33] = 0;
   out_5993823914534037266[34] = 0;
   out_5993823914534037266[35] = 0;
   out_5993823914534037266[36] = 0;
   out_5993823914534037266[37] = 0;
   out_5993823914534037266[38] = 0;
   out_5993823914534037266[39] = 0;
   out_5993823914534037266[40] = 1;
   out_5993823914534037266[41] = 0;
   out_5993823914534037266[42] = 0;
   out_5993823914534037266[43] = 0;
   out_5993823914534037266[44] = 0;
   out_5993823914534037266[45] = dt*(stiffness_front*(-state[2] - state[3] + state[7])/(mass*state[1]) + (-stiffness_front - stiffness_rear)*state[5]/(mass*state[4]) + (-center_to_front*stiffness_front + center_to_rear*stiffness_rear)*state[6]/(mass*state[4]));
   out_5993823914534037266[46] = -dt*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(mass*pow(state[1], 2));
   out_5993823914534037266[47] = -dt*stiffness_front*state[0]/(mass*state[1]);
   out_5993823914534037266[48] = -dt*stiffness_front*state[0]/(mass*state[1]);
   out_5993823914534037266[49] = dt*((-1 - (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*pow(state[4], 2)))*state[6] - (-stiffness_front*state[0] - stiffness_rear*state[0])*state[5]/(mass*pow(state[4], 2)));
   out_5993823914534037266[50] = dt*(-stiffness_front*state[0] - stiffness_rear*state[0])/(mass*state[4]) + 1;
   out_5993823914534037266[51] = dt*(-state[4] + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*state[4]));
   out_5993823914534037266[52] = dt*stiffness_front*state[0]/(mass*state[1]);
   out_5993823914534037266[53] = -9.8100000000000005*dt;
   out_5993823914534037266[54] = dt*(center_to_front*stiffness_front*(-state[2] - state[3] + state[7])/(rotational_inertia*state[1]) + (-center_to_front*stiffness_front + center_to_rear*stiffness_rear)*state[5]/(rotational_inertia*state[4]) + (-pow(center_to_front, 2)*stiffness_front - pow(center_to_rear, 2)*stiffness_rear)*state[6]/(rotational_inertia*state[4]));
   out_5993823914534037266[55] = -center_to_front*dt*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(rotational_inertia*pow(state[1], 2));
   out_5993823914534037266[56] = -center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5993823914534037266[57] = -center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5993823914534037266[58] = dt*(-(-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])*state[5]/(rotational_inertia*pow(state[4], 2)) - (-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])*state[6]/(rotational_inertia*pow(state[4], 2)));
   out_5993823914534037266[59] = dt*(-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(rotational_inertia*state[4]);
   out_5993823914534037266[60] = dt*(-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])/(rotational_inertia*state[4]) + 1;
   out_5993823914534037266[61] = center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5993823914534037266[62] = 0;
   out_5993823914534037266[63] = 0;
   out_5993823914534037266[64] = 0;
   out_5993823914534037266[65] = 0;
   out_5993823914534037266[66] = 0;
   out_5993823914534037266[67] = 0;
   out_5993823914534037266[68] = 0;
   out_5993823914534037266[69] = 0;
   out_5993823914534037266[70] = 1;
   out_5993823914534037266[71] = 0;
   out_5993823914534037266[72] = 0;
   out_5993823914534037266[73] = 0;
   out_5993823914534037266[74] = 0;
   out_5993823914534037266[75] = 0;
   out_5993823914534037266[76] = 0;
   out_5993823914534037266[77] = 0;
   out_5993823914534037266[78] = 0;
   out_5993823914534037266[79] = 0;
   out_5993823914534037266[80] = 1;
}
void h_25(double *state, double *unused, double *out_1630173541944601144) {
   out_1630173541944601144[0] = state[6];
}
void H_25(double *state, double *unused, double *out_1439978918790377654) {
   out_1439978918790377654[0] = 0;
   out_1439978918790377654[1] = 0;
   out_1439978918790377654[2] = 0;
   out_1439978918790377654[3] = 0;
   out_1439978918790377654[4] = 0;
   out_1439978918790377654[5] = 0;
   out_1439978918790377654[6] = 1;
   out_1439978918790377654[7] = 0;
   out_1439978918790377654[8] = 0;
}
void h_24(double *state, double *unused, double *out_4301369387155279706) {
   out_4301369387155279706[0] = state[4];
   out_4301369387155279706[1] = state[5];
}
void H_24(double *state, double *unused, double *out_8231872747107003068) {
   out_8231872747107003068[0] = 0;
   out_8231872747107003068[1] = 0;
   out_8231872747107003068[2] = 0;
   out_8231872747107003068[3] = 0;
   out_8231872747107003068[4] = 1;
   out_8231872747107003068[5] = 0;
   out_8231872747107003068[6] = 0;
   out_8231872747107003068[7] = 0;
   out_8231872747107003068[8] = 0;
   out_8231872747107003068[9] = 0;
   out_8231872747107003068[10] = 0;
   out_8231872747107003068[11] = 0;
   out_8231872747107003068[12] = 0;
   out_8231872747107003068[13] = 0;
   out_8231872747107003068[14] = 1;
   out_8231872747107003068[15] = 0;
   out_8231872747107003068[16] = 0;
   out_8231872747107003068[17] = 0;
}
void h_30(double *state, double *unused, double *out_5332545414338977883) {
   out_5332545414338977883[0] = state[4];
}
void H_30(double *state, double *unused, double *out_1569317865933617724) {
   out_1569317865933617724[0] = 0;
   out_1569317865933617724[1] = 0;
   out_1569317865933617724[2] = 0;
   out_1569317865933617724[3] = 0;
   out_1569317865933617724[4] = 1;
   out_1569317865933617724[5] = 0;
   out_1569317865933617724[6] = 0;
   out_1569317865933617724[7] = 0;
   out_1569317865933617724[8] = 0;
}
void h_26(double *state, double *unused, double *out_7888291443535248786) {
   out_7888291443535248786[0] = state[7];
}
void H_26(double *state, double *unused, double *out_5181482237664433878) {
   out_5181482237664433878[0] = 0;
   out_5181482237664433878[1] = 0;
   out_5181482237664433878[2] = 0;
   out_5181482237664433878[3] = 0;
   out_5181482237664433878[4] = 0;
   out_5181482237664433878[5] = 0;
   out_5181482237664433878[6] = 0;
   out_5181482237664433878[7] = 1;
   out_5181482237664433878[8] = 0;
}
void h_27(double *state, double *unused, double *out_974231778864096507) {
   out_974231778864096507[0] = state[3];
}
void H_27(double *state, double *unused, double *out_3744081177734042635) {
   out_3744081177734042635[0] = 0;
   out_3744081177734042635[1] = 0;
   out_3744081177734042635[2] = 0;
   out_3744081177734042635[3] = 1;
   out_3744081177734042635[4] = 0;
   out_3744081177734042635[5] = 0;
   out_3744081177734042635[6] = 0;
   out_3744081177734042635[7] = 0;
   out_3744081177734042635[8] = 0;
}
void h_29(double *state, double *unused, double *out_1131418447215225652) {
   out_1131418447215225652[0] = state[1];
}
void H_29(double *state, double *unused, double *out_1059086521619225540) {
   out_1059086521619225540[0] = 0;
   out_1059086521619225540[1] = 1;
   out_1059086521619225540[2] = 0;
   out_1059086521619225540[3] = 0;
   out_1059086521619225540[4] = 0;
   out_1059086521619225540[5] = 0;
   out_1059086521619225540[6] = 0;
   out_1059086521619225540[7] = 0;
   out_1059086521619225540[8] = 0;
}
void h_28(double *state, double *unused, double *out_1419901823800449644) {
   out_1419901823800449644[0] = state[0];
}
void H_28(double *state, double *unused, double *out_7906901152036427374) {
   out_7906901152036427374[0] = 1;
   out_7906901152036427374[1] = 0;
   out_7906901152036427374[2] = 0;
   out_7906901152036427374[3] = 0;
   out_7906901152036427374[4] = 0;
   out_7906901152036427374[5] = 0;
   out_7906901152036427374[6] = 0;
   out_7906901152036427374[7] = 0;
   out_7906901152036427374[8] = 0;
}
void h_31(double *state, double *unused, double *out_8833389498930587114) {
   out_8833389498930587114[0] = state[8];
}
void H_31(double *state, double *unused, double *out_1409332956913417226) {
   out_1409332956913417226[0] = 0;
   out_1409332956913417226[1] = 0;
   out_1409332956913417226[2] = 0;
   out_1409332956913417226[3] = 0;
   out_1409332956913417226[4] = 0;
   out_1409332956913417226[5] = 0;
   out_1409332956913417226[6] = 0;
   out_1409332956913417226[7] = 0;
   out_1409332956913417226[8] = 1;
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

void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_25, H_25, NULL, in_z, in_R, in_ea, MAHA_THRESH_25);
}
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<2, 3, 0>(in_x, in_P, h_24, H_24, NULL, in_z, in_R, in_ea, MAHA_THRESH_24);
}
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_30, H_30, NULL, in_z, in_R, in_ea, MAHA_THRESH_30);
}
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_26, H_26, NULL, in_z, in_R, in_ea, MAHA_THRESH_26);
}
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_27, H_27, NULL, in_z, in_R, in_ea, MAHA_THRESH_27);
}
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_29, H_29, NULL, in_z, in_R, in_ea, MAHA_THRESH_29);
}
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_28, H_28, NULL, in_z, in_R, in_ea, MAHA_THRESH_28);
}
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_31, H_31, NULL, in_z, in_R, in_ea, MAHA_THRESH_31);
}
void car_err_fun(double *nom_x, double *delta_x, double *out_3290409429449568258) {
  err_fun(nom_x, delta_x, out_3290409429449568258);
}
void car_inv_err_fun(double *nom_x, double *true_x, double *out_7304299639467695350) {
  inv_err_fun(nom_x, true_x, out_7304299639467695350);
}
void car_H_mod_fun(double *state, double *out_1102493533905265574) {
  H_mod_fun(state, out_1102493533905265574);
}
void car_f_fun(double *state, double dt, double *out_6026986413228818230) {
  f_fun(state,  dt, out_6026986413228818230);
}
void car_F_fun(double *state, double dt, double *out_5993823914534037266) {
  F_fun(state,  dt, out_5993823914534037266);
}
void car_h_25(double *state, double *unused, double *out_1630173541944601144) {
  h_25(state, unused, out_1630173541944601144);
}
void car_H_25(double *state, double *unused, double *out_1439978918790377654) {
  H_25(state, unused, out_1439978918790377654);
}
void car_h_24(double *state, double *unused, double *out_4301369387155279706) {
  h_24(state, unused, out_4301369387155279706);
}
void car_H_24(double *state, double *unused, double *out_8231872747107003068) {
  H_24(state, unused, out_8231872747107003068);
}
void car_h_30(double *state, double *unused, double *out_5332545414338977883) {
  h_30(state, unused, out_5332545414338977883);
}
void car_H_30(double *state, double *unused, double *out_1569317865933617724) {
  H_30(state, unused, out_1569317865933617724);
}
void car_h_26(double *state, double *unused, double *out_7888291443535248786) {
  h_26(state, unused, out_7888291443535248786);
}
void car_H_26(double *state, double *unused, double *out_5181482237664433878) {
  H_26(state, unused, out_5181482237664433878);
}
void car_h_27(double *state, double *unused, double *out_974231778864096507) {
  h_27(state, unused, out_974231778864096507);
}
void car_H_27(double *state, double *unused, double *out_3744081177734042635) {
  H_27(state, unused, out_3744081177734042635);
}
void car_h_29(double *state, double *unused, double *out_1131418447215225652) {
  h_29(state, unused, out_1131418447215225652);
}
void car_H_29(double *state, double *unused, double *out_1059086521619225540) {
  H_29(state, unused, out_1059086521619225540);
}
void car_h_28(double *state, double *unused, double *out_1419901823800449644) {
  h_28(state, unused, out_1419901823800449644);
}
void car_H_28(double *state, double *unused, double *out_7906901152036427374) {
  H_28(state, unused, out_7906901152036427374);
}
void car_h_31(double *state, double *unused, double *out_8833389498930587114) {
  h_31(state, unused, out_8833389498930587114);
}
void car_H_31(double *state, double *unused, double *out_1409332956913417226) {
  H_31(state, unused, out_1409332956913417226);
}
void car_predict(double *in_x, double *in_P, double *in_Q, double dt) {
  predict(in_x, in_P, in_Q, dt);
}
void car_set_mass(double x) {
  set_mass(x);
}
void car_set_rotational_inertia(double x) {
  set_rotational_inertia(x);
}
void car_set_center_to_front(double x) {
  set_center_to_front(x);
}
void car_set_center_to_rear(double x) {
  set_center_to_rear(x);
}
void car_set_stiffness_front(double x) {
  set_stiffness_front(x);
}
void car_set_stiffness_rear(double x) {
  set_stiffness_rear(x);
}
}

const EKF car = {
  .name = "car",
  .kinds = { 25, 24, 30, 26, 27, 29, 28, 31 },
  .feature_kinds = {  },
  .f_fun = car_f_fun,
  .F_fun = car_F_fun,
  .err_fun = car_err_fun,
  .inv_err_fun = car_inv_err_fun,
  .H_mod_fun = car_H_mod_fun,
  .predict = car_predict,
  .hs = {
    { 25, car_h_25 },
    { 24, car_h_24 },
    { 30, car_h_30 },
    { 26, car_h_26 },
    { 27, car_h_27 },
    { 29, car_h_29 },
    { 28, car_h_28 },
    { 31, car_h_31 },
  },
  .Hs = {
    { 25, car_H_25 },
    { 24, car_H_24 },
    { 30, car_H_30 },
    { 26, car_H_26 },
    { 27, car_H_27 },
    { 29, car_H_29 },
    { 28, car_H_28 },
    { 31, car_H_31 },
  },
  .updates = {
    { 25, car_update_25 },
    { 24, car_update_24 },
    { 30, car_update_30 },
    { 26, car_update_26 },
    { 27, car_update_27 },
    { 29, car_update_29 },
    { 28, car_update_28 },
    { 31, car_update_31 },
  },
  .Hes = {
  },
  .sets = {
    { "mass", car_set_mass },
    { "rotational_inertia", car_set_rotational_inertia },
    { "center_to_front", car_set_center_to_front },
    { "center_to_rear", car_set_center_to_rear },
    { "stiffness_front", car_set_stiffness_front },
    { "stiffness_rear", car_set_stiffness_rear },
  },
  .extra_routines = {
  },
};

ekf_lib_init(car)
