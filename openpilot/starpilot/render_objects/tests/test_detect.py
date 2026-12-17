
from openpilot.starpilot.render_objects import detect
from openpilot.starpilot.render_objects.classes import VEHICLE


def test_nested_person_boxes_do_not_duplicate_walkers():
  from openpilot.starpilot.render_objects.classes import PERSON
  a = detect.Box(PERSON, .78, 400., 300., 450., 450.)
  b = detect.Box(PERSON, .72, 457., 307., 505., 451.)
  same = detect.Box(PERSON, .46, 406., 320., 446., 448.)
  pair = detect.Box(PERSON, .41, 401., 300., 500., 453.)
  above = detect.Box(PERSON, .4, 400., 219., 443., 303.)
  vehicle = same._replace(cls=VEHICLE)
  assert detect.individual_people([a, b, same, vehicle, pair, above]) == [a, b, vehicle, above]


def test_tall_weak_vehicle_over_walker_is_not_a_separate_parked_car():
  from openpilot.starpilot.render_objects.classes import PERSON
  person = detect.Box(PERSON, .64, 400., 300., 490., 510.)
  car = detect.Box(VEHICLE, .41, 416., 350., 482., 472.)
  assert detect.resolve_people([person, car]) == [person]
  for different in (car._replace(score=.65), car._replace(x1=568.), car._replace(x0=475., x1=532.)):
    assert detect.resolve_people([person, different]) == [person, different]
  assert detect.resolve_people([car]) == [car]


def test_passing_truck_does_not_spawn_a_second_car_from_its_cab():
  truck = detect.Box(VEHICLE, .92, 742, 340, 1136, 476)
  cab = detect.Box(VEHICLE, .36, 1018, 340, 1149, 451)
  strong = detect.Box(VEHICLE, .82, 1018, 340, 1149, 451)
  next_car = detect.Box(VEHICLE, .39, 1070, 340, 1201, 451)
  far = detect.Box(VEHICLE, .4, 1020, 342, 1074, 390)
  assert detect.resolve_people([cab, truck, next_car, far]) == [truck, next_car, far]
  assert detect.resolve_people([truck, strong]) == [truck, strong]
  assert detect.resolve_people([cab]) == [cab]
