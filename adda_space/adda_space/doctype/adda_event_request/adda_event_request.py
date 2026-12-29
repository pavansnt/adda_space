# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_datetime


DEFAULT_EVENT_IMAGE = "/assets/adda_space/images/default_event_poster.jpg"


def is_adda_admin(user=None) -> bool:
	user = user or frappe.session.user
	if not user or user == "Guest":
		return False
	roles = frappe.get_roles(user)
	return "System Manager" in roles or "Adda Space Admin" in roles or "Administrator" == user


class AddaEventRequest(Document):
	def validate(self):
		if not self.cover_image:
			self.cover_image = DEFAULT_EVENT_IMAGE
		self.validate_dates()
		self.validate_room_operating_hours()
		self.validate_permissions_and_status()

	def validate_dates(self):
		if not self.start_date_time or not self.end_date_time:
			frappe.throw(_("Both Start Date Time and End Date Time are mandatory."))

		start_dt = get_datetime(self.start_date_time)
		end_dt = get_datetime(self.end_date_time)

		if start_dt >= end_dt:
			frappe.throw(_("Start Date Time must be strictly before End Date Time."))

	def validate_room_operating_hours(self):
		if not self.room_name or not self.start_date_time or not self.end_date_time:
			return

		if not getattr(frappe, "db", None) or not hasattr(frappe.db, "table_exists") or not frappe.db.table_exists("Adda Room"):
			return

		room_fields = ["name", "room_name", "city", "is_active", "opening_time", "closing_time"]
		if frappe.db.has_column("Adda Room", "weekends_only"):
			room_fields.append("weekends_only")

		room = frappe.db.get_value(
			"Adda Room",
			self.room_name,
			room_fields,
			as_dict=True,
		)
		if not room:
			rooms = frappe.get_all(
				"Adda Room",
				filters={"room_name": self.room_name},
				fields=room_fields,
				limit=1,
			)
			if rooms:
				room = rooms[0]

		if not room:
			frappe.throw(_("Adda Room '{0}' does not exist.").format(self.room_name))

		if not room.get("is_active"):
			frappe.throw(_("Adda Room '{0}' is not active.").format(room.get("room_name") or self.room_name))

		if self.city and room.get("city") and room.get("city") != self.city:
			frappe.throw(_("Room '{0}' does not belong to {1}.").format(room.get("room_name") or self.room_name, self.city))

		if not room.get("opening_time") or not room.get("closing_time"):
			frappe.throw(_("Operating hours are not configured for Adda Room '{0}'.").format(room.get("room_name") or self.room_name))

		from adda_space.api.events import _coerce_time, _validate_room_weekend_availability, format_time_12hr

		start_dt_obj = get_datetime(self.start_date_time)
		end_dt_obj = get_datetime(self.end_date_time)
		start_time = start_dt_obj.time()
		end_time = end_dt_obj.time()
		opening_time = _coerce_time(room.get("opening_time"))
		closing_time = _coerce_time(room.get("closing_time"))

		if closing_time <= opening_time:
			frappe.throw(_("Adda Room '{0}' has invalid operating hours.").format(room.get("room_name") or self.room_name))

		_validate_room_weekend_availability(room, start_dt_obj, end_dt_obj)

		if start_time < opening_time or end_time > closing_time:
			r_label = room.get("room_name") or self.room_name
			frappe.throw(
				_("Events in {0} must start at or after {1} and finish by {2}.").format(
					r_label,
					format_time_12hr(opening_time),
					format_time_12hr(closing_time),
				)
			)

	def validate_permissions_and_status(self):
		# If document is being created or modified by a non-admin / Guest user:
		if not is_adda_admin():
			# Ensure public submission cannot bypass review or set status to Approved/Rejected
			if self.is_new():
				self.status = "Pending Review"
				self.event = None
			else:
				# Prevent modifying an existing request if not an admin
				doc_before = self.get_doc_before_save()
				if doc_before and doc_before.status != self.status:
					frappe.throw(_("Only Adda Space administrators can change proposal review status."))
				if doc_before and doc_before.event != self.event:
					self.event = doc_before.event

	@frappe.whitelist()
	def approve(self, admin_notes=None):
		"""Admin action to approve proposal and create/update corresponding Adda Event."""
		if not is_adda_admin():
			frappe.throw(_("Only Adda Space administrators can approve event proposals."), frappe.PermissionError)

		if admin_notes:
			self.admin_notes = admin_notes

		event_name = self.event
		if event_name and frappe.db.exists("Adda Event", event_name):
			# Update existing Adda Event record without creating a duplicate
			event_doc = frappe.get_doc("Adda Event", event_name)
			event_doc.title = self.title
			event_doc.type = self.event_type or "Adda"
			event_doc.description = self.description
			event_doc.start_date_time = self.start_date_time
			event_doc.end_date_time = self.end_date_time
			event_doc.city = self.city
			event_doc.room_name = self.room_name
			event_doc.venue_details = self.venue_details
			event_doc.mode = self.mode or "Offline"
			event_doc.cover_image = self.cover_image or DEFAULT_EVENT_IMAGE
			event_doc.image = self.cover_image or DEFAULT_EVENT_IMAGE
			event_doc.people_expected = self.people_expected
			event_doc.wa_group_link = self.wa_group_link
			event_doc.organizer_name = self.organizer_name
			event_doc.organizer_email = self.organizer_email
			event_doc.organizer_mobile = self.organizer_mobile
			event_doc.approval_status = "Approved"
			event_doc.event_request = self.name
			event_doc.save(ignore_permissions=True)
		else:
			# Create new Adda Event record
			event_doc = frappe.get_doc({
				"doctype": "Adda Event",
				"title": self.title,
				"type": self.event_type or "Adda",
				"description": self.description,
				"start_date_time": self.start_date_time,
				"end_date_time": self.end_date_time,
				"city": self.city,
				"room_name": self.room_name,
				"venue_details": self.venue_details,
				"mode": self.mode or "Offline",
				"cover_image": self.cover_image or DEFAULT_EVENT_IMAGE,
				"image": self.cover_image or DEFAULT_EVENT_IMAGE,
				"people_expected": self.people_expected,
				"wa_group_link": self.wa_group_link,
				"organizer_name": self.organizer_name,
				"organizer_email": self.organizer_email,
				"organizer_mobile": self.organizer_mobile,
				"approval_status": "Approved",
				"event_request": self.name,
			})
			event_doc.insert(ignore_permissions=True)
			self.event = event_doc.name

		self.status = "Approved"
		self.save(ignore_permissions=True)

		return {
			"status": "success",
			"message": _("Proposal approved and Adda Event created."),
			"event": self.event,
		}

	@frappe.whitelist()
	def reject(self, admin_notes=None):
		"""Admin action to reject proposal."""
		if not is_adda_admin():
			frappe.throw(_("Only Adda Space administrators can reject event proposals."), frappe.PermissionError)

		if admin_notes:
			self.admin_notes = admin_notes

		self.status = "Rejected"
		if self.event and frappe.db.exists("Adda Event", self.event):
			frappe.db.set_value("Adda Event", self.event, "approval_status", "Rejected")

		self.save(ignore_permissions=True)

		return {
			"status": "success",
			"message": _("Proposal has been marked as Rejected."),
		}

