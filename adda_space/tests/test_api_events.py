# Copyright (c) 2026, reap_benefit and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, get_datetime, now_datetime
from adda_space.api.events import (
	get_supported_cities,
	get_city_coordinator,
	get_adda_rooms,
	get_adda_room_availability,
	get_adda_events,
	get_adda_event_detail,
	_is_event_past,
	create_adda_event,
	register_adda_event,
	upload_event_poster,
	get_backend_health,
)


class TestApiEvents(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")

		# Ensure test city exists and is enabled for Adda Space booking
		if not frappe.db.exists("Adda City", "Bengaluru"):
			frappe.get_doc({
				"doctype": "Adda City",
				"city_name": "Bengaluru",
				"is_active": 1,
				"has_adda_space": 1,
			}).insert(ignore_permissions=True)
		elif frappe.db.has_column("Adda City", "has_adda_space"):
			frappe.db.set_value("Adda City", "Bengaluru", "has_adda_space", 1, update_modified=False)

		# Ensure test room exists
		if not frappe.db.exists("Adda Room", "Main Room Bengaluru"):
			frappe.get_doc({
				"doctype": "Adda Room",
				"room_name": "Main Room Bengaluru",
				"city": "Bengaluru",
				"capacity": 40,
				"opening_time": "06:00:00",
				"closing_time": "23:00:00",
				"is_active": 1,
			}).insert(ignore_permissions=True)
		else:
			frappe.db.set_value(
				"Adda Room",
				"Main Room Bengaluru",
				{"opening_time": "06:00:00", "closing_time": "23:00:00", "is_active": 1},
				update_modified=False,
			)

		# Clean up any leftover test events
		for old_ev in frappe.get_all("Adda Event", filters={"title": ["in", ["Kannada Rajyostava", "Nada Habba", "Second Proposal Same Time"]]}, pluck="name"):
			frappe.delete_doc("Adda Event", old_ev, force=True, ignore_permissions=True)

		now = now_datetime()
		# Create an upcoming approved event
		self.upcoming_event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "API Test Upcoming Event",
			"type": "Adda",
			"description": "Upcoming Adda event.",
			"start_date_time": add_to_date(now, days=5, hours=10),
			"end_date_time": add_to_date(now, days=5, hours=12),
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
			"capacity": 20,
		}).insert(ignore_permissions=True)

		# Create a past approved event
		self.past_event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "API Test Past Event",
			"type": "Adda",
			"description": "Past Adda event.",
			"start_date_time": add_to_date(now, days=-5, hours=10),
			"end_date_time": add_to_date(now, days=-5, hours=12),
			"city": "Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
		}).insert(ignore_permissions=True)

	def tearDown(self):
		frappe.set_user("Administrator")
		for ev_id in [getattr(self, "upcoming_event", None), getattr(self, "past_event", None)]:
			if ev_id and frappe.db.exists("Adda Event", ev_id.name):
				# Delete registrations and recaps first
				for reg in frappe.get_all("Adda Event Registration", filters={"event": ev_id.name}, pluck="name"):
					frappe.delete_doc("Adda Event Registration", reg, force=True, ignore_permissions=True)
				for rec in frappe.get_all("Event Recap", filters={"event": ev_id.name}, pluck="name"):
					frappe.delete_doc("Event Recap", rec, force=True, ignore_permissions=True)
				frappe.delete_doc("Adda Event", ev_id.name, force=True, ignore_permissions=True)

		for r in frappe.get_all("Adda Event Request", filters={"title": ["like", "API Test%"]}, pluck="name"):
			ev = frappe.db.get_value("Adda Event Request", r, "event")
			if ev and frappe.db.exists("Adda Event", ev):
				frappe.delete_doc("Adda Event", ev, force=True, ignore_permissions=True)
			frappe.delete_doc("Adda Event Request", r, force=True, ignore_permissions=True)

	def test_get_supported_cities(self):
		res = get_supported_cities()
		self.assertTrue(res.get("success"))
		self.assertIn("Bengaluru", res.get("cities"))
		self.assertIn("Bengaluru", res.get("bookable_cities", []))

	def test_create_adda_event_rejects_non_bookable_city(self):
		city_name = "NonBookableTestCity"
		if not frappe.db.exists("Adda City", city_name):
			frappe.get_doc({
				"doctype": "Adda City",
				"city_name": city_name,
				"is_active": 1,
				"has_adda_space": 0,
			}).insert(ignore_permissions=True)

		frappe.set_user("Guest")
		try:
			res = get_supported_cities()
			self.assertIn(city_name, res.get("cities", []))
			self.assertNotIn(city_name, res.get("bookable_cities", []))

			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Non Bookable City Event",
					description="Should be rejected",
					start_date_time="2026-11-21 10:00:00",
					end_date_time="2026-11-21 12:00:00",
					city=city_name,
				)
			self.assertIn("only available in", str(ctx.exception))
		finally:
			frappe.set_user("Administrator")
			if frappe.db.exists("Adda City", city_name):
				frappe.delete_doc("Adda City", city_name, force=True, ignore_permissions=True)

	def test_get_adda_rooms(self):
		res = get_adda_rooms(city="Bengaluru")
		self.assertEqual(res.get("status"), "success")
		room_names = [r["room_name"] for r in res.get("rooms", [])]
		self.assertIn("Main Room Bengaluru", room_names)

	def test_get_adda_room_availability(self):
		date_str = str(self.upcoming_event.start_date_time)[:10]
		res = get_adda_room_availability(date=date_str, city="Bengaluru", room_name="Main Room Bengaluru")
		self.assertEqual(res.get("status"), "success")
		self.assertTrue(len(res.get("bookings", [])) > 0)
		booking = res["bookings"][0]
		self.assertEqual(booking["room_name"], "Main Room Bengaluru")

	def test_get_adda_events_upcoming_and_past(self):
		# Upcoming events
		upcoming_res = get_adda_events(time_scope="upcoming", event_type="all")
		self.assertTrue(upcoming_res.get("success"))
		upcoming_names = [e["name"] for e in upcoming_res.get("events", [])]
		self.assertIn(self.upcoming_event.name, upcoming_names)
		self.assertNotIn(self.past_event.name, upcoming_names)

		# Past events
		past_res = get_adda_events(time_scope="past", event_type="all")
		self.assertTrue(past_res.get("success"))
		past_names = [e["name"] for e in past_res.get("events", [])]
		self.assertIn(self.past_event.name, past_names)
		self.assertNotIn(self.upcoming_event.name, past_names)

	def test_past_event_pagination_and_lightweight_recap_payload(self):
		now = now_datetime()
		created_events = []
		created_recaps = []
		for index in range(6):
			start_time = add_to_date(now, minutes=-(3 + index * 2))
			end_time = add_to_date(start_time, minutes=1)
			event = frappe.get_doc({
				"doctype": "Adda Event",
				"title": f"API Pagination Past {index}",
				"type": "Adda",
				"description": "Completed event for API pagination test.",
				"start_date_time": start_time,
				"end_date_time": end_time,
				"city": "Bengaluru",
				"cover_image": "/assets/adda_space/images/adda_space_logo.png",
				"approval_status": "Approved",
			}).insert(ignore_permissions=True)
			created_events.append(event)

		in_progress = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "API Pagination Still In Progress",
			"type": "Adda",
			"description": "Must not be returned as a completed event.",
			"start_date_time": add_to_date(now, minutes=-1),
			"end_date_time": add_to_date(now, minutes=30),
			"city": "Bengaluru",
			"approval_status": "Approved",
		}).insert(ignore_permissions=True)
		created_events.append(in_progress)

		try:
			published = frappe.get_doc({
				"doctype": "Event Recap",
				"event": created_events[0].name,
				"title": "Published pagination recap",
				"status": "Published",
				"summary": "A public recap summary.",
				"gallery": [{"photo": "/assets/adda_space/images/adda_space_logo.png", "caption": "Gathering"}],
			}).insert(ignore_permissions=True)
			created_recaps.append(published)
			draft = frappe.get_doc({
				"doctype": "Event Recap",
				"event": created_events[1].name,
				"title": "Private draft recap",
				"status": "Draft",
			}).insert(ignore_permissions=True)
			created_recaps.append(draft)

			result = get_adda_events(
				time_scope="past", event_type="all", city="Bengaluru", page_length=6,
				include_recap_gallery=0, card_only=1,
			)
			self.assertTrue(result.get("success"))
			result_events = result.get("events", [])
			self.assertEqual(len(result_events), 6)
			self.assertNotIn("room_name", result_events[0])
			result_names = {event["name"] for event in result_events}
			self.assertTrue({event.name for event in created_events[:6]}.issubset(result_names))
			self.assertNotIn(in_progress.name, result_names)

			published_payload = next(event["recap"] for event in result_events if event["name"] == created_events[0].name)
			self.assertEqual(published_payload["name"], published.name)
			self.assertNotIn("gallery", published_payload)
			self.assertNotIn("summary", published_payload)
			draft_event = next(event for event in result_events if event["name"] == created_events[1].name)
			self.assertIsNone(draft_event["recap"])

			legacy_result = get_adda_events(
				time_scope="past", event_type="all", city="Bengaluru", page_length=6,
			)
			legacy_published = next(
				event["recap"] for event in legacy_result["events"] if event["name"] == created_events[0].name
			)
			self.assertEqual(len(legacy_published["gallery"]), 1)

			detail = get_adda_event_detail(created_events[0].name)
			self.assertTrue(detail["success"])
			self.assertEqual(len(detail["event"]["recap"]["gallery"]), 1)
		finally:
			for recap in created_recaps:
				if frappe.db.exists("Event Recap", recap.name):
					frappe.delete_doc("Event Recap", recap.name, force=True, ignore_permissions=True)
			for event in created_events:
				if frappe.db.exists("Adda Event", event.name):
					frappe.delete_doc("Adda Event", event.name, force=True, ignore_permissions=True)

	def test_get_adda_event_detail(self):
		# Detail by document name
		res = get_adda_event_detail(self.upcoming_event.name)
		self.assertTrue(res.get("success"))
		self.assertEqual(res["event"]["name"], self.upcoming_event.name)
		self.assertEqual(res["event"]["title"], "API Test Upcoming Event")

		# Detail by unique_id
		res_uid = get_adda_event_detail(self.upcoming_event.unique_id)
		self.assertTrue(res_uid.get("success"))
		self.assertEqual(res_uid["event"]["name"], self.upcoming_event.name)

		# Detail for invalid event returns 404
		res_invalid = get_adda_event_detail("nonexistent-event-id")
		self.assertFalse(res_invalid.get("success"))

	def test_create_adda_event_public_request(self):
		frappe.set_user("Guest")
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		start = add_to_date(now, days=12).strftime("%Y-%m-%d %H:%M:%S")
		end = add_to_date(now, days=12, hours=2).strftime("%Y-%m-%d %H:%M:%S")

		res = create_adda_event(
			title="API Test Proposal From Guest",
			type="Adda",
			description="Proposal submitted via public API.",
			start_date_time=start,
			end_date_time=end,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			people_expected=15,
		)
		self.assertTrue(res.get("success"))
		self.assertEqual(res.get("approval_status"), "Pending Review")

		# Verify event created in DB as authoritative Adda Event
		event_doc = frappe.get_doc("Adda Event", res["name"])
		self.assertEqual(event_doc.approval_status, "Pending Review")

	def test_create_adda_event_optional_poster_default(self):
		frappe.set_user("Guest")
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		start = add_to_date(now, days=13).strftime("%Y-%m-%d %H:%M:%S")
		end = add_to_date(now, days=13, hours=2).strftime("%Y-%m-%d %H:%M:%S")

		res = create_adda_event(
			title="API Test Proposal Without Poster",
			type="Adda",
			description="Proposal submitted without poster.",
			start_date_time=start,
			end_date_time=end,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			people_expected=15,
		)
		self.assertTrue(res.get("success"))
		event_doc = frappe.get_doc("Adda Event", res["name"])
		self.assertEqual(event_doc.cover_image, "/assets/adda_space/images/default_event_poster.jpg")
		self.assertEqual(event_doc.image, "/assets/adda_space/images/default_event_poster.jpg")

	def test_register_adda_event_api(self):
		res = register_adda_event(
			event=self.upcoming_event.name,
			full_name="API Registrant",
			mobile="9812345678",
		)
		self.assertTrue(res.get("success"))
		self.assertTrue(res.get("is_new"))
		self.assertEqual(res.get("status"), "Registered")

		# Retry same registration returns already_registered
		res_dup = register_adda_event(
			event=self.upcoming_event.name,
			full_name="API Registrant",
			mobile="9812345678",
		)
		self.assertTrue(res_dup.get("success"))
		self.assertTrue(res_dup.get("already_registered"))

	def test_get_backend_health(self):
		health = get_backend_health()
		self.assertEqual(health.get("database"), "connected")
		self.assertTrue(health.get("adda_events") > 0)
		self.assertIn("Bengaluru", health.get("supported_cities", []))

	def test_room_availability_date_normalization(self):
		# Test with DD-MM-YYYY format
		res_dmy = get_adda_room_availability(date="28-10-2026", city="Bengaluru", room_name="Main Room Bengaluru")
		self.assertEqual(res_dmy.get("status"), "success")
		self.assertEqual(res_dmy.get("date"), "2026-10-28")

		# Test with YYYY-MM-DD format
		res_ymd = get_adda_room_availability(date="2026-10-28", city="Bengaluru", room_name="Main Room Bengaluru")
		self.assertEqual(res_ymd.get("status"), "success")
		self.assertEqual(res_ymd.get("date"), "2026-10-28")

	def test_room_availability_unapproved_request_does_not_block(self):
		# An unapproved Adda Event Request must not cause a false conflict in room availability
		req = frappe.get_doc({
			"doctype": "Adda Event Request",
			"title": "API Test Unapproved Request",
			"event_type": "Adda",
			"description": "Unapproved proposal.",
			"start_date_time": "2026-10-28 10:00:00",
			"end_date_time": "2026-10-28 12:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"status": "Pending Review",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"people_expected": 20,
		}).insert(ignore_permissions=True)

		try:
			res = get_adda_room_availability(
				date="2026-10-28",
				city="Bengaluru",
				room_name="Main Room Bengaluru",
				start_time="10:00",
				end_time="12:00",
			)
			self.assertEqual(res.get("status"), "success")
			# Confirm request does not appear in bookings and room is marked available
			event_ids = [b["event_id"] for b in res.get("bookings", [])]
			self.assertNotIn(req.name, event_ids)
			self.assertTrue(res.get("is_available"))
			self.assertIsNone(res.get("collision"))
		finally:
			frappe.delete_doc("Adda Event Request", req.name, force=True, ignore_permissions=True)

	def test_room_availability_exact_boundary_conditions(self):
		# Create an authoritative Adda Event from 10:00 to 12:00 on 2026-10-28
		ev = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "API Test Boundary Event",
			"type": "Adda",
			"description": "Event from 10 to 12",
			"start_date_time": "2026-10-28 10:00:00",
			"end_date_time": "2026-10-28 12:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
		}).insert(ignore_permissions=True)

		try:
			# 1. Exact overlap (10:00-12:00) -> Collides
			res_exact = get_adda_room_availability(
				date="2026-10-28", room_name="Main Room Bengaluru", start_time="10:00", end_time="12:00"
			)
			self.assertFalse(res_exact.get("is_available"))
			self.assertIsNotNone(res_exact.get("collision"))

			# 2. Overlap partial (11:00-13:00) -> Collides
			res_partial = get_adda_room_availability(
				date="2026-10-28", room_name="Main Room Bengaluru", start_time="11:00", end_time="13:00"
			)
			self.assertFalse(res_partial.get("is_available"))

			# 3. Boundary ending exactly at 10:00 (08:00-10:00) -> Does NOT collide
			res_before = get_adda_room_availability(
				date="2026-10-28", room_name="Main Room Bengaluru", start_time="08:00", end_time="10:00"
			)
			self.assertTrue(res_before.get("is_available"))
			self.assertIsNone(res_before.get("collision"))

			# 4. Boundary starting exactly at 12:00 (12:00-14:00) -> Does NOT collide
			res_after = get_adda_room_availability(
				date="2026-10-28", room_name="Main Room Bengaluru", start_time="12:00", end_time="14:00"
			)
			self.assertTrue(res_after.get("is_available"))
			self.assertIsNone(res_after.get("collision"))
		finally:
			frappe.delete_doc("Adda Event", ev.name, force=True, ignore_permissions=True)

	def test_availability_pending_warning_and_approved_block(self):
		date_str = "2026-11-01"
		for old_ev in frappe.get_all("Adda Event", filters={"title": ["in", ["Kannada Rajyostava", "Nada Habba", "Second Proposal Same Time"]]}, pluck="name"):
			frappe.delete_doc("Adda Event", old_ev, force=True, ignore_permissions=True)

		# 1. Create an Approved Event: 07:00 to 09:00
		app_event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "Kannada Rajyostava",
			"type": "Adda",
			"description": "Approved morning event",
			"start_date_time": f"{date_str} 07:00:00",
			"end_date_time": f"{date_str} 09:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"approval_status": "Approved",
		}).insert(ignore_permissions=True)

		# 2. Create a Pending Event: 14:00 to 16:00
		pend_event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "Nada Habba",
			"type": "Adda",
			"description": "Pending afternoon proposal",
			"start_date_time": f"{date_str} 14:00:00",
			"end_date_time": f"{date_str} 16:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"approval_status": "Pending Review",
		}).insert(ignore_permissions=True)

		try:
			# A. Request colliding with Approved event (08:00 - 09:00) -> BLOCKED
			res_app_clash = get_adda_room_availability(
				date=date_str, room_name="Main Room Bengaluru", start_time="08:00", end_time="09:00"
			)
			self.assertFalse(res_app_clash.get("is_available"))
			self.assertIsNotNone(res_app_clash.get("collision"))
			self.assertEqual(res_app_clash["collision"]["title"], "Kannada Rajyostava")

			# B. Request on the same day after approved event (09:00 - 11:00) -> ALLOWED
			res_after_app = get_adda_room_availability(
				date=date_str, room_name="Main Room Bengaluru", start_time="09:00", end_time="11:00"
			)
			self.assertTrue(res_after_app.get("is_available"))
			self.assertIsNone(res_after_app.get("collision"))

			# C. Request colliding with Pending event (14:30 - 15:30) -> ALLOWED but has WARNING
			res_pend_clash = get_adda_room_availability(
				date=date_str, room_name="Main Room Bengaluru", start_time="14:30", end_time="15:30"
			)
			self.assertTrue(res_pend_clash.get("is_available"))
			self.assertIsNone(res_pend_clash.get("collision"))
			self.assertTrue(res_pend_clash.get("has_pending_collision"))
			self.assertIsNotNone(res_pend_clash.get("pending_collision"))
			self.assertEqual(res_pend_clash["pending_collision"]["title"], "Nada Habba")
			self.assertIn("Already there is a pending event", res_pend_clash.get("warning", ""))

			# D. Attempting to create an event overlapping with Approved event raises ValidationError
			with self.assertRaises(frappe.ValidationError):
				create_adda_event(
					title="Colliding with Approved",
					description="Desc",
					start_date_time=f"{date_str} 08:00:00",
					end_date_time=f"{date_str} 09:00:00",
					city="Bengaluru",
					room_name="Main Room Bengaluru",
				)

			# E. Creating an event overlapping with Pending event SUCCEEDS as Pending proposal
			res_prop = create_adda_event(
				title="Second Proposal Same Time",
				description="Allowed proposal",
				start_date_time=f"{date_str} 14:00:00",
				end_date_time=f"{date_str} 16:00:00",
				city="Bengaluru",
				room_name="Main Room Bengaluru",
			)
			self.assertTrue(res_prop.get("success"))
			frappe.delete_doc("Adda Event", res_prop["name"], force=True, ignore_permissions=True)
		finally:
			frappe.delete_doc("Adda Event", app_event.name, force=True, ignore_permissions=True)
			frappe.delete_doc("Adda Event", pend_event.name, force=True, ignore_permissions=True)

	def test_calendar_and_availability_agree(self):
		# Ensure calendar API (get_adda_events) and availability API (get_adda_room_availability)
		# read the same event record
		ev = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "API Test Consistent Event",
			"type": "Adda",
			"description": "Calendar and availability consistency test.",
			"start_date_time": "2026-10-28 14:00:00",
			"end_date_time": "2026-10-28 16:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
		}).insert(ignore_permissions=True)

		try:
			# Check availability API
			avail_res = get_adda_room_availability(date="2026-10-28", city="Bengaluru", room_name="Main Room Bengaluru")
			avail_ids = [b["event_id"] for b in avail_res.get("bookings", [])]
			self.assertIn(ev.name, avail_ids)

			# Check calendar API with start_date and end_date
			cal_res = get_adda_events(start_date="2026-10-28", end_date="2026-10-28", city="Bengaluru", event_type="all")
			cal_ids = [e["name"] for e in cal_res.get("events", [])]
			self.assertIn(ev.name, cal_ids)
		finally:
			frappe.delete_doc("Adda Event", ev.name, force=True, ignore_permissions=True)

	def test_format_event_payload_poster_security(self):
		from adda_space.api.events import _format_event_payload

		# Public file URL is preserved
		payload_pub = _format_event_payload({"cover_image": "/files/test_poster.png", "title": "Test Public"})
		self.assertIn("/files/test_poster.png", payload_pub["cover_image"])

		# External HTTPS URL is preserved
		payload_ext = _format_event_payload({"cover_image": "https://example.com/poster.jpg", "title": "Test Ext"})
		self.assertEqual(payload_ext["cover_image"], "https://example.com/poster.jpg")

		# Private file for guest returns None to avoid broken 403 img in browser
		frappe.set_user("Guest")
		payload_priv_guest = _format_event_payload({"cover_image": "/private/files/secret.png", "title": "Test Priv"})
		self.assertIsNone(payload_priv_guest["cover_image"])

	def test_website_creation_and_reference_id_stability(self):
		frappe.set_user("Guest")
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		start = add_to_date(now, days=20).strftime("%Y-%m-%d %H:%M:%S")
		end = add_to_date(now, days=20, hours=2).strftime("%Y-%m-%d %H:%M:%S")

		# 1. Create event via website API
		res = create_adda_event(
			title="API Test Website Proposal",
			type="Adda",
			description="Submitted via website form.",
			start_date_time=start,
			end_date_time=end,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			people_expected=25,
		)
		self.assertTrue(res.get("success"))
		ref_id = res.get("name")
		self.assertTrue(ref_id)

		# 2. Locate event in Frappe Desk using exact reference ID
		frappe.set_user("Administrator")
		desk_event = frappe.get_doc("Adda Event", ref_id)
		self.assertEqual(desk_event.name, ref_id)
		self.assertEqual(desk_event.title, "API Test Website Proposal")
		self.assertEqual(desk_event.approval_status, "Pending Review")

		# 3. Confirm no duplicate event was created
		count = frappe.db.count("Adda Event", filters={"name": ref_id})
		self.assertEqual(count, 1)

		# 4. Check Adda Space calendar (with include_pending=1)
		cal = get_adda_events(time_scope="upcoming", include_pending="1")
		event_names = [e["name"] for e in cal.get("events", [])]
		self.assertIn(ref_id, event_names)

		# 5. Admin approves proposal in Desk -> ID does NOT change
		desk_event.approve()
		desk_event.reload()
		self.assertEqual(desk_event.name, ref_id)
		self.assertEqual(desk_event.approval_status, "Approved")

		# 6. Check calendar without include_pending -> now visible as Approved
		cal_pub = get_adda_events(time_scope="upcoming")
		self.assertIn(ref_id, [e["name"] for e in cal_pub.get("events", [])])

		frappe.delete_doc("Adda Event", ref_id, force=True, ignore_permissions=True)

	def test_website_submit_then_update_preserves_identity(self):
		frappe.set_user("Guest")
		now = now_datetime().replace(hour=14, minute=0, second=0, microsecond=0)
		start = add_to_date(now, days=22).strftime("%Y-%m-%d %H:%M:%S")
		end = add_to_date(now, days=22, hours=2).strftime("%Y-%m-%d %H:%M:%S")

		# 1. Submit initial event proposal
		initial_res = create_adda_event(
			title="API Test Initial Proposal",
			type="Adda",
			description="Initial proposal content.",
			start_date_time=start,
			end_date_time=end,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			approval_status="Pending Review",
		)
		self.assertTrue(initial_res.get("success"))
		event_id = initial_res["name"]
		self.assertEqual(initial_res.get("approval_status"), "Pending Review")

		# 2. Update the event passing existing event_id
		update_res = create_adda_event(
			event_id=event_id,
			title="API Test Updated Proposal",
			type="Adda",
			description="Updated final description.",
			start_date_time=start,
			end_date_time=end,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			approval_status="Pending Review",
		)
		self.assertTrue(update_res.get("success"))
		self.assertEqual(update_res["name"], event_id)
		self.assertEqual(update_res.get("approval_status"), "Pending Review")

		# Confirm only ONE document exists with this ID
		frappe.set_user("Administrator")
		count = frappe.db.count("Adda Event", filters={"name": event_id})
		self.assertEqual(count, 1)

		# Event appears on calendar with include_pending=1
		cal_submitted = get_adda_events(time_scope="upcoming", include_pending="1")
		self.assertIn(event_id, [e["name"] for e in cal_submitted.get("events", [])])

		frappe.delete_doc("Adda Event", event_id, force=True, ignore_permissions=True)

	def test_consecutive_event_creations_do_not_replace_previous_event(self):
		"""
		Critical regression test:
		1. Create Event A for 2026-10-28.
		2. Create Event B for 2026-10-30.
		3. Verify Event A remains on 2026-10-28 with original title, date, and status.
		4. Verify Event B is on 2026-10-30 with a distinct document name.
		5. Verify both records exist simultaneously in DB.
		6. Verify both records appear simultaneously in calendar API.
		7. Verify explicit edit still updates existing record without duplicate.
		"""
		frappe.set_user("Guest")

		# 1. Create Event A for October 28
		res_a = create_adda_event(
			title="Event A on Oct 28",
			type="Adda",
			description="First event details.",
			start_date_time="2026-10-28 10:00:00",
			end_date_time="2026-10-28 12:00:00",
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			people_expected=20,
		)
		self.assertTrue(res_a.get("success"))
		id_a = res_a["name"]
		self.assertTrue(id_a)

		# Verify Event A is on calendar for Oct 28
		cal_a = get_adda_events(start_date="2026-10-28", end_date="2026-10-28", include_pending="1")
		self.assertIn(id_a, [e["name"] for e in cal_a.get("events", [])])

		# 2. Create Event B for October 30 (even if a stale client passed id_a)
		res_b = create_adda_event(
			name=id_a,  # Simulating stale browser reference ID leak
			title="Event B on Oct 30",
			type="Adda",
			description="Second event details.",
			start_date_time="2026-10-30 14:00:00",
			end_date_time="2026-10-30 16:00:00",
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			people_expected=30,
		)
		self.assertTrue(res_b.get("success"))
		id_b = res_b["name"]
		self.assertTrue(id_b)

		try:
			# Verify Event A and Event B have distinct document names
			self.assertNotEqual(id_a, id_b, "Event B must receive its own distinct document name and not replace Event A")

			# Verify both records exist in DB
			frappe.set_user("Administrator")
			self.assertTrue(frappe.db.exists("Adda Event", id_a))
			self.assertTrue(frappe.db.exists("Adda Event", id_b))

			# Verify Event A was NOT modified
			doc_a = frappe.get_doc("Adda Event", id_a)
			self.assertEqual(doc_a.title, "Event A on Oct 28")
			self.assertEqual(str(doc_a.start_date_time)[:19], "2026-10-28 10:00:00")
			self.assertEqual(str(doc_a.end_date_time)[:19], "2026-10-28 12:00:00")
			self.assertEqual(doc_a.approval_status, "Pending Review")

			# Verify Event B has its own correct values
			doc_b = frappe.get_doc("Adda Event", id_b)
			self.assertEqual(doc_b.title, "Event B on Oct 30")
			self.assertEqual(str(doc_b.start_date_time)[:19], "2026-10-30 14:00:00")
			self.assertEqual(str(doc_b.end_date_time)[:19], "2026-10-30 16:00:00")
			self.assertEqual(doc_b.approval_status, "Pending Review")

			# Verify both events appear simultaneously in calendar
			cal_both = get_adda_events(start_date="2026-10-28", end_date="2026-10-30", include_pending="1")
			events_found = {e["name"]: e for e in cal_both.get("events", [])}
			self.assertIn(id_a, events_found)
			self.assertIn(id_b, events_found)
			self.assertEqual(str(events_found[id_a]["start_date_time"])[:10], "2026-10-28")
			self.assertEqual(str(events_found[id_b]["start_date_time"])[:10], "2026-10-30")

			# 3. Verify authorized edit action updates in place without creating a duplicate
			edit_res = create_adda_event(
				event_id=id_a,
				action="edit",
				title="Event A Updated Title",
				type="Adda",
				description="Updated description.",
				start_date_time="2026-10-28 10:00:00",
				end_date_time="2026-10-28 12:00:00",
				city="Bengaluru",
				cover_image="/assets/adda_space/images/adda_space_logo.png",
			)
			self.assertEqual(edit_res["name"], id_a)
			doc_a_updated = frappe.get_doc("Adda Event", id_a)
			self.assertEqual(doc_a_updated.title, "Event A Updated Title")
			self.assertEqual(frappe.db.count("Adda Event", filters={"title": "Event A Updated Title"}), 1)

			# 4. Verify approval workflow
			doc_a_updated.approve()
			doc_a_updated.reload()
			self.assertEqual(doc_a_updated.approval_status, "Approved")
			self.assertEqual(doc_a_updated.name, id_a)

		finally:
			frappe.delete_doc("Adda Event", id_a, force=True, ignore_permissions=True)
			frappe.delete_doc("Adda Event", id_b, force=True, ignore_permissions=True)

	def test_hosting_creates_event_never_registration(self):
		"""
		Ensure hosting workflow strictly creates an Adda Event record and
		NEVER creates an Adda Event Registration record.
		"""
		regs_before = frappe.db.count("Adda Event Registration")
		events_before = frappe.db.count("Adda Event")

		event_res = create_adda_event(
			title="Community Gardening Workshop",
			type="Adda",
			description="Learn organic composting and urban gardening.",
			start_date_time="2026-11-05 10:00:00",
			end_date_time="2026-11-05 12:00:00",
			city="Bengaluru",
			room_name="Hall Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
		)

		self.assertTrue(event_res.get("name"))
		event_id = event_res["name"]

		try:
			# Verify an Adda Event was created
			self.assertEqual(frappe.db.count("Adda Event"), events_before + 1)
			doc = frappe.get_doc("Adda Event", event_id)
			self.assertEqual(doc.title, "Community Gardening Workshop")
			self.assertEqual(doc.approval_status, "Pending Review")

			# Verify ZERO registrations were created during hosting
			self.assertEqual(frappe.db.count("Adda Event Registration"), regs_before)

			# Verify checking registrations for this event returns 0
			event_regs = frappe.get_all("Adda Event Registration", filters={"event": event_id})
			self.assertEqual(len(event_regs), 0)

		finally:
			frappe.delete_doc("Adda Event", event_id, force=True, ignore_permissions=True)

	def test_registration_creates_registration_never_modifies_event(self):
		"""
		Ensure participant registration strictly creates an Adda Event Registration record
		and does not modify the target Adda Event document identity or status.
		"""
		# Create and approve an event for registration
		event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "Clean Water Circle",
			"type": "Adda",
			"description": "Civic monitoring of neighborhood lake quality.",
			"start_date_time": "2026-11-10 10:00:00",
			"end_date_time": "2026-11-10 12:00:00",
			"city": "Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
			"capacity": 50,
		}).insert(ignore_permissions=True)

		event_id = event.name
		events_count_before = frappe.db.count("Adda Event")

		try:
			# Register a participant
			reg_res = register_adda_event(
				event=event_id,
				mobile="9876543210",
				full_name="Asha Kumar",
			)

			self.assertTrue(reg_res.get("registration_name"))
			reg_id = reg_res["registration_name"]
			self.assertEqual(reg_res.get("status"), "Registered")

			# Verify event count remains identical (no new event created)
			self.assertEqual(frappe.db.count("Adda Event"), events_count_before)

			# Verify target event document was NOT modified
			event_reloaded = frappe.get_doc("Adda Event", event_id)
			self.assertEqual(event_reloaded.title, "Clean Water Circle")
			self.assertEqual(event_reloaded.approval_status, "Approved")
			self.assertEqual(event_reloaded.name, event_id)

			# Verify Adda Event Registration was created and properly linked
			reg_doc = frappe.get_doc("Adda Event Registration", reg_id)
			self.assertEqual(reg_doc.event, event_id)
			self.assertTrue("9876543210" in reg_doc.mobile)
			self.assertEqual(reg_doc.full_name, "Asha Kumar")

		finally:
			frappe.db.delete("Adda Event Registration", {"event": event_id})
			frappe.delete_doc("Adda Event", event_id, force=True, ignore_permissions=True)

	def test_click_future_date_and_create_event(self):
		"""
		Scenario 3: Click an eligible future date, check availability, and create a gathering for that date.
		Ensures date is preserved, event is created with unique name, and no RSVP is created.
		"""
		future_date = "2026-11-20"
		# Verify room availability on this future date
		avail = get_adda_room_availability(
			date=future_date,
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			start_time="14:00",
			end_time="16:00",
		)
		self.assertEqual(avail.get("status"), "success")
		self.assertTrue(avail.get("is_available"))

		regs_before = frappe.db.count("Adda Event Registration")

		# Create event for this future date
		res = create_adda_event(
			title="Future Date Solar Hackathon",
			description="Neighbourhood energy mapping circle.",
			start=f"{future_date} 14:00:00",
			end=f"{future_date} 16:00:00",
			city="Bengaluru",
			room_name="Main Room Bengaluru",
			cover_image="/assets/adda_space/images/adda_space_logo.png",
			mode="Offline",
		)

		self.assertTrue(res.get("name"))
		event_id = res["name"]

		try:
			doc = frappe.get_doc("Adda Event", event_id)
			self.assertEqual(doc.title, "Future Date Solar Hackathon")
			self.assertTrue(str(doc.start_date_time).startswith(future_date))
			self.assertEqual(doc.approval_status, "Pending Review")

			# Zero registrations created as side-effect
			self.assertEqual(frappe.db.count("Adda Event Registration"), regs_before)
		finally:
			frappe.delete_doc("Adda Event", event_id, force=True, ignore_permissions=True)

	def test_next_month_navigation_and_date_range_queries(self):
		"""
		Scenario 4: Navigate to next month and select a future date.
		Ensures date range query for next month correctly retrieves events in that calendar view.
		"""
		next_month_date = "2026-11-15"
		event = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "Next Month Climate Action Meetup",
			"type": "Adda",
			"description": "Planning seasonal composting in Bengaluru.",
			"start_date_time": f"{next_month_date} 10:00:00",
			"end_date_time": f"{next_month_date} 12:00:00",
			"city": "Bengaluru",
			"room_name": "Main Room Bengaluru",
			"cover_image": "/assets/adda_space/images/adda_space_logo.png",
			"approval_status": "Approved",
			"capacity": 30,
		}).insert(ignore_permissions=True)

		try:
			# Query covering November 2026
			res = get_adda_events(
				city="Bengaluru",
				start_date="2026-11-01",
				end_date="2026-11-30",
				event_type="all",
				include_pending=1,
				page_length=100,
			)

			self.assertTrue(res.get("success"))
			event_names = [e.get("name") for e in res.get("events", [])]
			self.assertIn(event.name, event_names)

			# Verify availability check for next month date
			avail = get_adda_room_availability(
				date=next_month_date,
				city="Bengaluru",
				room_name="Main Room Bengaluru",
				start_time="10:00",
				end_time="12:00",
			)
			self.assertEqual(avail.get("status"), "success")
			self.assertFalse(avail.get("is_available"))
			self.assertEqual(avail.get("collision", {}).get("event_id"), event.name)
		finally:
			frappe.delete_doc("Adda Event", event.name, force=True, ignore_permissions=True)

	def test_error_handling_and_validations_displayed_clearly(self):
		"""
		Scenario 10: Verify errors, validations, and restrictions return clear, actionable feedback.
		"""
		# 1. Registration missing mobile
		res_no_mobile = register_adda_event(
			event=self.upcoming_event.name,
			mobile="",
		)
		self.assertFalse(res_no_mobile.get("success"))
		self.assertEqual(res_no_mobile.get("status"), "Rejected")
		self.assertIn("mobile", res_no_mobile.get("error", "").lower())

		# 2. Registration missing event identifier
		res_no_event = register_adda_event(
			event="",
			mobile="9876543210",
		)
		self.assertFalse(res_no_event.get("success"))
		self.assertEqual(res_no_event.get("status"), "Rejected")
		self.assertIn("identifier is required", res_no_event.get("error", "").lower())

		# 3. Registration non-existent event
		res_not_found = register_adda_event(
			event="NON-EXISTENT-EVENT-12345",
			mobile="9876543210",
		)
		self.assertFalse(res_not_found.get("success"))
		self.assertEqual(res_not_found.get("status"), "Rejected")
		self.assertIn("not found", res_not_found.get("error", "").lower())

		# 4. Event creation missing mandatory fields throws clear error
		with self.assertRaises(frappe.ValidationError):
			create_adda_event(
				title="",
				description="",
				city="Bengaluru",
				cover_image="/assets/adda_space/images/adda_space_logo.png",
			)

		# 5. Duplicate registration returns clear duplicate status
		reg1 = register_adda_event(
			event=self.upcoming_event.name,
			mobile="9876500001",
			full_name="Duplicate Test User",
		)
		self.assertTrue(reg1.get("success"))
		self.assertEqual(reg1.get("status"), "Registered")

		reg2 = register_adda_event(
			event=self.upcoming_event.name,
			mobile="9876500001",
			full_name="Duplicate Test User",
		)
		self.assertTrue(reg2.get("success"))
		self.assertTrue(reg2.get("already_registered"))
		self.assertEqual(reg2.get("registration_name"), reg1.get("registration_name"))

		# Cleanup
		frappe.db.delete("Adda Event Registration", {"event": self.upcoming_event.name})

	def test_past_event_detection_and_multi_day_scenarios(self):
		"""Verify past event detection for:
		1. Event that ended yesterday -> is_past is True
		2. Event that ends later today -> is_past is False
		3. Upcoming event -> is_past is False
		4. Pending event -> status preserved and is_past accurately reflects actual date/time
		5. Multi-day event whose end date is in the future -> is_past is False
		"""
		now = now_datetime()

		# 1. Event that ended yesterday
		ended_yesterday = {
			"start_date_time": add_to_date(now, days=-1, hours=-2),
			"end_date_time": add_to_date(now, days=-1),
			"title": "Ended Yesterday Gathering",
			"approval_status": "Approved",
		}
		self.assertTrue(_is_event_past(ended_yesterday, now_dt=now))

		# 2. Event that ends later today (started earlier, ends in future today)
		ends_later_today = {
			"start_date_time": add_to_date(now, hours=-1),
			"end_date_time": add_to_date(now, hours=2),
			"title": "Active Today Gathering",
			"approval_status": "Approved",
		}
		self.assertFalse(_is_event_past(ends_later_today, now_dt=now))

		# 3. Upcoming event (starts and ends tomorrow)
		upcoming_event = {
			"start_date_time": add_to_date(now, days=1),
			"end_date_time": add_to_date(now, days=1, hours=2),
			"title": "Tomorrow Gathering",
			"approval_status": "Approved",
		}
		self.assertFalse(_is_event_past(upcoming_event, now_dt=now))

		# 4. Pending event (pending review preserves approval_status and accurately reports is_past)
		pending_future = {
			"start_date_time": add_to_date(now, days=2),
			"end_date_time": add_to_date(now, days=2, hours=2),
			"title": "Pending Future Gathering",
			"approval_status": "Pending Review",
		}
		self.assertFalse(_is_event_past(pending_future, now_dt=now))

		pending_past = {
			"start_date_time": add_to_date(now, days=-3),
			"end_date_time": add_to_date(now, days=-2),
			"title": "Pending Past Gathering",
			"approval_status": "Pending Review",
		}
		self.assertTrue(_is_event_past(pending_past, now_dt=now))

		# 5. Multi-day event whose end date is still in the future
		multi_day_future = {
			"start_date_time": add_to_date(now, days=-2),
			"end_date_time": add_to_date(now, days=2),
			"title": "Multi-Day Festival",
			"approval_status": "Approved",
		}
		self.assertFalse(
			_is_event_past(multi_day_future, now_dt=now),
			"Multi-day event whose end date is in future must NOT be marked past"
		)

		# 6. Specific verification for October 7 (past) and October 28 (upcoming) relative to 2026-10-27
		ref_now = get_datetime("2026-10-27 12:00:00")
		oct7_event = {
			"start_date_time": "2026-10-07 10:00:00",
			"end_date_time": "2026-10-07 12:00:00",
			"title": "October 7 Gathering",
			"approval_status": "Approved",
		}
		self.assertTrue(_is_event_past(oct7_event, now_dt=ref_now))

		oct28_event = {
			"start_date_time": "2026-10-28 10:00:00",
			"end_date_time": "2026-10-28 12:00:00",
			"title": "October 28 Gathering",
			"approval_status": "Approved",
		}
		self.assertFalse(_is_event_past(oct28_event, now_dt=ref_now))

	def test_get_city_coordinator_api(self):
		# Clean up existing test coordinator
		for c in frappe.get_all("City Coordinator", filters={"city": "Bengaluru"}, pluck="name"):
			frappe.delete_doc("City Coordinator", c, force=True, ignore_permissions=True)

		# No coordinator assigned yet
		res = get_city_coordinator(city="Bengaluru")
		self.assertTrue(res.get("success"))
		self.assertIsNone(res.get("coordinator"))
		self.assertIn("No active coordinator", res.get("message"))

		# Insert active coordinator
		coord = frappe.get_doc({
			"doctype": "City Coordinator",
			"coordinator_name": "API Test Coordinator",
			"city": "Bengaluru",
			"whatsapp_number": "90350 54940",
			"role_title": "City Lead",
			"is_active": 1,
		}).insert(ignore_permissions=True)

		try:
			res2 = get_city_coordinator(city="Bengaluru")
			self.assertTrue(res2.get("success"))
			c_data = res2.get("coordinator")
			self.assertIsNotNone(c_data)
			self.assertEqual(c_data["coordinator_name"], "API Test Coordinator")
			self.assertEqual(c_data["normalized_phone"], "919035054940")
			self.assertNotIn("opening_time", c_data)
			self.assertNotIn("closing_time", c_data)
			self.assertNotIn("formatted_opening_time", c_data)
			self.assertNotIn("formatted_closing_time", c_data)
			self.assertNotIn("hours_note", c_data)
			self.assertNotIn("email", c_data)
		finally:
			frappe.delete_doc("City Coordinator", coord.name, force=True, ignore_permissions=True)
			# Restore active coordinator for Bengaluru
			if not frappe.db.exists("City Coordinator", {"city": "Bengaluru", "is_active": 1}):
				frappe.get_doc({
					"doctype": "City Coordinator",
					"coordinator_name": "Chiku",
					"city": "Bengaluru",
					"whatsapp_number": "90350 54940",
					"role_title": "City Coordinator",
					"is_active": 1,
				}).insert(ignore_permissions=True)

	def test_get_city_coordinator_invalid_city(self):
		with self.assertRaises(frappe.ValidationError):
			get_city_coordinator(city="UnknownCity123")

	def test_get_adda_rooms_returns_operating_hours_and_timezone(self):
		res = get_adda_rooms(city="Bengaluru")
		self.assertEqual(res.get("status"), "success")
		rooms = res.get("rooms", [])
		self.assertTrue(len(rooms) > 0)
		main_room = next((r for r in rooms if r["room_name"] == "Main Room Bengaluru"), None)
		self.assertIsNotNone(main_room)
		self.assertEqual(main_room["opening_time"], "06:00:00")
		self.assertEqual(main_room["closing_time"], "23:00:00")
		self.assertEqual(main_room["formatted_opening_time"], "6:00 AM")
		self.assertEqual(main_room["formatted_closing_time"], "11:00 PM")
		self.assertEqual(main_room["timezone"], "Asia/Kolkata")

	def test_room_operating_hours_validation_rules(self):
		room_name = "Rule Test Room Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"capacity": 25,
			"opening_time": "10:00:00",
			"closing_time": "18:00:00",
			"is_active": 1,
		}).insert(ignore_permissions=True)

		frappe.set_user("Guest")
		date_str = "2026-11-20"

		try:
			# 1. Inside operating hours: 10:00 to 12:00 -> Allowed
			res_ok1 = create_adda_event(
				title="Rule Inside 1",
				description="Event inside hours",
				start_date_time=f"{date_str} 10:00:00",
				end_date_time=f"{date_str} 12:00:00",
				city="Bengaluru",
				room_name=room_name,
			)
			self.assertTrue(res_ok1.get("success"))
			frappe.delete_doc("Adda Event", res_ok1["name"], force=True, ignore_permissions=True)

			# 2. Inside operating hours: 14:00 to 17:00 -> Allowed
			res_ok2 = create_adda_event(
				title="Rule Inside 2",
				description="Event inside hours",
				start_date_time=f"{date_str} 14:00:00",
				end_date_time=f"{date_str} 17:00:00",
				city="Bengaluru",
				room_name=room_name,
			)
			self.assertTrue(res_ok2.get("success"))
			frappe.delete_doc("Adda Event", res_ok2["name"], force=True, ignore_permissions=True)

			# 3. Inside operating hours: 10:00 to 18:00 (full day) -> Allowed
			res_ok3 = create_adda_event(
				title="Rule Full Day",
				description="Event full operating day",
				start_date_time=f"{date_str} 10:00:00",
				end_date_time=f"{date_str} 18:00:00",
				city="Bengaluru",
				room_name=room_name,
			)
			self.assertTrue(res_ok3.get("success"))
			frappe.delete_doc("Adda Event", res_ok3["name"], force=True, ignore_permissions=True)

			# 4. Starting before opening: 09:00 to 11:00 -> Rejected
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Rule Before Opening",
					description="Starts early",
					start_date_time=f"{date_str} 09:00:00",
					end_date_time=f"{date_str} 11:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("must start at or after 10:00 AM", str(ctx.exception))

			# 5. Ending after closing: 17:00 to 19:00 -> Rejected
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Rule After Closing",
					description="Ends late",
					start_date_time=f"{date_str} 17:00:00",
					end_date_time=f"{date_str} 19:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("finish by 6:00 PM", str(ctx.exception))

			# 6. Outside operating hours: 18:00 to 19:00 -> Rejected
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Rule Fully After",
					description="After hours",
					start_date_time=f"{date_str} 18:00:00",
					end_date_time=f"{date_str} 19:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("must start at or after 10:00 AM and finish by 6:00 PM", str(ctx.exception))

			# 7. End time earlier than start time: 14:00 to 12:00 -> Rejected
			with self.assertRaises(frappe.ValidationError):
				create_adda_event(
					title="Rule Inverted Times",
					description="Inverted",
					start_date_time=f"{date_str} 14:00:00",
					end_date_time=f"{date_str} 12:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)


class TestUploadEventPoster(IntegrationTestCase):
	def setUp(self):
		self.created_files = []
		self._orig_request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._orig_request
		frappe.set_user("Administrator")
		for file_name in self.created_files:
			if frappe.db.exists("File", file_name):
				frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	def _set_mock_upload(self, filename, content_bytes):
		import io
		from types import SimpleNamespace

		stream = io.BytesIO(content_bytes)
		uploaded = SimpleNamespace(filename=filename, stream=stream, read=stream.read)
		frappe.local.request = SimpleNamespace(files={"file": uploaded})

	def test_guest_can_upload_valid_png_poster(self):
		frappe.set_user("Guest")
		png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
		self._set_mock_upload("my poster (1).png", png_bytes)

		res = upload_event_poster()
		self.assertTrue(res.get("file_url"))
		self.assertTrue(res.get("name"))
		self.created_files.append(res["name"])

		file_doc = frappe.get_doc("File", res["name"])
		self.assertEqual(file_doc.is_private, 0)
		self.assertTrue(file_doc.file_url.startswith("/files/"))

	def test_guest_can_upload_valid_jpg_and_webp(self):
		frappe.set_user("Guest")
		self._set_mock_upload("poster.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
		jpg_res = upload_event_poster()
		self.assertTrue(jpg_res.get("file_url"))
		self.created_files.append(jpg_res["name"])

		self._set_mock_upload("poster.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16)
		webp_res = upload_event_poster()
		self.assertTrue(webp_res.get("file_url"))
		self.created_files.append(webp_res["name"])

	def test_rejects_missing_file(self):
		from types import SimpleNamespace

		frappe.set_user("Guest")
		frappe.local.request = SimpleNamespace(files={})
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_disallowed_extension(self):
		frappe.set_user("Guest")
		self._set_mock_upload("payload.svg", b"<svg></svg>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_spoofed_magic_bytes(self):
		frappe.set_user("Guest")
		self._set_mock_upload("evil.png", b"<script>alert(1)</script>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_oversized_file(self):
		frappe.set_user("Guest")
		too_large = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
		self._set_mock_upload("huge.png", too_large)
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_room_missing_operating_hours_blocks_event_creation(self):
		room_name = "No Hours Room Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		room = frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"capacity": 20,
			"is_active": 0,
		}).insert(ignore_permissions=True)
		frappe.db.set_value("Adda Room", room_name, "is_active", 1, update_modified=False)

		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Event in Room Without Hours",
					description="Should be blocked",
					start_date_time="2026-11-20 11:00:00",
					end_date_time="2026-11-20 13:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("Operating hours are not configured", str(ctx.exception))
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)


class TestUploadEventPoster(IntegrationTestCase):
	def setUp(self):
		self.created_files = []
		self._orig_request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._orig_request
		frappe.set_user("Administrator")
		for file_name in self.created_files:
			if frappe.db.exists("File", file_name):
				frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	def _set_mock_upload(self, filename, content_bytes):
		import io
		from types import SimpleNamespace

		stream = io.BytesIO(content_bytes)
		uploaded = SimpleNamespace(filename=filename, stream=stream, read=stream.read)
		frappe.local.request = SimpleNamespace(files={"file": uploaded})

	def test_guest_can_upload_valid_png_poster(self):
		frappe.set_user("Guest")
		png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
		self._set_mock_upload("my poster (1).png", png_bytes)

		res = upload_event_poster()
		self.assertTrue(res.get("file_url"))
		self.assertTrue(res.get("name"))
		self.created_files.append(res["name"])

		file_doc = frappe.get_doc("File", res["name"])
		self.assertEqual(file_doc.is_private, 0)
		self.assertTrue(file_doc.file_url.startswith("/files/"))

	def test_guest_can_upload_valid_jpg_and_webp(self):
		frappe.set_user("Guest")
		self._set_mock_upload("poster.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
		jpg_res = upload_event_poster()
		self.assertTrue(jpg_res.get("file_url"))
		self.created_files.append(jpg_res["name"])

		self._set_mock_upload("poster.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16)
		webp_res = upload_event_poster()
		self.assertTrue(webp_res.get("file_url"))
		self.created_files.append(webp_res["name"])

	def test_rejects_missing_file(self):
		from types import SimpleNamespace

		frappe.set_user("Guest")
		frappe.local.request = SimpleNamespace(files={})
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_disallowed_extension(self):
		frappe.set_user("Guest")
		self._set_mock_upload("payload.svg", b"<svg></svg>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_spoofed_magic_bytes(self):
		frappe.set_user("Guest")
		self._set_mock_upload("evil.png", b"<script>alert(1)</script>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_oversized_file(self):
		frappe.set_user("Guest")
		too_large = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
		self._set_mock_upload("huge.png", too_large)
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_inactive_room_blocks_event_creation(self):
		room_name = "Inactive Test Room Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"capacity": 20,
			"opening_time": "10:00:00",
			"closing_time": "18:00:00",
			"is_active": 0,
		}).insert(ignore_permissions=True)

		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Event in Inactive Room",
					description="Should be blocked",
					start_date_time="2026-11-20 11:00:00",
					end_date_time="2026-11-20 13:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("is not active", str(ctx.exception))
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)


class TestUploadEventPoster(IntegrationTestCase):
	def setUp(self):
		self.created_files = []
		self._orig_request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._orig_request
		frappe.set_user("Administrator")
		for file_name in self.created_files:
			if frappe.db.exists("File", file_name):
				frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	def _set_mock_upload(self, filename, content_bytes):
		import io
		from types import SimpleNamespace

		stream = io.BytesIO(content_bytes)
		uploaded = SimpleNamespace(filename=filename, stream=stream, read=stream.read)
		frappe.local.request = SimpleNamespace(files={"file": uploaded})

	def test_guest_can_upload_valid_png_poster(self):
		frappe.set_user("Guest")
		png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
		self._set_mock_upload("my poster (1).png", png_bytes)

		res = upload_event_poster()
		self.assertTrue(res.get("file_url"))
		self.assertTrue(res.get("name"))
		self.created_files.append(res["name"])

		file_doc = frappe.get_doc("File", res["name"])
		self.assertEqual(file_doc.is_private, 0)
		self.assertTrue(file_doc.file_url.startswith("/files/"))

	def test_guest_can_upload_valid_jpg_and_webp(self):
		frappe.set_user("Guest")
		self._set_mock_upload("poster.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
		jpg_res = upload_event_poster()
		self.assertTrue(jpg_res.get("file_url"))
		self.created_files.append(jpg_res["name"])

		self._set_mock_upload("poster.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16)
		webp_res = upload_event_poster()
		self.assertTrue(webp_res.get("file_url"))
		self.created_files.append(webp_res["name"])

	def test_rejects_missing_file(self):
		from types import SimpleNamespace

		frappe.set_user("Guest")
		frappe.local.request = SimpleNamespace(files={})
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_disallowed_extension(self):
		frappe.set_user("Guest")
		self._set_mock_upload("payload.svg", b"<svg></svg>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_spoofed_magic_bytes(self):
		frappe.set_user("Guest")
		self._set_mock_upload("evil.png", b"<script>alert(1)</script>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_oversized_file(self):
		frappe.set_user("Guest")
		too_large = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
		self._set_mock_upload("huge.png", too_large)
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_backend_enforces_authoritative_room_hours_ignoring_client_tampering(self):
		room_name = "Authoritative Room Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"capacity": 20,
			"opening_time": "11:00:00",
			"closing_time": "17:00:00",
			"is_active": 1,
		}).insert(ignore_permissions=True)

		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Tampered Request Attempt",
					description="Attempting to start at 9 AM",
					start_date_time="2026-11-20 09:00:00",
					end_date_time="2026-11-20 12:00:00",
					city="Bengaluru",
					room_name=room_name,
					opening_time="08:00:00",
					closing_time="22:00:00",
				)
			self.assertIn("must start at or after 11:00 AM", str(ctx.exception))
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)


class TestUploadEventPoster(IntegrationTestCase):
	def setUp(self):
		self.created_files = []
		self._orig_request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._orig_request
		frappe.set_user("Administrator")
		for file_name in self.created_files:
			if frappe.db.exists("File", file_name):
				frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	def _set_mock_upload(self, filename, content_bytes):
		import io
		from types import SimpleNamespace

		stream = io.BytesIO(content_bytes)
		uploaded = SimpleNamespace(filename=filename, stream=stream, read=stream.read)
		frappe.local.request = SimpleNamespace(files={"file": uploaded})

	def test_guest_can_upload_valid_png_poster(self):
		frappe.set_user("Guest")
		png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
		self._set_mock_upload("my poster (1).png", png_bytes)

		res = upload_event_poster()
		self.assertTrue(res.get("file_url"))
		self.assertTrue(res.get("name"))
		self.created_files.append(res["name"])

		file_doc = frappe.get_doc("File", res["name"])
		self.assertEqual(file_doc.is_private, 0)
		self.assertTrue(file_doc.file_url.startswith("/files/"))

	def test_guest_can_upload_valid_jpg_and_webp(self):
		frappe.set_user("Guest")
		self._set_mock_upload("poster.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
		jpg_res = upload_event_poster()
		self.assertTrue(jpg_res.get("file_url"))
		self.created_files.append(jpg_res["name"])

		self._set_mock_upload("poster.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16)
		webp_res = upload_event_poster()
		self.assertTrue(webp_res.get("file_url"))
		self.created_files.append(webp_res["name"])

	def test_rejects_missing_file(self):
		from types import SimpleNamespace

		frappe.set_user("Guest")
		frappe.local.request = SimpleNamespace(files={})
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_disallowed_extension(self):
		frappe.set_user("Guest")
		self._set_mock_upload("payload.svg", b"<svg></svg>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_spoofed_magic_bytes(self):
		frappe.set_user("Guest")
		self._set_mock_upload("evil.png", b"<script>alert(1)</script>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_oversized_file(self):
		frappe.set_user("Guest")
		too_large = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
		self._set_mock_upload("huge.png", too_large)
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_weekends_only_room_restricts_weekdays(self):
		room_name = "Ground Floor Weekend Test Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"capacity": 30,
			"opening_time": "10:00:00",
			"closing_time": "18:00:00",
			"weekends_only": 1,
			"is_active": 1,
		}).insert(ignore_permissions=True)

		frappe.set_user("Guest")
		try:
			rooms_res = get_adda_rooms(city="Bengaluru")
			room_entry = next((r for r in rooms_res.get("rooms", []) if r["room_name"] == room_name), None)
			self.assertIsNotNone(room_entry)
			self.assertEqual(room_entry.get("weekends_only"), 1)

			# Weekday (Friday 2026-11-20) -> unavailable and rejected
			avail_weekday = get_adda_room_availability(
				date="2026-11-20",
				city="Bengaluru",
				room_name=room_name,
				start_time="10:00",
				end_time="12:00",
			)
			self.assertFalse(avail_weekday.get("is_available"))
			self.assertTrue(avail_weekday.get("is_weekend_restricted"))

			with self.assertRaises(frappe.ValidationError) as ctx:
				create_adda_event(
					title="Weekday Ground Floor Attempt",
					description="Should fail on Friday",
					start_date_time="2026-11-20 10:00:00",
					end_date_time="2026-11-20 12:00:00",
					city="Bengaluru",
					room_name=room_name,
				)
			self.assertIn("only available on weekends", str(ctx.exception))

			# Weekend (Saturday 2026-11-21) -> available and allowed
			avail_weekend = get_adda_room_availability(
				date="2026-11-21",
				city="Bengaluru",
				room_name=room_name,
				start_time="10:00",
				end_time="12:00",
			)
			self.assertTrue(avail_weekend.get("is_available"))
			self.assertFalse(avail_weekend.get("is_weekend_restricted"))

			res_ok = create_adda_event(
				title="Weekend Ground Floor Event",
				description="Allowed on Saturday",
				start_date_time="2026-11-21 10:00:00",
				end_date_time="2026-11-21 12:00:00",
				city="Bengaluru",
				room_name=room_name,
			)
			self.assertTrue(res_ok.get("success"))
			frappe.delete_doc("Adda Event", res_ok["name"], force=True, ignore_permissions=True)
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

	def test_room_address_exposed_in_events_and_rooms(self):
		room_name = "Address Test Room Bengaluru"
		room_address = "2nd Floor, Adda Space, Indiranagar, Bengaluru"
		if frappe.db.exists("Adda Room", room_name):
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)

		frappe.get_doc({
			"doctype": "Adda Room",
			"room_name": room_name,
			"city": "Bengaluru",
			"address": room_address,
			"opening_time": "09:00:00",
			"closing_time": "21:00:00",
			"is_active": 1,
		}).insert(ignore_permissions=True)

		event_doc = frappe.get_doc({
			"doctype": "Adda Event",
			"title": "Room Address Event",
			"description": "Event inside room with address",
			"type": "Adda",
			"approval_status": "Approved",
			"city": "Bengaluru",
			"room_name": room_name,
			"venue_details": "Legacy Venue Details",
			"start_date_time": add_to_date(now_datetime(), days=5, as_string=True),
			"end_date_time": add_to_date(now_datetime(), days=5, hours=2, as_string=True),
		}).insert(ignore_permissions=True)

		try:
			rooms_res = get_adda_rooms(city="Bengaluru")
			room_entry = next((r for r in rooms_res.get("rooms", []) if r["room_name"] == room_name), None)
			self.assertIsNotNone(room_entry)
			self.assertEqual(room_entry.get("address"), room_address)

			list_res = get_adda_events(time_scope="upcoming", event_type="all", city="Bengaluru", page_length=100)
			ev_entry = next((e for e in list_res.get("events", []) if e["name"] == event_doc.name), None)
			self.assertIsNotNone(ev_entry)
			self.assertEqual(ev_entry.get("room_address"), room_address)

			detail_res = get_adda_event_detail(event_doc.name)
			self.assertTrue(detail_res.get("success"))
			self.assertEqual(detail_res["event"].get("room_address"), room_address)
		finally:
			frappe.set_user("Administrator")
			frappe.delete_doc("Adda Event", event_doc.name, force=True, ignore_permissions=True)
			frappe.delete_doc("Adda Room", room_name, force=True, ignore_permissions=True)


class TestUploadEventPoster(IntegrationTestCase):
	def setUp(self):
		self.created_files = []
		self._orig_request = getattr(frappe.local, "request", None)

	def tearDown(self):
		frappe.local.request = self._orig_request
		frappe.set_user("Administrator")
		for file_name in self.created_files:
			if frappe.db.exists("File", file_name):
				frappe.delete_doc("File", file_name, force=True, ignore_permissions=True)

	def _set_mock_upload(self, filename, content_bytes):
		import io
		from types import SimpleNamespace

		stream = io.BytesIO(content_bytes)
		uploaded = SimpleNamespace(filename=filename, stream=stream, read=stream.read)
		frappe.local.request = SimpleNamespace(files={"file": uploaded})

	def test_guest_can_upload_valid_png_poster(self):
		frappe.set_user("Guest")
		png_bytes = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
		self._set_mock_upload("my poster (1).png", png_bytes)

		res = upload_event_poster()
		self.assertTrue(res.get("file_url"))
		self.assertTrue(res.get("name"))
		self.created_files.append(res["name"])

		file_doc = frappe.get_doc("File", res["name"])
		self.assertEqual(file_doc.is_private, 0)
		self.assertTrue(file_doc.file_url.startswith("/files/"))

	def test_guest_can_upload_valid_jpg_and_webp(self):
		frappe.set_user("Guest")
		self._set_mock_upload("poster.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 16)
		jpg_res = upload_event_poster()
		self.assertTrue(jpg_res.get("file_url"))
		self.created_files.append(jpg_res["name"])

		self._set_mock_upload("poster.webp", b"RIFF\x24\x00\x00\x00WEBPVP8 " + b"\x00" * 16)
		webp_res = upload_event_poster()
		self.assertTrue(webp_res.get("file_url"))
		self.created_files.append(webp_res["name"])

	def test_rejects_missing_file(self):
		from types import SimpleNamespace

		frappe.set_user("Guest")
		frappe.local.request = SimpleNamespace(files={})
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_disallowed_extension(self):
		frappe.set_user("Guest")
		self._set_mock_upload("payload.svg", b"<svg></svg>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_spoofed_magic_bytes(self):
		frappe.set_user("Guest")
		self._set_mock_upload("evil.png", b"<script>alert(1)</script>")
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()

	def test_rejects_oversized_file(self):
		frappe.set_user("Guest")
		too_large = b"\x89PNG\r\n\x1a\n" + (b"\x00" * (5 * 1024 * 1024))
		self._set_mock_upload("huge.png", too_large)
		with self.assertRaises(frappe.ValidationError):
			upload_event_poster()
