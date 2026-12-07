#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_err_fun(double *nom_x, double *delta_x, double *out_3290409429449568258);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_7304299639467695350);
void car_H_mod_fun(double *state, double *out_1102493533905265574);
void car_f_fun(double *state, double dt, double *out_6026986413228818230);
void car_F_fun(double *state, double dt, double *out_5993823914534037266);
void car_h_25(double *state, double *unused, double *out_1630173541944601144);
void car_H_25(double *state, double *unused, double *out_1439978918790377654);
void car_h_24(double *state, double *unused, double *out_4301369387155279706);
void car_H_24(double *state, double *unused, double *out_8231872747107003068);
void car_h_30(double *state, double *unused, double *out_5332545414338977883);
void car_H_30(double *state, double *unused, double *out_1569317865933617724);
void car_h_26(double *state, double *unused, double *out_7888291443535248786);
void car_H_26(double *state, double *unused, double *out_5181482237664433878);
void car_h_27(double *state, double *unused, double *out_974231778864096507);
void car_H_27(double *state, double *unused, double *out_3744081177734042635);
void car_h_29(double *state, double *unused, double *out_1131418447215225652);
void car_H_29(double *state, double *unused, double *out_1059086521619225540);
void car_h_28(double *state, double *unused, double *out_1419901823800449644);
void car_H_28(double *state, double *unused, double *out_7906901152036427374);
void car_h_31(double *state, double *unused, double *out_8833389498930587114);
void car_H_31(double *state, double *unused, double *out_1409332956913417226);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}