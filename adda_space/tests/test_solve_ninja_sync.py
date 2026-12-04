# Copyright (c) 2026, reap_benefit and Contributors
# See license.txt

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime
import requests

from adda_space.api.events import create_adda_event
from adda_space.integrations import solve_ninja


class TestSolveNinjaSync(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		if not frappe.db.exists("Adda City", "Bengaluru"):
			frappe.get_doc({
				"doctype": "Adda City",
				"city_name": "Bengaluru",
				"is_active": 1,
			}).insert(ignore_permissions=True)

		if not frappe.db.exists("Adda Room", "Sync Test Room"):
			frappe.get_doc({
				"doctype": "Adda Room",
				"room_name": "Sync Test Room",
				"city": "Bengaluru",
				"capacity": 40,
				"opening_time": "06:00:00",
				"closing_time": "23:00:00",
				"is_active": 1,
			}).insert(ignore_permissions=True)

		self.created_events: list[str] = []
		self.created_requests: list[str] = []
		self.test_conf = {
			"solve_ninja_base_url": "https://solveninja.example.org",
			"solve_ninja_api_key": "test_api_key_123",
			"solve_ninja_api_secret": "test_api_secret_xyz",
			"solve_ninja_sync_enabled": True,
			"adda_space_base_url": "https://adda.example.org",
			"solve_ninja_timeout": 10,
			"solve_ninja_max_retries": 3,
		}

	def tearDown(self):
		frappe.set_user("Administrator")
		for req_name in self.created_requests:
			if frappe.db.exists("Adda Event Request", req_name):
				ev = frappe.db.get_value("Adda Event Request", req_name, "event")
				if ev and ev not in self.created_events:
					self.created_events.append(ev)
				frappe.delete_doc("Adda Event Request", req_name, force=True, ignore_permissions=True)

		for ev_name in self.created_events:
			if frappe.db.exists("Adda Event", ev_name):
				frappe.delete_doc("Adda Event", ev_name, force=True, ignore_permissions=True)

	def _create_event(self, **overrides):
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		data = {
			"doctype": "Adda Event",
			"title": "Solve Ninja Sync Test Event",
			"type": "Adda",
			"description": "Community gathering for local civic problem solving.",
			"start_date_time": add_to_date(now, days=10),
			"end_date_time": add_to_date(now, days=10, hours=2),
			"city": "Bengaluru",
			"people_expected": 25,
			"cover_image": "/assets/adda_space/images/default_event_poster.jpg",
			"approval_status": "Approved",
		}
		data.update(overrides)
		doc = frappe.get_doc(data).insert(ignore_permissions=True)
		self.created_events.append(doc.name)
		return doc

	@staticmethod
	def _mock_response(status_code=200, json_data=None, text="", content=b"", headers=None):
		resp = MagicMock()
		resp.status_code = status_code
		resp.text = text
		resp.content = content
		resp.headers = headers or {}
		if json_data is None:
			resp.json.side_effect = ValueError("No JSON")
		else:
			resp.json.return_value = json_data
		return resp

	@classmethod
	def _mock_sync_and_upload_post(cls, sync_response, upload_file_url="/files/default_event_poster.jpg"):
		def _side_effect(url, *args, **kwargs):
			if url.endswith("/api/method/upload_file"):
				return cls._mock_response(200, {"message": {"file_url": upload_file_url}})
			return sync_response

		return _side_effect

	@staticmethod
	def _sync_ok_response(solve_event_name, adda_space_event_id, action="created"):
		return {
			"message": {
				"status": "success",
				"action": action,
				"solve_event_name": solve_event_name,
				"adda_space_event_id": adda_space_event_id,
			}
		}

	def test_approved_adda_solver_jam_and_solve_con_sync(self):
		for idx, event_type in enumerate(("Adda", "Solver Jam", "Solve Con"), start=1):
			with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
				doc = self._create_event(
					title=f"Eligible {event_type} Event",
					type=event_type,
					start_date_time=add_to_date(now_datetime().replace(hour=10, minute=0, second=0, microsecond=0), days=20 + idx),
					end_date_time=add_to_date(now_datetime().replace(hour=10, minute=0, second=0, microsecond=0), days=20 + idx, hours=2),
				)
				mock_enqueue.assert_called_once()
				kwargs = mock_enqueue.call_args.kwargs
				self.assertTrue(kwargs.get("enqueue_after_commit"))
				self.assertEqual(kwargs.get("event_name"), doc.name)

			with (
				patch.object(frappe, "conf", self.test_conf),
				patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
			):
				mock_post.side_effect = self._mock_sync_and_upload_post(
					self._mock_response(
						200, self._sync_ok_response(f"SE-000{idx}", doc.name, action="created")
					)
				)
				result = solve_ninja.sync_event(doc.name)

			self.assertEqual(result["status"], "synced")
			self.assertEqual(mock_post.call_count, 2)
			upload_call, sync_call = mock_post.call_args_list
			self.assertEqual(
				upload_call.args[0],
				"https://solveninja.example.org/api/method/upload_file",
			)
			self.assertIn("file", upload_call.kwargs["files"])
			call_kwargs = sync_call.kwargs
			self.assertEqual(
				sync_call.args[0],
				"https://solveninja.example.org/api/method/adda_space_sync_event",
			)
			self.assertEqual(
				call_kwargs["headers"]["Authorization"],
				"token test_api_key_123:test_api_secret_xyz",
			)
			sent = call_kwargs["json"]
			self.assertEqual(sent["custom_adda_space_event_id"], doc.name)
			self.assertEqual(sent["title"], f"Eligible {event_type} Event")
			self.assertEqual(sent["type"], event_type)
			self.assertEqual(sent["city"], "Bengaluru")
			self.assertEqual(sent["people_expected"], 25)
			self.assertEqual(sent["cover_image"], "/files/default_event_poster.jpg")

			doc.reload()
			self.assertEqual(doc.solve_ninja_event_id, f"SE-000{idx}")
			self.assertEqual(doc.solve_ninja_sync_status, "Synced")
			self.assertIsNotNone(doc.solve_ninja_last_synced_at)

	def test_custom_event_excluded_even_when_approved(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			doc = self._create_event(
				title="Custom Event Should Never Sync",
				type="Custom Event",
				approval_status="Pending Review",
			)
			mock_enqueue.assert_not_called()

			doc.approve()
			self.assertEqual(doc.approval_status, "Approved")
			mock_enqueue.assert_not_called()

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			result = solve_ninja.sync_event(doc.name)
			self.assertEqual(result["status"], "ineligible")
			mock_post.assert_not_called()

		doc.reload()
		self.assertFalse(doc.solve_ninja_event_id)

	def test_pending_and_rejected_events_excluded(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			pending_doc = self._create_event(
				title="Pending Custom Proposal",
				type="Custom Event",
				approval_status="Pending Review",
			)
			mock_enqueue.assert_not_called()

			pending_doc.reject()
			self.assertEqual(pending_doc.approval_status, "Rejected")
			mock_enqueue.assert_not_called()

			# Also simulate an Adda event marked Rejected via db.set_value
			adda_doc = self._create_event(
				title="Rejected Adda Event",
				type="Adda",
				start_date_time=add_to_date(now_datetime().replace(hour=10, minute=0, second=0, microsecond=0), days=26),
				end_date_time=add_to_date(now_datetime().replace(hour=10, minute=0, second=0, microsecond=0), days=26, hours=2),
			)
			frappe.db.set_value("Adda Event", adda_doc.name, {
				"approval_status": "Rejected",
				"solve_ninja_event_id": "SE-EXISTING",
			}, update_modified=False)

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			res_pending = solve_ninja.sync_event(pending_doc.name)
			res_rejected = solve_ninja.sync_event(adda_doc.name)
			self.assertEqual(res_pending["status"], "ineligible")
			self.assertEqual(res_rejected["status"], "ineligible")
			mock_post.assert_not_called()

		# Existing external ID is preserved when a previously synced event is later rejected
		adda_doc.reload()
		self.assertEqual(adda_doc.solve_ninja_event_id, "SE-EXISTING")

	def test_create_update_and_skip_unchanged(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			doc = self._create_event(title="Original Event Title")

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(
					200, self._sync_ok_response("SE-101", doc.name, action="created")
				)
			)
			first = solve_ninja.sync_event(doc.name)
			self.assertEqual(first["status"], "synced")

		# Unrelated field change must not enqueue or trigger HTTP call
		doc.reload()
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			doc.wa_group_link = "https://chat.whatsapp.com/example"
			doc.save(ignore_permissions=True)
			mock_enqueue.assert_not_called()

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			second = solve_ninja.sync_event(doc.name)
			self.assertEqual(second["status"], "unchanged")
			mock_post.assert_not_called()

		# Changing a synced field must enqueue and send update with doc.name
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			doc.title = "Updated Event Title"
			doc.people_expected = 50
			doc.save(ignore_permissions=True)
			mock_enqueue.assert_called_once()

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(
					200, self._sync_ok_response("SE-101", doc.name, action="updated")
				)
			)
			third = solve_ninja.sync_event(doc.name)
			self.assertEqual(third["status"], "synced")
			self.assertEqual(mock_post.call_count, 2)
			sent = mock_post.call_args_list[1].kwargs["json"]
			self.assertEqual(sent["custom_adda_space_event_id"], doc.name)
			self.assertEqual(sent["title"], "Updated Event Title")
			self.assertEqual(sent["people_expected"], 50)

	def test_duplicate_job_prevention_and_no_copy_fields(self):
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja._get_queued_job_status", return_value="queued"),
			patch("frappe.enqueue") as mock_enqueue,
		):
			doc = self._create_event(title="Already Queued Event")
			mock_enqueue.assert_not_called()

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(
					200, self._sync_ok_response("SE-202", doc.name, action="created")
				)
			)
			solve_ninja.sync_event(doc.name)

		doc.reload()
		self.assertEqual(doc.solve_ninja_event_id, "SE-202")

		# Duplicating an event via frappe.copy_doc must NOT copy solve_ninja_event_id
		copied = frappe.copy_doc(doc)
		copied.start_date_time = add_to_date(doc.start_date_time, days=2)
		copied.end_date_time = add_to_date(doc.end_date_time, days=2)
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			copied.insert(ignore_permissions=True)
			self.created_events.append(copied.name)
		self.assertFalse(copied.solve_ninja_event_id)

	def test_lifecycle_submit_and_request_approve_paths(self):
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		req = frappe.get_doc({
			"doctype": "Adda Event Request",
			"title": "Proposal Sync Test",
			"event_type": "Solver Jam",
			"description": "Created from Adda Event Request.",
			"start_date_time": add_to_date(now, days=30),
			"end_date_time": add_to_date(now, days=30, hours=2),
			"city": "Bengaluru",
			"cover_image": "/assets/adda_space/images/default_event_poster.jpg",
			"status": "Pending Review",
		}).insert(ignore_permissions=True)
		self.created_requests.append(req.name)

		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			req.approve()
			mock_enqueue.assert_called_once()
			self.assertEqual(mock_enqueue.call_args.kwargs["event_name"], req.event)

		event_doc = frappe.get_doc("Adda Event", req.event)
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			event_doc.title = "Proposal Sync Test Resubmitted"
			event_doc.submit()
			mock_enqueue.assert_called_once()

	def test_network_and_api_failure_handling_and_retry(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			doc = self._create_event(title="Failure Handling Event")

		# 1. Transient network timeout marks Failed and increments retry_count
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch(
				"adda_space.integrations.solve_ninja.requests.post",
				side_effect=requests.Timeout("Connection timed out with token test_api_key_123:test_api_secret_xyz"),
			),
		):
			res = solve_ninja.sync_event(doc.name)

		self.assertEqual(res["status"], "failed")
		self.assertTrue(res["retryable"])
		doc.reload()
		self.assertEqual(doc.solve_ninja_sync_status, "Failed")
		self.assertEqual(doc.solve_ninja_retry_count, 1)
		self.assertNotIn("test_api_secret_xyz", doc.solve_ninja_sync_error or "")
		self.assertNotIn("test_api_key_123", doc.solve_ninja_sync_error or "")

		# retry_failed_syncs re-enqueues Failed event below max_retries
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			queued = solve_ninja.retry_failed_syncs()
			self.assertIn(doc.name, queued)
			mock_enqueue.assert_called_once()

		# 2. Permanent 400 error sets retry count to max_retries so it stops retrying
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(400, {"message": "Invalid city"})
			)
			res_400 = solve_ninja.sync_event(doc.name)

		self.assertEqual(res_400["status"], "failed")
		self.assertFalse(res_400["retryable"])
		doc.reload()
		self.assertEqual(doc.solve_ninja_retry_count, 3)

		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			queued_after = solve_ninja.retry_failed_syncs()
			self.assertNotIn(doc.name, queued_after)

	def test_image_handling_absolute_external_and_private_upload(self):
		# 1. Default upload_images=True downloads external HTTPS / protocol-relative URLs and uploads bytes
		doc_ext = SimpleNamespace(name="EV1", cover_image="https://cdn.example.org/poster.jpg", image=None)
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.get") as mock_get,
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_get.return_value = self._mock_response(
				200, content=b"jpgbytes", headers={"Content-Type": "image/jpeg"}
			)
			mock_post.return_value = self._mock_response(
				200, {"message": {"file_url": "https://solveninja.example.org/files/poster.jpg"}}
			)
			cfg = solve_ninja.get_solve_ninja_config()
			self.assertTrue(cfg["upload_images"])
			resolved = solve_ninja.resolve_cover_image(doc_ext, cfg)
			self.assertEqual(resolved, "/files/poster.jpg")
			mock_get.assert_called_once_with("https://cdn.example.org/poster.jpg", timeout=10.0)
			mock_post.assert_called_once()
			self.assertEqual(mock_post.call_args.args[0], "https://solveninja.example.org/api/method/upload_file")

			# 2. Protocol-relative URL normalized to https:// before downloading & uploading
			mock_get.reset_mock()
			mock_post.reset_mock()
			doc_proto = SimpleNamespace(name="EV2", cover_image="//cdn.example.org/photo?id=42", image=None)
			mock_get.return_value = self._mock_response(
				200, content=b"pngbytes", headers={"Content-Type": "image/png"}
			)
			mock_post.return_value = self._mock_response(200, {"message": {"file_url": "/files/photo.png"}})
			resolved_proto = solve_ninja.resolve_cover_image(doc_proto, cfg)
			self.assertEqual(resolved_proto, "/files/photo.png")
			mock_get.assert_called_once_with("https://cdn.example.org/photo?id=42", timeout=10.0)
			self.assertEqual(mock_post.call_args.kwargs["files"]["file"][0], "photo.png")

			# 3. Same-origin Adda Space absolute URL reads local bytes without HTTP GET
			mock_get.reset_mock()
			mock_post.reset_mock()
			doc_same = SimpleNamespace(
				name="EV2B", cover_image="https://adda.example.org/files/local_poster.png", image=None
			)
			with patch(
				"adda_space.integrations.solve_ninja._read_local_file_bytes",
				return_value=("local_poster.png", b"localbytes"),
			):
				mock_post.return_value = self._mock_response(
					200, {"message": {"file_url": "/files/local_poster.png"}}
				)
				self.assertEqual(solve_ninja.resolve_cover_image(doc_same, cfg), "/files/local_poster.png")
			mock_get.assert_not_called()

			# 4. Non-image HTML response from external URL fails without retrying
			mock_get.reset_mock()
			mock_post.reset_mock()
			mock_get.return_value = self._mock_response(
				200, content=b"<html>404</html>", headers={"Content-Type": "text/html; charset=utf-8"}
			)
			with self.assertRaises(solve_ninja.SolveNinjaSyncError) as ctx:
				solve_ninja.resolve_cover_image(doc_ext, cfg)
			self.assertFalse(ctx.exception.retryable)
			mock_post.assert_not_called()

			# 5. Blank cover_image uploads default poster and returns relative path
			doc_blank = SimpleNamespace(name="EV3", cover_image="", image="")
			mock_post.return_value = self._mock_response(
				200, {"message": {"file_url": "/files/default_event_poster.jpg"}}
			)
			self.assertEqual(solve_ninja.resolve_cover_image(doc_blank, cfg), "/files/default_event_poster.jpg")

		# 6. Private attachment uploaded via /api/method/upload_file returns relative /files/ path
		doc_priv = SimpleNamespace(name="EV4", cover_image="/private/files/secret_poster.png", image=None)
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja._find_public_copy_path", return_value=None),
			patch("adda_space.integrations.solve_ninja._read_local_file_bytes", return_value=("secret_poster.png", b"pngbytes")),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.return_value = self._mock_response(200, {"message": {"file_url": "/files/secret_poster.png"}})
			cfg = solve_ninja.get_solve_ninja_config()
			resolved = solve_ninja.resolve_cover_image(doc_priv, cfg)
			self.assertEqual(resolved, "/files/secret_poster.png")
			mock_post.assert_called_once()
			self.assertEqual(
				mock_post.call_args.args[0],
				"https://solveninja.example.org/api/method/upload_file",
			)

		# 7. Explicit solve_ninja_upload_images=False preserves external/base URL resolution
		no_upload_conf = {**self.test_conf, "solve_ninja_upload_images": False}
		with patch.object(frappe, "conf", no_upload_conf):
			cfg_no_upload = solve_ninja.get_solve_ninja_config()
			self.assertFalse(cfg_no_upload["upload_images"])
			self.assertEqual(
				solve_ninja.resolve_cover_image(doc_ext, cfg_no_upload),
				"https://cdn.example.org/poster.jpg",
			)
			self.assertEqual(
				solve_ninja.resolve_cover_image(doc_blank, cfg_no_upload),
				"https://adda.example.org/assets/adda_space/images/default_event_poster.jpg",
			)

	def test_saving_event_succeeds_when_remote_api_unavailable(self):
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)

		def run_inline_and_fail(*args, **kwargs):
			solve_ninja.sync_event(kwargs["event_name"])

		# Even if worker executes immediately and remote API raises ConnectionError,
		# event creation/approval and API endpoint calls must still succeed.
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("frappe.enqueue", side_effect=run_inline_and_fail),
			patch(
				"adda_space.integrations.solve_ninja.requests.post",
				side_effect=requests.ConnectionError("Solve Ninja unreachable"),
			),
		):
			doc = self._create_event(title="Remote Down Save Must Succeed")
			self.assertTrue(frappe.db.exists("Adda Event", doc.name))
			doc.reload()
			self.assertEqual(doc.approval_status, "Approved")
			self.assertEqual(doc.solve_ninja_sync_status, "Failed")

			res = create_adda_event(
				title="Remote Down API Save",
				type="Solver Jam",
				description="Should save locally even when Solve Ninja is down.",
				start_date_time=add_to_date(now, days=35).strftime("%Y-%m-%d %H:%M:%S"),
				end_date_time=add_to_date(now, days=35, hours=2).strftime("%Y-%m-%d %H:%M:%S"),
				city="Bengaluru",
				room_name="Sync Test Room",
			)
			self.created_events.append(res["name"])
			self.assertTrue(res.get("success"))
			self.assertTrue(frappe.db.exists("Adda Event", res["name"]))

	def test_guest_submissions_never_auto_approve_or_sync_until_admin_approves(self):
		now = now_datetime().replace(hour=10, minute=0, second=0, microsecond=0)
		frappe.set_user("Guest")

		for idx, event_type in enumerate(("Adda", "Solver Jam", "Solve Con", "Custom Event"), start=1):
			with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
				res = create_adda_event(
					title=f"Guest Submitted {event_type}",
					type=event_type,
					description="Submitted by unauthenticated guest.",
					start_date_time=add_to_date(now, days=40 + idx).strftime("%Y-%m-%d %H:%M:%S"),
					end_date_time=add_to_date(now, days=40 + idx, hours=2).strftime("%Y-%m-%d %H:%M:%S"),
					city="Bengaluru",
					room_name="Sync Test Room",
					approval_status="Approved",
				)
				self.created_events.append(res["name"])
				self.assertEqual(res.get("approval_status"), "Pending Review")
				mock_enqueue.assert_not_called()

			with (
				patch.object(frappe, "conf", self.test_conf),
				patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
			):
				sync_res = solve_ninja.sync_event(res["name"])
				self.assertEqual(sync_res["status"], "ineligible")
				mock_post.assert_not_called()

		# Guest updating a Pending Review proposal keeps Pending Review and never syncs
		guest_jam_id = self.created_events[1]
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			edit_res = create_adda_event(
				event_id=guest_jam_id,
				action="edit",
				title="Guest Updated Pending Proposal",
				type="Solver Jam",
				description="Updated pending proposal still awaiting admin approval.",
				start_date_time=add_to_date(now, days=45).strftime("%Y-%m-%d %H:%M:%S"),
				end_date_time=add_to_date(now, days=45, hours=2).strftime("%Y-%m-%d %H:%M:%S"),
				city="Bengaluru",
				room_name="Sync Test Room",
			)
			self.assertEqual(edit_res["name"], guest_jam_id)
			self.assertEqual(edit_res["approval_status"], "Pending Review")
			mock_enqueue.assert_not_called()

		# Even if a guest-owned event had Approved in DB without trusted review, sync blocks it
		guest_doc = frappe.get_doc("Adda Event", guest_jam_id)
		frappe.db.set_value("Adda Event", guest_jam_id, {
			"approval_status": "Approved",
			"owner": "Guest",
			"modified_by": "Guest",
		}, update_modified=False)
		guest_doc.reload()
		self.assertFalse(solve_ninja.is_event_eligible(guest_doc))

		# Reset back to Pending Review, then have Administrator approve -> now eligible & syncs!
		frappe.db.set_value("Adda Event", guest_jam_id, "approval_status", "Pending Review", update_modified=False)
		frappe.set_user("Administrator")
		guest_doc.reload()
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			guest_doc.approve()
			self.assertEqual(guest_doc.approval_status, "Approved")
			mock_enqueue.assert_called_once()

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(
					200, self._sync_ok_response("SE-APPROVED-GUEST", guest_jam_id, action="created")
				)
			)
			final_res = solve_ninja.sync_event(guest_jam_id)
			self.assertEqual(final_res["status"], "synced")
			self.assertEqual(final_res["solve_ninja_event_id"], "SE-APPROVED-GUEST")

		# Once Approved, a Guest cannot edit the approved event in-place via create_adda_event
		frappe.set_user("Guest")
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue") as mock_enqueue:
			tamper_res = create_adda_event(
				event_id=guest_jam_id,
				action="edit",
				title="Guest Tamper After Approval",
				type="Solver Jam",
				description="Must not modify the approved event.",
				start_date_time=add_to_date(now, days=46).strftime("%Y-%m-%d %H:%M:%S"),
				end_date_time=add_to_date(now, days=46, hours=2).strftime("%Y-%m-%d %H:%M:%S"),
				city="Bengaluru",
				room_name="Sync Test Room",
			)
			self.created_events.append(tamper_res["name"])
			self.assertNotEqual(tamper_res["name"], guest_jam_id)
			self.assertEqual(tamper_res["approval_status"], "Pending Review")
			mock_enqueue.assert_not_called()
		frappe.set_user("Administrator")
		guest_doc.reload()
		self.assertEqual(guest_doc.title, "Guest Updated Pending Proposal")

	def test_previously_synced_event_rejected_preserves_id_and_flags_status(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			doc = self._create_event(title="Previously Synced Then Rejected", type="Solver Jam")

		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(
					200, self._sync_ok_response("SE-REJ-1", doc.name, action="created")
				)
			)
			res = solve_ninja.sync_event(doc.name)
			self.assertEqual(res["status"], "synced")

		frappe.db.set_value("Adda Event", doc.name, "approval_status", "Rejected", update_modified=False)
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			res_after = solve_ninja.sync_event(doc.name)
			self.assertEqual(res_after["status"], "ineligible")
			mock_post.assert_not_called()

		doc.reload()
		self.assertEqual(doc.solve_ninja_event_id, "SE-REJ-1")
		self.assertEqual(doc.solve_ninja_sync_status, "Failed")
		self.assertIn("unpublish", (doc.solve_ninja_sync_error or "").lower())
		self.assertEqual(doc.solve_ninja_retry_count, 3)

	def test_exact_nested_response_clears_error_and_stores_solve_event_name(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			doc = self._create_event(title="Exact Nested Response Event", type="Solver Jam")

		# Simulate a prior failed sync with an error message and retry count
		frappe.db.set_value(
			"Adda Event",
			doc.name,
			{
				"solve_ninja_sync_status": "Failed",
				"solve_ninja_sync_error": "Previous error that must be cleared",
				"solve_ninja_retry_count": 2,
			},
			update_modified=False,
		)

		exact_response = {
			"message": {
				"status": "success",
				"action": "created",
				"solve_event_name": "uvael29jjo",
				"adda_space_event_id": doc.name,
			}
		}
		with (
			patch.object(frappe, "conf", self.test_conf),
			patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
		):
			mock_post.side_effect = self._mock_sync_and_upload_post(
				self._mock_response(200, exact_response)
			)
			res = solve_ninja.sync_event(doc.name)

		self.assertEqual(res["status"], "synced")
		self.assertEqual(res["solve_ninja_event_id"], "uvael29jjo")
		doc.reload()
		self.assertEqual(doc.solve_ninja_event_id, "uvael29jjo")
		self.assertEqual(doc.solve_ninja_sync_status, "Synced")
		self.assertIsNotNone(doc.solve_ninja_last_synced_at)
		self.assertFalse(doc.solve_ninja_sync_error)
		self.assertEqual(doc.solve_ninja_retry_count, 0)

	def test_invalid_response_contracts_fail_safely(self):
		with patch.object(frappe, "conf", self.test_conf), patch("frappe.enqueue"):
			doc = self._create_event(title="Response Validation Event")

		invalid_cases = [
			(
				"unsuccessful_status",
				{
					"message": {
						"status": "error",
						"error": "Validation failed in Solve Ninja",
						"solve_event_name": "uvael29jjo",
						"adda_space_event_id": doc.name,
					}
				},
			),
			(
				"missing_status",
				{
					"message": {
						"action": "created",
						"solve_event_name": "uvael29jjo",
						"adda_space_event_id": doc.name,
					}
				},
			),
			(
				"missing_solve_event_name",
				{
					"message": {
						"status": "success",
						"action": "created",
						"adda_space_event_id": doc.name,
					}
				},
			),
			(
				"mismatched_external_id",
				{
					"message": {
						"status": "success",
						"action": "created",
						"solve_event_name": "uvael29jjo",
						"adda_space_event_id": "DIFFERENT-EVENT-ID",
					}
				},
			),
			(
				"missing_external_id",
				{
					"message": {
						"status": "success",
						"action": "created",
						"solve_event_name": "uvael29jjo",
					}
				},
			),
		]

		for label, body in invalid_cases:
			with (
				self.subTest(case=label),
				patch.object(frappe, "conf", self.test_conf),
				patch("adda_space.integrations.solve_ninja.requests.post") as mock_post,
			):
				mock_post.side_effect = self._mock_sync_and_upload_post(
					self._mock_response(200, body)
				)
				res = solve_ninja.sync_event(doc.name)
				self.assertEqual(res["status"], "failed")
				self.assertFalse(res["retryable"])
				doc.reload()
				self.assertEqual(doc.solve_ninja_sync_status, "Failed")
				self.assertFalse(doc.solve_ninja_event_id)
				self.assertTrue(doc.solve_ninja_sync_error)
