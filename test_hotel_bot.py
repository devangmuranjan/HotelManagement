import unittest

from hotel_bot import (classify_message, parse_comment, parse_notice,
                       parse_time, reply_text, room_type_of)


class TestHelpers(unittest.TestCase):
    def test_parse_time(self):
        self.assertEqual(parse_time("06:00"), 360)
        self.assertEqual(parse_time("22:00"), 1320)
        self.assertEqual(parse_time("3pm"), 900)
        self.assertIsNone(parse_time(None))

    def test_room_types(self):
        self.assertEqual(room_type_of(101), "single")
        self.assertEqual(room_type_of(202), "single")
        self.assertEqual(room_type_of(303), "double")
        self.assertEqual(room_type_of(404), "double")
        self.assertEqual(room_type_of(205), "family")


class TestComments(unittest.TestCase):
    def test_quiet_far_from_lift(self):
        p = parse_comment("Quiet room please, far from the lift, light sleeper")
        self.assertTrue(p["quiet"])
        self.assertEqual(p["lift"], "far")

    def test_near_lift_high_floor(self):
        p = parse_comment("Near the lift on a high floor if possible")
        self.assertEqual(p["lift"], "near")
        self.assertEqual(p["floor_pref"], "high")

    def test_ground_and_accessible(self):
        p = parse_comment("Wheelchair user, ground floor, no stairs")
        self.assertTrue(p["accessible"])
        self.assertEqual(p["floor_pref"], "ground")

    def test_not_ground(self):
        p = parse_comment("Not on the ground floor please")
        self.assertIn(1, p["avoid_floors"])

    def test_adjoining_room(self):
        p = parse_comment("Adjoining room next to 304 please")
        self.assertEqual(p["adjoin_room"], 304)

    def test_adjoining_name(self):
        p = parse_comment("Next to the Sharma family if possible")
        self.assertEqual(p["adjoin_name"], "Sharma")

    def test_floor_or_higher(self):
        p = parse_comment("Street noise keeps me awake, so please put us on floor 3 or higher.")
        self.assertEqual(p["min_floor"], 3)
        self.assertIsNone(p["floor"])

    def test_parse_time_ampm(self):
        self.assertEqual(parse_time("12:30pm"), 750)
        self.assertEqual(parse_time("1:15pm"), 795)
        self.assertEqual(parse_time("11:45am"), 705)

    def test_specific_floor(self):
        self.assertEqual(parse_comment("Floor 3 please")["floor"], 3)


class TestMessages(unittest.TestCase):
    def test_refund_escalates_no_promise(self):
        cls = classify_message("The AC is broken, I want a refund")
        self.assertIn("refund", cls["topics"])
        self.assertIn("room_problem", cls["topics"])
        self.assertTrue(cls["escalate"])
        text = reply_text(cls, repair_sent=True)
        self.assertNotIn("we will refund", text.lower())
        self.assertIn("manager", text.lower())

    def test_safety_escalates(self):
        cls = classify_message("There is smoke coming from the bathroom, help")
        self.assertIn("safety", cls["topics"])
        self.assertTrue(cls["escalate"])

    def test_noise(self):
        cls = classify_message("The neighbours are having a loud party, can't sleep")
        self.assertIn("noise", cls["topics"])
        self.assertFalse(cls["escalate"])

    def test_late_arrival(self):
        cls = classify_message("Our flight is delayed, arriving late around 11pm")
        self.assertIn("late_arrival", cls["topics"])

    def test_early_checkin(self):
        cls = classify_message("Can we check in early? We arrive at 9am")
        self.assertIn("early_checkin", cls["topics"])

    def test_lost_property(self):
        cls = classify_message("I left my charger behind in the room")
        self.assertIn("lost_property", cls["topics"])

    def test_dirty_room(self):
        cls = classify_message("The room is dirty, stains on the bed")
        self.assertIn("room_problem", cls["topics"])
        self.assertTrue(cls["dirty"])

    def test_noise_request_is_not_a_question(self):
        cls = classify_message("The people next door have been shouting for an "
                               "hour. Can someone please talk to them?")
        self.assertEqual(cls["topics"], ["noise"])

    def test_burning_smell_is_safety(self):
        cls = classify_message("There is a burning smell coming from the power socket by my bed.")
        self.assertIn("safety", cls["topics"])
        self.assertTrue(cls["escalate"])

    def test_flight_delayed_not_room_problem(self):
        cls = classify_message("My flight is delayed, I'll only get to you around 11pm. Will someone be there?")
        self.assertIn("late_arrival", cls["topics"])
        self.assertNotIn("room_problem", cls["topics"])

    def test_spanish_shower(self):
        cls = classify_message("La ducha no funciona, sale muy poca agua. ¿Pueden venir a arreglarla?")
        self.assertIn("room_problem", cls["topics"])
        self.assertTrue(cls["broken"])

    def test_early_checkin_phrasing(self):
        cls = classify_message("Any chance we can get into the room a couple of hours before check-in?")
        self.assertIn("early_checkin", cls["topics"])

    def test_bigger_bed_comment(self):
        p = parse_comment("My sister is joining me now, so we need a bigger bed than I booked.")
        self.assertTrue(p["bigger_bed"])

    def test_wheelchair_comment(self):
        p = parse_comment("My father uses a wheelchair.")
        self.assertTrue(p["accessible"])

    def test_question(self):
        cls = classify_message("What time is breakfast?")
        self.assertEqual(cls["topics"], ["question"])


class TestNotice(unittest.TestCase):
    def test_floor_evacuation(self):
        n = parse_notice("A pipe has burst on floor 3. Move all guests from "
                         "floor 3 to other floors by 15:30.")
        self.assertIn(3, n["floors"])
        self.assertTrue(n["evacuate"])
        self.assertEqual(n["deadline"], 15 * 60 + 30)

    def test_room_out_of_order(self):
        n = parse_notice("Room 205 is out of order and cannot be used today.")
        self.assertEqual(n["rooms"], [205])
        self.assertTrue(n["unusable"])

    def test_lift_broken(self):
        n = parse_notice("The lift is broken and will be fixed by 18:00.")
        self.assertTrue(n["lift_broken"])

    def test_inspector_empty_clean(self):
        n = parse_notice("A safety inspector is coming. Rooms 301 and 402 must be "
                         "empty and clean at 16:58 and stay that way for one hour. "
                         "Guests in those rooms need to be moved.")
        self.assertEqual(n["rooms"], [301, 402])
        self.assertTrue(n["evacuate"])
        self.assertEqual(n["deadline"], 16 * 60 + 58)
        self.assertEqual(n["hold_minutes"], 60)

    def test_one_cleaner(self):
        n = parse_notice("One cleaner is sick today, so only one cleaner is working.")
        self.assertEqual(n["max_cleaners"], 1)


if __name__ == "__main__":
    unittest.main()
