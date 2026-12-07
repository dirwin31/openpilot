#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void pose_update_4(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_10(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_13(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_update_14(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void pose_err_fun(double *nom_x, double *delta_x, double *out_6931681367023696577);
void pose_inv_err_fun(double *nom_x, double *true_x, double *out_2102722400985648564);
void pose_H_mod_fun(double *state, double *out_4966833653285825043);
void pose_f_fun(double *state, double dt, double *out_6005566551500974118);
void pose_F_fun(double *state, double dt, double *out_4394437620437030086);
void pose_h_4(double *state, double *unused, double *out_3216286549444932287);
void pose_H_4(double *state, double *unused, double *out_8738640863129732615);
void pose_h_10(double *state, double *unused, double *out_1485295377563256003);
void pose_H_10(double *state, double *unused, double *out_2798469991907288497);
void pose_h_13(double *state, double *unused, double *out_3056419184435093224);
void pose_H_13(double *state, double *unused, double *out_2097472002263118072);
void pose_h_14(double *state, double *unused, double *out_5466532981860171350);
void pose_H_14(double *state, double *unused, double *out_5655852430834360319);
void pose_predict(double *in_x, double *in_P, double *in_Q, double dt);
}