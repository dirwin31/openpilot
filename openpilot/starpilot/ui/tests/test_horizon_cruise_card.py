"""The large cruise card in the Horizon HUD: every style, size and position keeps the Horizon design."""

from dataclasses import replace

import pytest

from openpilot.starpilot.ui.large_speed_geometry import HORIZON_LIMIT_RECT
from openpilot.starpilot.ui.onroad_customization import default_document, validate_document
from openpilot.starpilot.ui.onroad_state import (SIGN_PADDING, OnroadInput, horizon_card, horizon_speed_group, slc_controls,
                                                 speed_limit_bounds)
from openpilot.starpilot.ui.presentation import Profile
from openpilot.starpilot.ui.stop_sign_widget import stop_sign_bounds
from openpilot.starpilot.ui.tests.test_slc_ui_actions import state, tap_sign

VIEWPORT = 2160.


def horizon_state(*, pending=False, prompt=False, sources=False, separate=False, **card):
  document = default_document()
  document['layouts']['large']['cruise_limits'].update(card)
  if sources:
    document['speedSources'] = True
    document['speedSourcesCard'] = separate
  current = replace(state(pending=pending), customization=validate_document(document), horizon_layout=True, viewport_width=VIEWPORT)
  if prompt:
    touch = OnroadInput(lambda _: None, Profile.LARGE)
    tap_sign(touch, current)
    current = touch.present(current)
    assert current.slc_prompt_open
  return current


def inside(inner, outer, slack=1e-6):
  return (outer[0] - slack <= inner[0] and outer[1] - slack <= inner[1] and
          inner[2] <= outer[2] + slack and inner[3] <= outer[3] + slack)


def card_box(card):
  x, y, width, height = card.rect
  return x, y, x + width, y + height


CARDS = [{}, {'size': 'vertical'}, {'scale': 50}, {'scale': 150, 'size': 'vertical'}, {'opacity': 60},
         {'x': 700, 'y': 120}, {'x': 700, 'y': 120, 'size': 'vertical', 'scale': 75}]


@pytest.mark.parametrize('card', CARDS)
def test_every_card_stays_in_the_horizon_design(card):
  assert horizon_speed_group(Profile.LARGE, horizon_state(**card))
  assert horizon_speed_group(Profile.LARGE, horizon_state(sources=True, **card))
  assert not horizon_speed_group(Profile.LARGE, replace(horizon_state(**card), horizon_layout=False))


def test_default_card_draws_the_sign_where_horizon_does():
  width, height = HORIZON_LIMIT_RECT[2:]
  top, bottom = SIGN_PADDING[Profile.LARGE]
  left, upper, right, lower = speed_limit_bounds(Profile.LARGE, horizon_state())
  assert (right, upper) == (VIEWPORT - 80, 76)
  assert right - left == pytest.approx((width + 24) * .88)
  assert lower - upper == pytest.approx((height + top + bottom) * .88)
  assert horizon_card(horizon_state()).max_block is None


@pytest.mark.parametrize('scale', [50, 100, 150])
def test_vertical_card_stacks_max_over_the_sign_at_the_top_right(scale):
  card = horizon_card(horizon_state(size='vertical', scale=scale, opacity=40))
  slot = card.slot
  x, y, width, height = card.max_block
  assert card.visible and card.scale == scale / 100
  assert y + height < card.status_row < slot[1]
  assert x + width / 2 == pytest.approx((slot[0] + slot[2]) / 2)
  assert inside(slot, card_box(card)) and inside((x, y, x + width, y + height), card_box(card))
  assert card.rect[0] + card.rect[2] <= VIEWPORT - 80 + 10 * card.scale + 1e-6
  # Clear of the current speed and MAX, which Horizon draws at the top left.
  assert card.rect[0] > 800


@pytest.mark.parametrize('card', CARDS)
def test_notice_and_prompt_buttons_stay_inside_the_card(card):
  notice = horizon_state(pending=True, **card)
  bounds = speed_limit_bounds(Profile.LARGE, notice)
  assert inside(bounds, card_box(horizon_card(notice)))
  opened = horizon_state(pending=True, prompt=True, **card)
  bounds = speed_limit_bounds(Profile.LARGE, opened)
  assert inside(bounds, card_box(horizon_card(opened)))
  controls = slc_controls(Profile.LARGE, opened)
  assert len(controls) == 2
  for control in controls:
    assert inside(control.bounds, bounds)


@pytest.mark.parametrize('separate', [False, True])
def test_sources_row_sits_under_the_sign(separate):
  card = horizon_card(horizon_state(sources=True, separate=separate, opacity=40))
  x, y, width, height = card.sources
  assert y >= card.slot[3]
  assert (y >= card.rect[1] + card.rect[3]) == separate
  assert x + width <= VIEWPORT - 80 + 10 + 1e-6


@pytest.mark.parametrize('card', CARDS)
def test_stop_sign_sits_beside_the_card(card):
  current = replace(horizon_state(**card), stop_sign_observed_ns=1)
  left, top, size, _ = stop_sign_bounds(Profile.LARGE, current)
  x, y, right, bottom = card_box(horizon_card(current))
  assert left + size <= x or left >= right
  assert 0 <= left and left + size <= VIEWPORT


def test_any_size_is_valid_at_the_default_spot():
  for card in ({'size': 'vertical', 'scale': 150}, {'scale': 150}):
    document = default_document()
    document['layouts']['large']['cruise_limits'].update(card)
    assert validate_document(document)['layouts']['large']['cruise_limits']['scale'] == 150
  moved = default_document()
  moved['layouts']['large']['cruise_limits'].update(size='vertical', scale=150, y=300)
  with pytest.raises(ValueError):
    validate_document(moved)
