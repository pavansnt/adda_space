# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import io
import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime


DEFAULT_EVENT_IMAGE = "/assets/adda_space/images/default_event_poster.jpg"


def is_adda_admin(user=None) -> bool:
	user = user or getattr(frappe.session, "user", None)
	if not user or user == "Guest":
		return False
	roles = frappe.get_roles(user)
	return "System Manager" in roles or "Adda Space Admin" in roles or user == "Administrator"


def is_trusted_event_creator(user=None) -> bool:
	user = user or getattr(frappe.session, "user", None)
	if not user or user == "Guest":
		return False
	if is_adda_admin(user):
		return True
	return "Room Coordinator" in frappe.get_roles(user)


class AddaEvent(Document):
	def validate(self):
		self.enforce_approval_status()
		self.validate_dates()
		self.validate_location()
		self.validate_room_clash()
		self.handle_unique_id()
		self.reset_solve_ninja_sync_fields()
		self.update_checkin_url()
		self.handle_qr_code()
		self.sync_image_fields()

	def enforce_approval_status(self):
		is_custom_event = str(self.type or "").strip().lower() == "custom event"
		user = getattr(frappe.session, "user", None)
		is_trusted = is_trusted_event_creator(user)

		if self.flags.get("require_admin_approval") or (self.is_new() and not is_trusted):
			# Untrusted/guest submissions must always require trusted review,
			# regardless of event type (Adda, Solver Jam, Solve Con, or Custom Event).
			self.approval_status = "Pending Review"
			return

		if not self.is_new():
			doc_before = self.get_doc_before_save()
			if doc_before and doc_before.approval_status == "Pending Review" and not is_adda_admin(user):
				self.approval_status = "Pending Review"
				return
			if not is_trusted:
				self.approval_status = (doc_before.approval_status if doc_before else None) or "Pending Review"
				return

		if not is_custom_event:
			self.approval_status = "Approved"
		elif not self.approval_status:
			self.approval_status = "Pending Review"

	def validate_dates(self):
		if not self.start_date_time or not self.end_date_time:
			frappe.throw(_("Both Start Date Time and End Date Time are mandatory."))

		start_dt = get_datetime(self.start_date_time).replace(microsecond=0)
		end_dt = get_datetime(self.end_date_time).replace(microsecond=0)

		if start_dt >= end_dt:
			frappe.throw(_("Start Date Time must be strictly before End Date Time."))

		self.start_date_time = start_dt
		self.end_date_time = end_dt

	def validate_location(self):
		mode = str(self.get("mode") or "Offline").strip().lower()
		if mode == "offline" and not str(self.get("city") or "").strip():
			frappe.throw(_("City is mandatory for Offline events."))

	def validate_room_clash(self):
		if self.get("approval_status") not in ("Approved", "Pending Review"):
			return

		if str(self.get("mode") or "").strip().lower() == "online" and not str(self.room_name or "").strip():
			return

		if not str(self.city or "").strip() and not str(self.room_name or "").strip():
			return

		start = get_datetime(self.start_date_time).replace(microsecond=0)
		end = get_datetime(self.end_date_time).replace(microsecond=0)

		# Check against other Approved Adda Event records in the same city using interval overlap:
		# existing_start < requested_end AND existing_end > requested_start
		clash_filters = {
			"name": ["!=", self.name or ""],
			"approval_status": "Approved",
			"start_date_time": ["<", end],
			"end_date_time": [">", start],
		}
		if self.city:
			clash_filters["city"] = self.city

		clashes = frappe.get_all(
			"Adda Event",
			filters=clash_filters,
			fields=["name", "title", "room_name", "start_date_time", "end_date_time"],
		)
		for clash in clashes:
			c_room = str(clash.get("room_name") or "").strip()
			my_room = str(self.room_name or "").strip()
			# Clashes if both events specify the same room, OR if either event didn't specify a room (occupying the space)
			if not my_room or not c_room or my_room == c_room:
				c_start = str(clash.start_date_time)[11:16]
				c_end = str(clash.end_date_time)[11:16]
				space_lbl = f"Room '{my_room}'" if my_room else "This space"
				frappe.throw(
					_("{0} is already booked for an approved event '{1}' ({2} - {3}). Please choose another time after or before this event.").format(
						space_lbl, clash.get("title") or clash.get("name"), c_start, c_end
					)
				)

	def handle_unique_id(self):
		if self.is_new():
			# The ID uses only a two-letter city code, so serialize allocation globally
			# to cover different cities that can share the same code.
			frappe.db.get_value("DocType", self.doctype, "name", for_update=True)
			self.unique_id = None
			self.generate_unique_id()

	def subtype_code(self, val):
		v = str(val or "").strip().lower()
		if "jam" in v:
			return "SJ"
		if "con" in v:
			return "SC"
		if "adda" in v:
			return "ADD"
		return "EVT"

	def city_two_letters(self, val):
		text = str(val or "")
		letters = "".join([c for c in text if c.isalpha()]).upper()
		if len(letters) >= 2:
			return letters[:2]
		if len(letters) == 1:
			return letters + "X"
		return "XX"

	def generate_unique_id(self):
		code = self.subtype_code(self.type)
		city_code = self.city_two_letters(self.city)
		dt = get_datetime(self.start_date_time)
		date_str = dt.strftime("%d%m%Y")
		base = f"{code}{city_code}{date_str}"

		candidate = base
		i = 2
		while frappe.db.get_value("Adda Event", {"unique_id": candidate}, "name", for_update=True):
			candidate = f"{base}-{i}"
			i += 1

		self.unique_id = candidate

	def reset_solve_ninja_sync_fields(self):
		if not self.is_new() or getattr(frappe.flags, "in_import", False):
			return
		for fieldname, default_val in (
			("solve_ninja_event_id", None),
			("solve_ninja_sync_status", "Not Synced"),
			("solve_ninja_last_synced_at", None),
			("solve_ninja_sync_error", None),
			("solve_ninja_payload_hash", None),
			("solve_ninja_retry_count", 0),
		):
			if self.meta.has_field(fieldname):
				self.set(fieldname, default_val)

	def update_checkin_url(self):
		if not self.unique_id or (self.checkin_url and str(self.checkin_url).strip()):
			return
		try:
			base_url = None
			if frappe.db.table_exists("Adda Space Settings"):
				base_url = frappe.db.get_single_value("Adda Space Settings", "checkin_base_url")
			if not base_url:
				return
			sep = "&" if "?" in base_url else "?"
			self.checkin_url = f"{base_url}{sep}text={self.unique_id}"
		except Exception:
			pass

	def handle_qr_code(self):
		if not self.checkin_url:
			return
		doc_before_save = self.get_doc_before_save()
		old_url = doc_before_save.get("checkin_url") if doc_before_save else None
		if (not self.checkin_qr) or (old_url != self.checkin_url):
			self.generate_qr_code(self.checkin_url)

	def generate_qr_code(self, url):
		try:
			from pyqrcode import create as qrcreate
			from frappe.utils.file_manager import save_file

			doc_name = self.name or frappe.generate_hash(length=10)
			file_name = f"qr_{doc_name}.png"

			qr = qrcreate(url)
			buf = io.BytesIO()
			qr.png(buf, scale=8, module_color=[0, 0, 0, 180], background=[0xFF, 0xFF, 0xFF])
			buf.seek(0)
			file_content = buf.read()

			if self.checkin_qr:
				old_file = frappe.db.get_value("File", {"file_url": self.checkin_qr}, "name")
				if old_file:
					try:
						frappe.delete_doc("File", old_file, ignore_permissions=True, force=True)
					except Exception:
						pass

			file_doc = save_file(
				fname=file_name,
				content=file_content,
				dt=self.doctype,
				dn=doc_name,
				folder=None,
				is_private=0,
				df="checkin_qr",
			)
			self.checkin_qr = file_doc.file_url
		except Exception as e:
			frappe.log_error(f"Error generating QR code: {e}", "Adda Event QR Code")

	def sync_image_fields(self):
		if not self.cover_image and not self.image:
			self.cover_image = DEFAULT_EVENT_IMAGE
			self.image = DEFAULT_EVENT_IMAGE
		elif self.cover_image and not self.image:
			self.image = self.cover_image
		elif self.image and not self.cover_image:
			self.cover_image = self.image

	def on_trash(self):
		user = frappe.session.user
		if not is_adda_admin(user):
			roles = frappe.get_roles(user)
			if "Room Coordinator" in roles:
				if self.owner and self.owner != user:
					frappe.throw(_("Room Coordinators can only delete events that they created."), frappe.PermissionError)

	@frappe.whitelist()
	def submit(self):
		"""Ensure event is Pending Review (or Approved for trusted creators on RB types)."""
		if is_adda_admin() or (is_trusted_event_creator() and str(self.type or "").strip().lower() != "custom event"):
			self.approval_status = "Approved"
		else:
			self.approval_status = "Pending Review"
		self.save()
		return self

	@frappe.whitelist()
	def submit_event(self):
		return self.submit()

	@frappe.whitelist()
	def approve(self):
		"""Admin action to approve event and publish it to the calendar."""
		if not is_adda_admin():
			frappe.throw(_("Only Adda Space administrators can approve events."), frappe.PermissionError)
		self.approval_status = "Approved"
		self.save()
		return self

	@frappe.whitelist()
	def approve_event(self):
		return self.approve()

	@frappe.whitelist()
	def reject(self, reason=None):
		"""Admin action to reject event."""
		if not is_adda_admin():
			frappe.throw(_("Only Adda Space administrators can reject events."), frappe.PermissionError)
		self.approval_status = "Rejected"
		self.save()
		return self

	@frappe.whitelist()
	def reject_event(self, reason=None):
		return self.reject(reason=reason)
