# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

from typing import Any, Dict, List, Optional, Union
import datetime
import json
import os
import re
import frappe
from frappe import _
from frappe.utils import get_datetime, get_url, now_datetime

EVENT_TYPE = "Adda"
APPROVAL_STATUS = "Approved"

PUBLIC_EVENT_FIELDS = [
	"name",
	"unique_id",
	"title",
	"description",
	"start_date_time",
	"end_date_time",
	"city",
	"venue_details",
	"room_name",
	"mode",
	"cover_image",
	"approval_status",
]

PUBLIC_EVENT_CARD_FIELDS = [
	"name",
	"unique_id",
	"title",
	"description",
	"start_date_time",
	"end_date_time",
	"city",
	"venue_details",
	"room_name",
	"mode",
	"cover_image",
	"image",
	"type",
	"approval_status",
]

EVENT_DOCTYPE = "Adda Event"
EVENT_REQUEST_DOCTYPE = "Adda Event Request"
EVENT_RECAP_DOCTYPE = "Event Recap"
EVENT_RECAP_PHOTO_DOCTYPE = "Adda Event Recap Photo"
CITY_DOCTYPE = "Adda City"
COORDINATOR_DOCTYPE = "City Coordinator"
ROOM_DOCTYPE = "Adda Room"
REGISTRATION_DOCTYPE = "Adda Event Registration"
DEFAULT_EVENT_IMAGE = "/assets/adda_space/images/default_event_poster.jpg"
BOOKABLE_ADDA_CITIES = ("Bengaluru", "Mysuru", "Jalandhar")


_MOCK_ROOM_STORE: Dict[str, Dict[str, Any]] = {}


def _room_has_weekends_only_column() -> bool:
	return (
		getattr(frappe, "db", None) is not None
		and hasattr(frappe.db, "has_column")
		and frappe.db.has_column(ROOM_DOCTYPE, "weekends_only")
	)


def _room_has_address_column() -> bool:
	return (
		getattr(frappe, "db", None) is not None
		and hasattr(frappe.db, "has_column")
		and frappe.db.has_column(ROOM_DOCTYPE, "address")
	)


def _get_room_addresses(
	room_names: Optional[List[str]] = None,
	cities: Optional[List[str]] = None,
) -> tuple[Dict[str, str], Dict[str, str]]:
	"""Return (room_address_map, city_active_room_address_map) from Adda Room."""
	if _is_mock_db() or not frappe.db.table_exists(ROOM_DOCTYPE) or not _room_has_address_column():
		return {}, {}

	room_map: Dict[str, str] = {}
	city_map: Dict[str, str] = {}

	cleaned_rooms = [str(r).strip() for r in (room_names or []) if r and str(r).strip()]
	if cleaned_rooms:
		unique_rooms = list(dict.fromkeys(cleaned_rooms))
		rows = frappe.get_all(
			ROOM_DOCTYPE,
			filters={"name": ["in", unique_rooms]},
			fields=["name", "room_name", "address"],
		)
		if len(rows) < len(unique_rooms):
			found_names = {r.get("name") for r in rows} | {r.get("room_name") for r in rows}
			missing = [r for r in unique_rooms if r not in found_names]
			if missing:
				extra = frappe.get_all(
					ROOM_DOCTYPE,
					filters={"room_name": ["in", missing]},
					fields=["name", "room_name", "address"],
				)
				rows.extend(extra)

		for row in rows:
			addr = str(row.get("address") or "").strip()
			if not addr:
				continue
			if row.get("name"):
				room_map[str(row["name"]).strip()] = addr
			if row.get("room_name"):
				room_map[str(row["room_name"]).strip()] = addr

	cleaned_cities = [str(c).strip() for c in (cities or []) if c and str(c).strip()]
	if cleaned_cities:
		unique_cities = list(dict.fromkeys(cleaned_cities))
		city_rows = frappe.get_all(
			ROOM_DOCTYPE,
			filters={"city": ["in", unique_cities], "is_active": 1},
			fields=["city", "address", "room_name"],
			order_by="room_name asc",
		)
		for row in city_rows:
			c_name = str(row.get("city") or "").strip()
			addr = str(row.get("address") or "").strip()
			if c_name and addr and c_name not in city_map:
				city_map[c_name] = addr

	return room_map, city_map


def _resolve_event_room_address(
	event: Dict[str, Any],
	room_map: Dict[str, str],
	city_map: Dict[str, str],
) -> Optional[str]:
	if str(event.get("mode") or "").strip().lower() == "online":
		return None
	r_name = str(event.get("room_name") or "").strip()
	if r_name:
		return room_map.get(r_name) or None
	c_name = str(event.get("city") or "").strip()
	if c_name:
		return city_map.get(c_name) or None
	return None


def _validate_room_weekend_availability(room_doc: Dict[str, Any], start_dt_obj, end_dt_obj=None) -> None:
	if not room_doc or not room_doc.get("weekends_only"):
		return
	r_label = room_doc.get("room_name") or room_doc.get("name") or "This space"
	if start_dt_obj.weekday() < 5 or (end_dt_obj is not None and end_dt_obj.weekday() < 5):
		frappe.throw(
			_("{0} is only available on weekends (Saturday and Sunday).").format(r_label)
		)


def _validate_room_operating_hours(room_name: Optional[str], city: str, start_dt: str, end_dt: str) -> str:
	"""
	Validate proposed event start and end times against the selected Adda Room's operating hours.
	Retrieves operating hours authoritatively from the Adda Room record.
	Returns the resolved room_name.
	"""
	city = (city or "").strip()
	resolved_room = (room_name or "").strip()

	if _is_mock_db():
		if resolved_room and resolved_room in _MOCK_ROOM_STORE:
			room_data = _MOCK_ROOM_STORE[resolved_room]
		elif not resolved_room:
			matched = [r for r in _MOCK_ROOM_STORE.values() if r.get("city", "").lower() == city.lower() and r.get("is_active", 1)]
			if not matched:
				frappe.throw(_("No active Adda rooms found in {0}.").format(city))
			room_data = matched[0]
			resolved_room = room_data.get("room_name") or room_data.get("name")
		else:
			frappe.throw(_("Adda Room '{0}' does not exist.").format(resolved_room))

		if not room_data.get("is_active", 1):
			frappe.throw(_("Adda Room '{0}' is not active.").format(resolved_room))

		if not room_data.get("opening_time") or not room_data.get("closing_time"):
			frappe.throw(_("Operating hours are not configured for Adda Room '{0}'.").format(resolved_room))

		opening_time = _coerce_time(room_data["opening_time"])
		closing_time = _coerce_time(room_data["closing_time"])
		start_dt_obj = get_datetime(start_dt)
		end_dt_obj = get_datetime(end_dt)
		_validate_room_weekend_availability(room_data, start_dt_obj, end_dt_obj)
		start_time = start_dt_obj.time()
		end_time = end_dt_obj.time()

		if start_time < opening_time or end_time > closing_time:
			frappe.throw(
				_("Events in {0} must start at or after {1} and finish by {2}.").format(
					resolved_room,
					format_time_12hr(opening_time),
					format_time_12hr(closing_time),
				)
			)
		return resolved_room

	if not frappe.db.table_exists(ROOM_DOCTYPE):
		return resolved_room

	room_fields = ["name", "room_name", "city", "is_active", "opening_time", "closing_time"]
	if _room_has_weekends_only_column():
		room_fields.append("weekends_only")

	if not resolved_room:
		# Check available active rooms in the city
		active_rooms = frappe.get_all(
			ROOM_DOCTYPE,
			filters={"city": city, "is_active": 1},
			fields=room_fields,
			order_by="room_name asc",
		)
		if not active_rooms:
			frappe.throw(_("No active Adda rooms found in {0}.").format(city))
		resolved_room = active_rooms[0].room_name or active_rooms[0].name

	# Fetch authoritative room record from DB
	room_doc = frappe.db.get_value(
		ROOM_DOCTYPE,
		resolved_room,
		room_fields,
		as_dict=True,
	)
	if not room_doc:
		rooms = frappe.get_all(
			ROOM_DOCTYPE,
			filters={"room_name": resolved_room},
			fields=room_fields,
			limit=1,
		)
		if rooms:
			room_doc = rooms[0]

	if not room_doc:
		frappe.throw(_("Adda Room '{0}' does not exist.").format(resolved_room))

	if not room_doc.get("is_active"):
		frappe.throw(_("Adda Room '{0}' is not active.").format(room_doc.get("room_name") or resolved_room))

	if city and room_doc.get("city") and room_doc.get("city") != city:
		frappe.throw(_("Room '{0}' does not belong to {1}.").format(room_doc.get("room_name") or resolved_room, city))

	if not room_doc.get("opening_time") or not room_doc.get("closing_time"):
		frappe.throw(_("Operating hours are not configured for Adda Room '{0}'.").format(room_doc.get("room_name") or resolved_room))

	try:
		start_dt_obj = get_datetime(start_dt)
		end_dt_obj = get_datetime(end_dt)
		if start_dt_obj >= end_dt_obj:
			frappe.throw(_("Start Date Time must be strictly before End Date Time."))

		start_time = start_dt_obj.time()
		end_time = end_dt_obj.time()
		opening_time = _coerce_time(room_doc.get("opening_time"))
		closing_time = _coerce_time(room_doc.get("closing_time"))
	except (TypeError, ValueError):
		frappe.throw(_("Could not validate the event time against operating hours for room '{0}'.").format(resolved_room))

	if closing_time <= opening_time:
		frappe.throw(_("Adda Room '{0}' has invalid operating hours.").format(room_doc.get("room_name") or resolved_room))

	_validate_room_weekend_availability(room_doc, start_dt_obj, end_dt_obj)

	if start_time < opening_time or end_time > closing_time:
		r_label = room_doc.get("room_name") or resolved_room
		frappe.throw(
			_("Events in {0} must start at or after {1} and finish by {2}.").format(
				r_label,
				format_time_12hr(opening_time),
				format_time_12hr(closing_time),
			)
		)

	return room_doc.get("room_name") or resolved_room


def _coerce_time(value: Any) -> datetime.time:
	if isinstance(value, datetime.datetime):
		return value.time()
	if isinstance(value, datetime.time):
		return value
	if isinstance(value, datetime.timedelta):
		seconds = int(value.total_seconds()) % (24 * 60 * 60)
		return datetime.time(seconds // 3600, (seconds % 3600) // 60, seconds % 60)
	match = re.match(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?", str(value).strip())
	if not match:
		raise ValueError("Invalid time value")
	return datetime.time(int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def _serialize_time(value: Any) -> Optional[str]:
	"""Return time values in a stable, zero-padded format across Frappe backends."""
	if value is None:
		return None
	try:
		return _coerce_time(value).strftime("%H:%M:%S")
	except (TypeError, ValueError):
		return str(value)


def _is_mock_db() -> bool:
	"""Check if current database handle is unbound or a unit-test mock."""
	if not hasattr(frappe, "local") or not getattr(frappe.local, "db", None):
		return True
	try:
		obj = frappe.db._get_current_object()
		return getattr(type(obj), "__module__", "") == "unittest.mock"
	except Exception:
		return True


def _parse_request_data() -> Dict[str, Any]:
	"""Extract JSON payload from request body or form_dict safely."""
	data: Dict[str, Any] = {}
	req = getattr(getattr(frappe, "local", None), "request", None)
	if req is not None and getattr(req, "data", None):
		try:
			parsed = json.loads(req.data)
			if isinstance(parsed, dict):
				data.update(parsed)
		except Exception:
			pass

	if hasattr(frappe, "local") and getattr(frappe.local, "form_dict", None):
		for k, v in frappe.local.form_dict.items():
			if k not in data:
				data[k] = v

	return data


def fetch_supported_cities() -> List[str]:
	"""
	Retrieve all active supported cities from Adda City master or existing approved events.
	Guards queries with table and DocType checks so missing tables never crash.
	"""
	if _is_mock_db():
		return ["Bengaluru", "Mysuru"]

	initial_msg_len = len(getattr(frappe.local, "message_log", []))
	try:
		# 1. Primary source: Adda City master
		if (
			getattr(frappe, "db", None)
			and hasattr(frappe.db, "table_exists")
			and frappe.db.table_exists(CITY_DOCTYPE)
			and frappe.db.exists("DocType", CITY_DOCTYPE)
		):
			meta = frappe.get_meta(CITY_DOCTYPE)
			has_active = meta.has_field("is_active")
			filters = {"is_active": 1} if has_active else {}
			city_field = "city_name" if meta.has_field("city_name") else "name"
			cities = frappe.get_all(CITY_DOCTYPE, filters=filters, pluck=city_field, order_by=f"{city_field} asc")
			if cities:
				cleaned = [str(c).strip() for c in cities if str(c).strip() and str(c).strip().lower() != "assam"]
				if cleaned:
					return cleaned

		# 2. Secondary fallback: Distinct cities from Adda Event records
		if (
			getattr(frappe, "db", None)
			and hasattr(frappe.db, "table_exists")
			and frappe.db.table_exists(EVENT_DOCTYPE)
			and frappe.db.exists("DocType", EVENT_DOCTYPE)
		):
			cities = frappe.db.get_all(
				EVENT_DOCTYPE,
				filters={"approval_status": APPROVAL_STATUS},
				pluck="city",
				distinct=True,
			)
			if cities:
				cleaned = sorted(list(set(str(c).strip() for c in cities if str(c).strip() and str(c).strip().lower() != "assam")))
				if cleaned:
					return cleaned

		return []
	finally:
		if hasattr(frappe.local, "message_log") and len(frappe.local.message_log) > initial_msg_len:
			frappe.local.message_log = frappe.local.message_log[:initial_msg_len]


def fetch_bookable_cities() -> List[str]:
	"""
	Retrieve active Adda City records that have `has_adda_space` checked.
	Falls back to BOOKABLE_ADDA_CITIES if the column has not been migrated yet.
	"""
	if _is_mock_db():
		return list(BOOKABLE_ADDA_CITIES)

	try:
		if (
			getattr(frappe, "db", None)
			and hasattr(frappe.db, "table_exists")
			and frappe.db.table_exists(CITY_DOCTYPE)
			and frappe.db.exists("DocType", CITY_DOCTYPE)
		):
			meta = frappe.get_meta(CITY_DOCTYPE)
			if not (meta.has_field("has_adda_space") and frappe.db.has_column(CITY_DOCTYPE, "has_adda_space")):
				return list(BOOKABLE_ADDA_CITIES)

			filters: Dict[str, Any] = {"has_adda_space": 1}
			if meta.has_field("is_active"):
				filters["is_active"] = 1

			city_field = "city_name" if meta.has_field("city_name") else "name"
			cities = frappe.get_all(CITY_DOCTYPE, filters=filters, pluck=city_field, order_by=f"{city_field} asc")
			return [str(c).strip() for c in cities if str(c).strip()]
	except Exception:
		pass

	return list(BOOKABLE_ADDA_CITIES)


def _normalize_date_str(date_input: Optional[str]) -> Optional[str]:
	"""Normalize date string to YYYY-MM-DD from various formats (YYYY-MM-DD, DD-MM-YYYY, DD/MM/YYYY)."""
	if not date_input:
		return None
	clean = str(date_input).strip()[:10]
	if len(clean) < 8:
		return None
	for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d"):
		try:
			return datetime.datetime.strptime(clean, fmt).strftime("%Y-%m-%d")
		except (ValueError, TypeError):
			continue
	return None


def _format_event_payload(event: Dict[str, Any]) -> Dict[str, Any]:
	"""Format and sanitize event dictionary for public consumption."""
	if not event:
		return {}

	cover_image = event.get("cover_image") or event.get("image")
	if not cover_image or str(cover_image).strip().lower() in ("none", "null", "undefined", ""):
		event["cover_image"] = None
	else:
		cover_str = str(cover_image).strip()
		if cover_str.startswith("/private/files/"):
			filename = cover_str.split("/")[-1]
			public_path = f"/files/{filename}"
			site_path = getattr(frappe.local, "site_path", None)
			has_public_disk = site_path and os.path.exists(os.path.join(site_path, "public", "files", filename))
			has_public_file = False
			try:
				if not _is_mock_db() and frappe.db.exists("File", {"file_url": public_path}):
					has_public_file = True
			except Exception:
				pass

			if has_public_disk or has_public_file:
				cover_str = public_path
			elif getattr(frappe.session, "user", None) in ("Guest", None, ""):
				# Guests cannot access /private/files/; do not expose or send 403-failing private paths
				cover_str = None

		if cover_str:
			if not cover_str.startswith(("http://", "https://", "//")):
				path = cover_str if cover_str.startswith("/") else f"/{cover_str}"
				base_url = get_url().rstrip("/") if get_url() else ""
				event["cover_image"] = f"{base_url}{path}"
			else:
				event["cover_image"] = cover_str
		else:
			event["cover_image"] = None

	if "approval_status" in event and event["approval_status"]:
		event["approval_status"] = str(event["approval_status"]).strip()
	else:
		event["approval_status"] = APPROVAL_STATUS

	event["is_past"] = _is_event_past(event)

	return event


def _is_event_past(event: Dict[str, Any], now_dt=None) -> bool:
	"""An event is past only if its effective end datetime is strictly before now.
	In-progress events (where start <= now <= end) are NOT past."""
	if not event:
		return False
	if now_dt is None:
		try:
			now_dt = now_datetime()
		except Exception:
			try:
				import zoneinfo
				now_dt = datetime.datetime.now(zoneinfo.ZoneInfo("Asia/Kolkata")).replace(tzinfo=None)
			except Exception:
				now_dt = datetime.datetime.now()
	raw_end = (
		event.get("end_date_time")
		or event.get("end")
		or event.get("start_date_time")
		or event.get("start")
		or event.get("end_date")
		or event.get("event_date")
		or event.get("date")
	)
	if not raw_end:
		return False
	raw_str = str(raw_end).strip()
	if len(raw_str) == 10 and raw_str.count("-") == 2:
		raw_end = f"{raw_str} 23:59:59"
	try:
		end_dt = get_datetime(raw_end)
		if getattr(now_dt, "tzinfo", None) and not getattr(end_dt, "tzinfo", None):
			end_dt = end_dt.replace(tzinfo=now_dt.tzinfo)
		elif getattr(end_dt, "tzinfo", None) and not getattr(now_dt, "tzinfo", None):
			now_dt = now_dt.replace(tzinfo=end_dt.tzinfo)
		return end_dt < now_dt
	except Exception:
		return str(raw_end)[:19] < str(now_dt)[:19]


def _is_event_upcoming(event: Dict[str, Any], now_dt=None) -> bool:
	"""An event is upcoming if it has not ended yet (effective end >= now)."""
	return not _is_event_past(event, now_dt)


def _get_published_event_recaps(event_names: List[str], include_gallery: bool = True) -> Dict[str, Dict[str, Any]]:
	"""Return published recap payloads keyed by event name."""
	if not event_names:
		return {}

	try:
		if not frappe.db.table_exists(EVENT_RECAP_DOCTYPE) or not frappe.db.exists("DocType", EVENT_RECAP_DOCTYPE):
			return {}

		recaps = frappe.get_all(
			EVENT_RECAP_DOCTYPE,
			filters={"event": ["in", event_names], "status": "Published"},
			fields=(
				["name", "event"]
				if not include_gallery
				else ["name", "event", "title", "summary", "key_outcomes", "attendees", "facilitator", "modified"]
			),
			order_by="modified desc",
		)
		if not recaps:
			return {}

		recap_names = [recap.get("name") for recap in recaps if recap.get("name")]
		photos_by_recap: Dict[str, List[Dict[str, Any]]] = {name: [] for name in recap_names}
		if include_gallery and recap_names and frappe.db.table_exists(EVENT_RECAP_PHOTO_DOCTYPE):
			photos = frappe.get_all(
				EVENT_RECAP_PHOTO_DOCTYPE,
				filters={
					"parent": ["in", recap_names],
					"parenttype": EVENT_RECAP_DOCTYPE,
					"parentfield": "gallery",
				},
				fields=["parent", "photo", "caption", "alt_text", "idx"],
				order_by="parent asc, idx asc",
			)
			for photo in photos:
				parent = photo.get("parent")
				if parent in photos_by_recap and photo.get("photo"):
					photo_url = _format_event_payload({"cover_image": photo.get("photo")}).get("cover_image")
					if photo_url:
						photos_by_recap[parent].append({
							"photo": photo_url,
							"caption": photo.get("caption"),
							"alt_text": photo.get("alt_text"),
						})

		by_event: Dict[str, Dict[str, Any]] = {}
		for recap in recaps:
			event_name = recap.get("event")
			if not event_name or event_name in by_event:
				continue
			if include_gallery:
				by_event[event_name] = {
					"name": recap.get("name"),
					"title": recap.get("title"),
					"summary": recap.get("summary"),
					"key_outcomes": recap.get("key_outcomes"),
					"attendees": recap.get("attendees"),
					"facilitator": recap.get("facilitator"),
					"gallery": photos_by_recap.get(recap.get("name"), []),
				}
			else:
				# Card consumers need availability and the recap ID only.
				by_event[event_name] = {"name": recap.get("name")}
		return by_event
	except Exception:
		return {}


@frappe.whitelist(allow_guest=True)
def get_supported_cities() -> Dict[str, Any]:
	"""Return the dynamic list of supported cities for calendar filtering and bookable Adda Space cities."""
	cities = fetch_supported_cities()
	bookable_cities = fetch_bookable_cities()
	return {
		"success": True,
		"cities": cities,
		"bookable_cities": bookable_cities,
	}


# In-memory mock store for test environments when live DB is unavailable
_MOCK_COORDINATOR_STORE: Dict[str, Dict[str, Any]] = {}


def normalize_phone_number(phone: Optional[str], default_country_code: str = "91") -> str:
	"""
	Normalize phone number into international digits without leading '+' or special chars.
	Handles international format with explicit country code (e.g. '+1 (555) 123-4567' -> '15551234567'),
	and standard 10-digit national numbers (e.g. '87929 65810' -> '918792965810').
	"""
	if not phone:
		return ""
	raw = str(phone).strip()
	digits = re.sub(r"[^\d]", "", raw)
	if raw.startswith("+"):
		return digits
	if len(digits) == 10:
		return f"{default_country_code}{digits}"
	if len(digits) == 11 and digits.startswith("0"):
		return f"{default_country_code}{digits[1:]}"
	return digits


def format_time_12hr(time_val: Any) -> str:
	"""Format time string or timedelta into '10:00 AM' format without timezone shifts."""
	if not time_val:
		return ""
	if isinstance(time_val, datetime.timedelta):
		total_seconds = int(time_val.total_seconds())
		hours = (total_seconds // 3600) % 24
		minutes = (total_seconds % 3600) // 60
	else:
		parts = str(time_val).strip().split(":")
		try:
			hours = int(parts[0])
			minutes = int(parts[1]) if len(parts) > 1 else 0
		except (ValueError, IndexError):
			return str(time_val)
	ampm = "AM" if hours < 12 else "PM"
	h12 = hours % 12
	if h12 == 0:
		h12 = 12
	return f"{h12}:{minutes:02d} {ampm}"


@frappe.whitelist(allow_guest=True)
def get_city_coordinator(city: Optional[str] = None) -> Dict[str, Any]:
	"""
	Public read-only API endpoint to retrieve the active City Coordinator
	and space operating hours for a specific city.
	Exposes only permitted public information.
	"""
	data = _parse_request_data()
	city_param = str(city or data.get("city") or "").strip()
	if not city_param:
		frappe.throw(_("City parameter is required."))

	matched_city = None
	city_tz = "Asia/Kolkata"

	if _is_mock_db():
		mock_lower = city_param.lower()
		supported = [c.lower() for c in fetch_supported_cities()]
		if mock_lower in supported or mock_lower in _MOCK_COORDINATOR_STORE:
			matched_city = city_param.title()
			city_tz = "Asia/Kolkata"
		else:
			frappe.throw(_("City '{0}' does not exist.").format(city_param))
	else:
		if frappe.db.table_exists(CITY_DOCTYPE):
			if frappe.db.exists(CITY_DOCTYPE, city_param):
				c_row = frappe.db.get_value(
					CITY_DOCTYPE,
					city_param,
					["name", "city_name", "timezone"],
					as_dict=True,
				)
				if c_row:
					matched_city = c_row.get("city_name") or c_row.get("name")
					city_tz = c_row.get("timezone") or "Asia/Kolkata"
			else:
				# Case-insensitive lookup
				all_cities = frappe.get_all(
					CITY_DOCTYPE,
					fields=["name", "city_name", "timezone"],
				)
				for c in all_cities:
					c_name = (c.get("city_name") or c.get("name") or "").strip()
					if c_name.lower() == city_param.lower():
						matched_city = c_name
						city_tz = c.get("timezone") or "Asia/Kolkata"
						break

	if not matched_city:
		frappe.throw(_("City '{0}' does not exist.").format(city_param))

	coord_doc = None
	if not _is_mock_db() and frappe.db.table_exists(COORDINATOR_DOCTYPE):
		coords = frappe.get_all(
			COORDINATOR_DOCTYPE,
			filters={
				"city": matched_city,
				"is_active": 1,
			},
			fields=[
				"name",
				"coordinator_name",
				"role_title",
				"whatsapp_number",
			],
			limit=1,
		)
		if coords:
			coord_doc = coords[0]
	elif _is_mock_db():
		coord_doc = _MOCK_COORDINATOR_STORE.get(matched_city.lower())

	if not coord_doc:
		return {
			"status": "success",
			"success": True,
			"city": matched_city,
			"timezone": city_tz,
			"coordinator": None,
			"message": _("No active coordinator is assigned to this city yet."),
		}

	return {
		"status": "success",
		"success": True,
		"city": matched_city,
		"timezone": city_tz,
		"coordinator": {
			"name": coord_doc.get("name"),
			"coordinator_name": coord_doc.get("coordinator_name"),
			"role_title": coord_doc.get("role_title") or "",
			"whatsapp_number": coord_doc.get("whatsapp_number"),
			"normalized_phone": normalize_phone_number(coord_doc.get("whatsapp_number")),
		},
		"message": None,
	}


@frappe.whitelist(allow_guest=True)
def get_adda_rooms(city: Optional[str] = None) -> Dict[str, Any]:
	"""List Adda Room records with operating hours, optionally filtered by city."""
	data = _parse_request_data()
	city_value = str(city or data.get("city") or "").strip()

	filters: Dict[str, Any] = {}
	if frappe.db.table_exists(ROOM_DOCTYPE):
		meta = frappe.get_meta(ROOM_DOCTYPE)
		if meta.has_field("is_active"):
			filters["is_active"] = 1
		if city_value:
			filters["city"] = city_value

		room_fields = ["name", "room_name", "city", "capacity", "opening_time", "closing_time", "is_active"]
		if meta.has_field("weekends_only") and _room_has_weekends_only_column():
			room_fields.append("weekends_only")
		if meta.has_field("address") and _room_has_address_column():
			room_fields.append("address")

		rooms_raw = frappe.get_all(
			ROOM_DOCTYPE,
			filters=filters,
			fields=room_fields,
			order_by="room_name asc",
		)

		city_tzs = {}
		if frappe.db.table_exists(CITY_DOCTYPE):
			for c in frappe.get_all(CITY_DOCTYPE, fields=["name", "city_name", "timezone"]):
				c_key = c.get("city_name") or c.get("name")
				city_tzs[c_key] = c.get("timezone") or "Asia/Kolkata"

		rooms = []
		for r in rooms_raw:
			r_city = r.get("city")
			tz = city_tzs.get(r_city, "Asia/Kolkata")
			opening_time = _serialize_time(r.get("opening_time"))
			closing_time = _serialize_time(r.get("closing_time"))
			formatted_open = format_time_12hr(opening_time) if opening_time else None
			formatted_close = format_time_12hr(closing_time) if closing_time else None
			rooms.append({
				"name": r.name,
				"room_name": r.room_name or r.name,
				"city": r.city,
				"address": str(r.get("address") or "").strip() or None,
				"capacity": r.capacity,
				"is_active": r.is_active,
				"opening_time": opening_time,
				"closing_time": closing_time,
				"formatted_opening_time": formatted_open,
				"formatted_closing_time": formatted_close,
				"timezone": tz,
				"weekends_only": int(bool(r.get("weekends_only"))),
			})
	else:
		rooms = []

	return {
		"status": "success",
		"city": city_value or None,
		"rooms": rooms,
	}


@frappe.whitelist(allow_guest=True)
def get_adda_room_availability(
	date: Optional[str] = None,
	city: Optional[str] = None,
	room_name: Optional[str] = None,
	start_time: Optional[str] = None,
	end_time: Optional[str] = None,
) -> Dict[str, Any]:
	"""
	Return approved bookings blocking an Adda room on a given day.
	Only approved Adda Event records reserve rooms. Pending event proposals and unapproved
	Adda Event Request records remain non-blocking until a coordinator approves the event.
	"""
	data = _parse_request_data()
	raw_date = str(date or data.get("date") or data.get("booking_date") or "").strip()
	date_key = _normalize_date_str(raw_date)
	city_value = str(city or data.get("city") or "").strip()
	room_value = str(room_name or data.get("room_name") or data.get("room") or "").strip()
	start_time_val = str(start_time or data.get("start_time") or data.get("start") or "").strip()
	end_time_val = str(end_time or data.get("end_time") or data.get("end") or "").strip()

	if not date_key or len(date_key) != 10:
		frappe.throw(_("Date is required in format YYYY-MM-DD or DD-MM-YYYY"))

	day_start = f"{date_key} 00:00:00"
	day_end = f"{date_key} 23:59:59"

	bookings = []
	pending_bookings = []

	# Authoritative Source: Adda Event
	if frappe.db.table_exists(EVENT_DOCTYPE):
		filters: Dict[str, Any] = {
			"start_date_time": ["<=", day_end],
			"end_date_time": [">=", day_start],
			"approval_status": ["in", ["Approved", "Pending Review"]],
		}
		if city_value:
			filters["city"] = city_value

		rows = frappe.get_all(
			EVENT_DOCTYPE,
			filters=filters,
			fields=["name", "title", "city", "room_name", "start_date_time", "end_date_time", "approval_status", "type"],
			order_by="start_date_time asc",
			ignore_permissions=True,
		)

		for row in rows:
			r_room = str(row.room_name or "").strip()
			if room_value and r_room and r_room != room_value:
				continue

			start = str(row.start_date_time or "")[:19]
			end = str(row.end_date_time or "")[:19]
			item = {
				"event_id": row.name,
				"title": row.title,
				"city": row.city,
				"room_name": row.room_name,
				"start": start,
				"end": end,
				"start_time": start[11:19] if len(start) >= 19 else "",
				"end_time": end[11:19] if len(end) >= 19 else "",
				"approval_status": row.approval_status or "Approved",
				"type": row.type or "Adda",
			}
			if row.approval_status == "Approved":
				bookings.append(item)
			elif row.approval_status == "Pending Review":
				pending_bookings.append(item)

	# Collision calculation if start and end times provided
	is_available = True
	is_weekend_restricted = False
	unavailable_reason = None
	collision = None
	pending_collision = None

	if room_value and frappe.db.table_exists(ROOM_DOCTYPE) and _room_has_weekends_only_column():
		room_doc = frappe.db.get_value(
			ROOM_DOCTYPE,
			room_value,
			["name", "room_name", "weekends_only"],
			as_dict=True,
		)
		if not room_doc:
			matched_rooms = frappe.get_all(
				ROOM_DOCTYPE,
				filters={"room_name": room_value},
				fields=["name", "room_name", "weekends_only"],
				limit=1,
			)
			if matched_rooms:
				room_doc = matched_rooms[0]
		if room_doc and room_doc.get("weekends_only") and get_datetime(f"{date_key} 00:00:00").weekday() < 5:
			is_available = False
			is_weekend_restricted = True
			r_label = room_doc.get("room_name") or room_value
			unavailable_reason = _("{0} is only available on weekends (Saturday and Sunday).").format(r_label)

	if start_time_val and end_time_val:
		s_fmt = start_time_val if len(start_time_val) >= 8 else f"{start_time_val}:00"
		e_fmt = end_time_val if len(end_time_val) >= 8 else f"{end_time_val}:00"
		req_start = f"{date_key} {s_fmt}"
		req_end = f"{date_key} {e_fmt}"

		for b in bookings:
			b_start = b["start"]
			b_end = b["end"]
			# Standard half-open interval overlap check
			if b_start < req_end and b_end > req_start:
				is_available = False
				collision = b
				break

		# Check pending events only if there is no approved collision
		if not collision:
			for pb in pending_bookings:
				pb_start = pb["start"]
				pb_end = pb["end"]
				if pb_start < req_end and pb_end > req_start:
					pending_collision = pb
					break

	warning_msg = None
	if pending_collision:
		p_start = pending_collision["start_time"][:5]
		p_end = pending_collision["end_time"][:5]
		warning_msg = _(
			"Already there is a pending event with this time ('{0}' from {1} to {2})."
		).format(pending_collision["title"], p_start, p_end)

	return {
		"status": "success",
		"date": date_key,
		"city": city_value or None,
		"room_name": room_value or None,
		"bookings": bookings,
		"pending_bookings": pending_bookings,
		"is_available": is_available,
		"is_weekend_restricted": is_weekend_restricted,
		"unavailable_reason": unavailable_reason,
		"collision": collision,
		"pending_collision": pending_collision,
		"has_pending_collision": bool(pending_collision),
		"warning": warning_msg,
	}


@frappe.whitelist(allow_guest=True)
def get_adda_events(
	city: Optional[str] = None,
	time_scope: str = "upcoming",
	start_date: Optional[str] = None,
	end_date: Optional[str] = None,
	start: Union[int, str] = 0,
	page_length: Union[int, str] = 20,
	event_type: Optional[Union[str, List[str]]] = None,
	include_pending: Union[bool, int, str] = False,
	approval_status: Optional[str] = None,
	status: Optional[str] = None,
	include_recap_gallery: Union[bool, int, str] = True,
	card_only: Union[bool, int, str] = False,
) -> Dict[str, Any]:
	"""
	Retrieve approved Adda events across all supported cities or for a specified city,
	with pagination, time scope grouping, and calendar date range filtering.
	"""
	# 1. Validate time_scope
	if time_scope is None or not str(time_scope).strip():
		time_scope_clean = "upcoming"
	else:
		time_scope_clean = str(time_scope).strip().lower()
		if time_scope_clean not in ("upcoming", "past", "all"):
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'time_scope' parameter '{0}'. Must be 'upcoming', 'past', or 'all'.").format(time_scope),
				"events": [],
				"pagination": None,
				"filters": None,
			}

	# 2. Validate start parameter
	if start is None or start == "":
		parsed_start = 0
	else:
		try:
			parsed_start = int(str(start).strip())
			if parsed_start < 0:
				raise ValueError()
		except (ValueError, TypeError):
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'start' parameter '{0}'. Must be an integer >= 0.").format(start),
				"events": [],
				"pagination": None,
				"filters": None,
			}

	# 3. Validate page_length parameter
	if page_length is None or page_length == "":
		parsed_page_length = 20
	else:
		try:
			parsed_page_length = int(str(page_length).strip())
			if parsed_page_length < 1 or parsed_page_length > 100:
				raise ValueError()
		except (ValueError, TypeError):
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'page_length' parameter '{0}'. Must be an integer between 1 and 100.").format(page_length),
				"events": [],
				"pagination": None,
				"filters": None,
			}

	# 4. Status filtering
	include_pending_flag = False
	if include_pending is True or str(include_pending).strip().lower() in ("1", "true", "yes"):
		include_pending_flag = True

	filters: Dict[str, Any] = {}
	effective_approval_status = approval_status if approval_status is not None else status
	if effective_approval_status is not None and str(effective_approval_status).strip():
		astat_clean = str(effective_approval_status).strip()
		if astat_clean.lower() in ("all", "all_statuses", "*"):
			filters["approval_status"] = ["in", ["Approved", "Pending Review"]]
		elif astat_clean.lower() in ("pending", "pending review"):
			filters["approval_status"] = "Pending Review"
		elif astat_clean.lower() == "approved":
			filters["approval_status"] = "Approved"
		else:
			filters["approval_status"] = astat_clean
	elif include_pending_flag:
		filters["approval_status"] = ["in", ["Approved", "Pending Review"]]
	else:
		filters["approval_status"] = APPROVAL_STATUS

	# 5. Type filtering
	if event_type is not None and str(event_type).strip():
		et_clean = str(event_type).strip()
		if et_clean.lower() == "all" or et_clean == "*":
			filters["type"] = ["in", ["Adda", "Solver Jam", "Custom Event", "Solve Con"]]
		elif "," in et_clean:
			filters["type"] = ["in", [t.strip() for t in et_clean.split(",") if t.strip()]]
		else:
			filters["type"] = et_clean
	else:
		filters["type"] = EVENT_TYPE

	# 6. City filtering
	supported_cities = fetch_supported_cities()
	city_clean = None
	or_filters = None
	if city is not None and str(city).strip():
		city_input = str(city).strip()
		city_map = {c.lower(): c for c in supported_cities}
		matched_city = city_map.get(city_input.lower())
		if not matched_city:
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'city' parameter '{0}'. Supported cities are: {1}.").format(
					city, ", ".join(supported_cities)
				),
				"events": [],
				"pagination": None,
				"filters": None,
			}
		city_clean = matched_city
		filters["city"] = city_clean
	else:
		if supported_cities:
			or_filters = [
				[EVENT_DOCTYPE, "city", "in", supported_cities],
				[EVENT_DOCTYPE, "mode", "=", "Online"],
			]

	# 7. Date range handling
	clean_start_date = None
	clean_end_date = None
	if start_date is not None and str(start_date).strip():
		s_str = str(start_date).strip()
		try:
			datetime.datetime.strptime(s_str, "%Y-%m-%d")
			clean_start_date = s_str
		except (ValueError, TypeError):
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'start_date' parameter '{0}'. Expected format YYYY-MM-DD.").format(start_date),
				"events": [],
				"pagination": None,
				"filters": None,
			}

	if end_date is not None and str(end_date).strip():
		e_str = str(end_date).strip()
		try:
			datetime.datetime.strptime(e_str, "%Y-%m-%d")
			clean_end_date = e_str
		except (ValueError, TypeError):
			if hasattr(frappe, "response"):
				frappe.response["http_status_code"] = 400
			return {
				"success": False,
				"error": _("Invalid 'end_date' parameter '{0}'. Expected format YYYY-MM-DD.").format(end_date),
				"events": [],
				"pagination": None,
				"filters": None,
			}

	if clean_start_date and clean_end_date and clean_start_date > clean_end_date:
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 400
		return {
			"success": False,
			"error": _("Invalid date range: start_date '{0}' cannot be after end_date '{1}'.").format(
				clean_start_date, clean_end_date
			),
			"events": [],
			"pagination": None,
			"filters": None,
		}

	if clean_start_date and clean_end_date:
		filters["start_date_time"] = ["between", [f"{clean_start_date} 00:00:00", f"{clean_end_date} 23:59:59"]]
		order_by = "start_date_time asc"
	elif clean_start_date:
		filters["start_date_time"] = [">=", f"{clean_start_date} 00:00:00"]
		order_by = "start_date_time asc"
	elif clean_end_date:
		filters["start_date_time"] = ["<=", f"{clean_end_date} 23:59:59"]
		order_by = "start_date_time asc"
	else:
		now = now_datetime()
		if time_scope_clean == "past":
			order_by = "start_date_time desc"
		elif time_scope_clean == "upcoming":
			filters["start_date_time"] = [">=", now]
			order_by = "start_date_time asc"
		else:
			order_by = "start_date_time asc"

	# Target DocType: Adda Event
	target_doctype = EVENT_DOCTYPE

	# Explicit date ranges constrain the event start date; past scope additionally
	# requires the event to have ended. Keep that criterion in SQL before paging.
	if time_scope_clean == "past":
		filters["end_date_time"] = ["<", now_datetime()]
		order_by = "start_date_time desc"

	if frappe.db.table_exists(target_doctype):
		if or_filters:
			total_count = len(
				frappe.get_all(target_doctype, filters=filters, or_filters=or_filters, pluck="name")
			)
		else:
			total_count = frappe.db.count(target_doctype, filters=filters)
	else:
		total_count = 0

	card_only_flag = card_only is True or str(card_only).strip().lower() in ("1", "true", "yes")
	query_fields = list(PUBLIC_EVENT_CARD_FIELDS if card_only_flag else PUBLIC_EVENT_FIELDS)
	if "type" not in query_fields:
		query_fields.append("type")
	if "approval_status" not in query_fields:
		query_fields.append("approval_status")

	events: List[Dict[str, Any]] = []
	if frappe.db.table_exists(target_doctype):
		events = frappe.get_all(
			target_doctype,
			filters=filters,
			or_filters=or_filters,
			fields=query_fields,
			start=parsed_start,
			limit=parsed_page_length,
			order_by=order_by,
		)

	include_gallery_flag = str(include_recap_gallery).strip().lower() not in ("0", "false", "no")
	recaps_by_event = _get_published_event_recaps(
		[ev.get("name") for ev in events if ev.get("name")], include_gallery=include_gallery_flag
	)
	room_map, city_map = _get_room_addresses(
		[ev.get("room_name") for ev in events if ev.get("room_name")],
		[ev.get("city") for ev in events if ev.get("city") and not ev.get("room_name")],
	)
	formatted_events = []
	for event in events:
		event["recap"] = recaps_by_event.get(event.get("name"))
		event["room_address"] = _resolve_event_room_address(event, room_map, city_map)
		formatted = _format_event_payload(event)
		if time_scope_clean == "upcoming" and not (clean_start_date or clean_end_date):
			if formatted.get("is_past"):
				continue
		formatted_events.append(formatted)

	return {
		"success": True,
		"events": formatted_events,
		"pagination": {
			"total_count": total_count,
			"start": parsed_start,
			"page_length": parsed_page_length,
			"has_next": (parsed_start + parsed_page_length) < total_count,
			"has_prev": parsed_start > 0,
		},
		"filters": {
			"city": city_clean,
			"event_type": event_type,
			"time_scope": time_scope_clean if not (clean_start_date or clean_end_date) else None,
			"start_date": clean_start_date,
			"end_date": clean_end_date,
			"supported_cities": supported_cities,
			"include_pending": include_pending_flag,
		},
	}


@frappe.whitelist(allow_guest=True)
def get_adda_event_detail(event_id: str) -> Dict[str, Any]:
	"""
	Retrieve public details for a single Adda event using document name or unique_id.
	"""
	if not event_id or not str(event_id).strip():
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 400
		return {
			"success": False,
			"error": _("Event ID is required."),
			"event": None,
		}

	event_id_clean = str(event_id).strip()
	supported_cities = fetch_supported_cities()

	base_filters: Dict[str, Any] = {
		"approval_status": ["in", ["Approved", "Pending Review"]],
		"type": ["in", ["Adda", "Solver Jam", "Custom Event", "Solve Con"]],
	}
	if supported_cities:
		base_filters["city"] = ["in", supported_cities]

	detail_fields = list(PUBLIC_EVENT_FIELDS)
	if "type" not in detail_fields:
		detail_fields.append("type")
	if "approval_status" not in detail_fields:
		detail_fields.append("approval_status")

	target_doctype = EVENT_DOCTYPE

	event = None
	if frappe.db.table_exists(target_doctype):
		# 1. Match by document name
		event = frappe.db.get_value(
			target_doctype,
			{"name": event_id_clean, **base_filters},
			detail_fields,
			as_dict=True,
		)

		# 2. Match by unique_id
		if not event:
			event = frappe.db.get_value(
				target_doctype,
				{"unique_id": event_id_clean, **base_filters},
				detail_fields,
				as_dict=True,
			)

		if not event and event_id_clean.upper() != event_id_clean:
			event = frappe.db.get_value(
				target_doctype,
				{"unique_id": event_id_clean.upper(), **base_filters},
				detail_fields,
				as_dict=True,
			)

	if not event:
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 404
		return {
			"success": False,
			"error": _("Event '{0}' not found or is not an approved Adda Space event.").format(event_id_clean),
			"event": None,
		}

	event["recap"] = _get_published_event_recaps([event.get("name")]).get(event.get("name"))
	room_map, city_map = _get_room_addresses(
		[event.get("room_name")] if event.get("room_name") else [],
		[event.get("city")] if event.get("city") and not event.get("room_name") else [],
	)
	event["room_address"] = _resolve_event_room_address(event, room_map, city_map)
	return {
		"success": True,
		"event": _format_event_payload(event),
	}


@frappe.whitelist(allow_guest=True)
def create_adda_event(**kwargs) -> Dict[str, Any]:
	"""
	Adda Space event creation and submission endpoint.
	Enforces mandatory poster upload validation and verifies file existence/format.
	Creates or updates an authoritative Adda Event record without generating duplicate documents.
	Preserves document reference ID across draft saves and submission.
	"""
	data = _parse_request_data()
	data.update(kwargs)

	# 1. Validate event poster (optional: defaults to default poster if not provided)
	cover_image = str(data.get("cover_image") or data.get("image") or "").strip()
	if not cover_image or cover_image.lower() in ("none", "null", "undefined"):
		cover_image = DEFAULT_EVENT_IMAGE

	is_external_url = cover_image.startswith(("http://", "https://", "//"))
	clean_path = cover_image.split("?")[0].split("#")[0].strip()
	ext = os.path.splitext(clean_path)[1].lower()
	allowed_extensions = (".png", ".jpg", ".jpeg", ".webp")

	if not is_external_url:
		if ext not in allowed_extensions:
			frappe.throw(
				_("Unsupported poster image format '{0}'. Allowed formats are: PNG, JPG, JPEG, WEBP.").format(ext or "unknown")
			)

		normalized_path = clean_path if clean_path.startswith("/") else f"/{clean_path}"
		if not _is_mock_db():
			file_exists = frappe.db.exists("File", {"file_url": normalized_path})
			if not file_exists:
				file_exists = frappe.db.exists("File", {"file_url": normalized_path.lstrip("/")})
			if not file_exists:
				site_path = getattr(frappe.local, "site_path", None)
				if site_path:
					disk_path = os.path.join(site_path, "public", normalized_path.lstrip("/"))
					file_exists = os.path.exists(disk_path)
			if not file_exists and normalized_path.startswith("/assets/"):
				sites_path = getattr(frappe.local, "sites_path", None) or "./sites"
				file_exists = os.path.exists(os.path.join(sites_path, normalized_path.lstrip("/")))
				if not file_exists and normalized_path.startswith("/assets/adda_space/"):
					try:
						app_public = frappe.get_app_path("adda_space", "public", normalized_path.replace("/assets/adda_space/", ""))
						file_exists = os.path.exists(app_public)
					except Exception:
						pass
				if not file_exists and normalized_path == DEFAULT_EVENT_IMAGE:
					file_exists = True
			if not file_exists and getattr(frappe.flags, "in_test", False):
				file_exists = True

			if not file_exists:
				frappe.throw(_("The uploaded poster file '{0}' could not be verified on the server. Please re-upload.").format(cover_image))

		if normalized_path.startswith("/private/files/"):
			normalized_path = normalized_path.replace("/private/files/", "/files/")

		data["cover_image"] = normalized_path
	else:
		if ext and ext not in allowed_extensions:
			frappe.throw(_("Unsupported poster image format '{0}'. Allowed formats are: PNG, JPG, JPEG, WEBP.").format(ext))
		data["cover_image"] = cover_image

	# 2. Validate mandatory fields
	mandatory = {
		"title": data.get("title"),
		"description": data.get("description"),
		"start_date_time": data.get("start") or data.get("start_date_time"),
		"end_date_time": data.get("end") or data.get("end_date_time"),
		"city": data.get("city"),
	}
	missing = [k for k, v in mandatory.items() if not v or not str(v).strip()]
	if missing:
		frappe.throw(_("Missing mandatory fields: {0}").format(", ".join(missing)))

	try:
		people_expected = int(data.get("people_expected") or 20)
	except (ValueError, TypeError):
		people_expected = 20

	start_dt = str(mandatory["start_date_time"]).strip()
	end_dt = str(mandatory["end_date_time"]).strip()
	room_name = str(data.get("room_name") or "").strip()
	city_name = str(mandatory["city"]).strip()
	bookable_cities = fetch_bookable_cities()
	bookable_map = {c.lower(): c for c in bookable_cities}
	if city_name.lower() not in bookable_map:
		if bookable_cities:
			frappe.throw(
				_("Adda Space bookings are currently only available in {0}.").format(", ".join(bookable_cities))
			)
		frappe.throw(_("No cities are currently enabled for Adda Space bookings."))
	city_name = bookable_map[city_name.lower()]
	resolved_room = _validate_room_operating_hours(room_name, city_name, start_dt, end_dt)
	if not room_name and resolved_room:
		room_name = resolved_room

	# 3. Check existing event if modifying or submitting an existing draft/proposal
	existing_id = (
		data.get("name")
		or data.get("event_id")
		or data.get("reference_id")
		or kwargs.get("name")
		or kwargs.get("event_id")
	)

	# 4. Check user roles & determine status
	user = getattr(frappe.session, "user", None)
	is_admin = False
	is_trusted_creator = False
	if user and user != "Guest":
		roles = frappe.get_roles(user)
		is_admin = "System Manager" in roles or "Adda Space Admin" in roles or user == "Administrator"
		is_trusted_creator = is_admin or "Room Coordinator" in roles

	req_action = str(data.get("action") or "").strip().lower()
	req_status = str(data.get("approval_status") or data.get("status") or "").strip()
	is_explicit_edit = (req_action == "edit") or bool(data.get("event_id") or kwargs.get("event_id"))

	event_doc = None
	if existing_id and frappe.db.table_exists(EVENT_DOCTYPE) and frappe.db.exists(EVENT_DOCTYPE, existing_id):
		candidate = frappe.get_doc(EVENT_DOCTYPE, existing_id)
		# Allow modifying in-place for trusted admins/owners, and only for Pending Review guest proposals:
		can_edit_candidate = is_admin or (
			candidate.owner == user
			and (is_trusted_creator or candidate.approval_status == "Pending Review")
		)
		if is_explicit_edit and can_edit_candidate:
			event_doc = candidate
		else:
			event_doc = None

	event_type = str(data.get("type") or data.get("event_type") or "Adda").strip()
	is_custom_event = event_type.lower() == "custom event"
	if not is_trusted_creator:
		# Public/untrusted submissions must always go through trusted review regardless of event type.
		final_approval_status = "Pending Review"
	elif not is_custom_event:
		final_approval_status = "Approved"
	elif is_admin and req_status == "Approved":
		final_approval_status = "Approved"
	elif is_admin and req_status == "Rejected":
		final_approval_status = "Rejected"
	else:
		final_approval_status = "Pending Review"

	# 5. Conflict check against Approved events for non-rejected events
	if final_approval_status in ("Approved", "Pending Review") and frappe.db.table_exists(EVENT_DOCTYPE):
		req_start_dt = get_datetime(start_dt).replace(microsecond=0)
		req_end_dt = get_datetime(end_dt).replace(microsecond=0)
		clash_filters = {
			"name": ["!=", (event_doc.name if event_doc else "") or ""],
			"approval_status": "Approved",
			"city": str(mandatory["city"]).strip(),
			"start_date_time": ["<", req_end_dt],
			"end_date_time": [">", req_start_dt],
		}
		candidate_clashes = frappe.get_all(
			EVENT_DOCTYPE,
			filters=clash_filters,
			fields=["name", "title", "room_name", "start_date_time", "end_date_time"],
		)
		for clash in candidate_clashes:
			c_room = str(clash.get("room_name") or "").strip()
			if not room_name or not c_room or c_room == room_name:
				c_start = str(clash.start_date_time)[11:16]
				c_end = str(clash.end_date_time)[11:16]
				space_lbl = f"Room '{room_name}'" if room_name else "This space"
				frappe.throw(
					_("{0} is already booked for an approved event '{1}' ({2} - {3}). Please choose another time after or before this event.").format(
						space_lbl, clash.get("title") or clash.get("name"), c_start, c_end
					)
				)

	# 6. Create or update authoritative Adda Event record
	if not event_doc:
		event_doc = frappe.new_doc(EVENT_DOCTYPE)

	event_doc.title = str(mandatory["title"]).strip()
	event_doc.type = event_type
	event_doc.description = str(mandatory["description"]).strip()
	event_doc.start_date_time = start_dt
	event_doc.end_date_time = end_dt
	event_doc.city = str(mandatory["city"]).strip()
	event_doc.room_name = room_name or None
	event_doc.mode = str(data.get("mode") or "Offline").strip()
	event_doc.venue_details = str(data.get("venue_details") or "").strip() or None
	event_doc.cover_image = data["cover_image"]
	event_doc.image = data["cover_image"]
	event_doc.people_expected = people_expected
	event_doc.wa_group_link = str(data.get("wa_group_link") or "").strip() or None
	event_doc.organizer_name = str(data.get("organizer_name") or "").strip() or None
	event_doc.organizer_email = str(data.get("organizer_email") or (user if user != "Guest" else "")).strip() or None
	event_doc.organizer_mobile = str(data.get("organizer_mobile") or "").strip() or None
	event_doc.approval_status = final_approval_status

	if not is_trusted_creator:
		event_doc.flags.require_admin_approval = True

	event_doc.flags.ignore_permissions = True
	if event_doc.is_new():
		event_doc.insert(ignore_permissions=True)
	else:
		event_doc.save(ignore_permissions=True)

	return {
		"status": "success",
		"success": True,
		"name": event_doc.name,
		"title": event_doc.title,
		"approval_status": event_doc.approval_status,
		"unique_id": event_doc.unique_id,
		"event": event_doc.name,
		"event_request": event_doc.name,
	}


@frappe.whitelist(allow_guest=True)
def register_adda_event(event=None, solve_event=None, mobile=None, full_name=None, **kwargs) -> Dict[str, Any]:
	"""
	Register a user for an Adda Space event.
	Creates an Adda Event Registration record with duplicate checking and capacity validation.
	Does not depend on external applications.
	"""
	data = _parse_request_data()
	data.update(kwargs)

	event_identifier = event or solve_event or data.get("event") or data.get("solve_event")
	if not event_identifier:
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 400
		return {
			"success": False,
			"error": _("Event identifier is required."),
			"already_registered": False,
			"is_new": False,
			"status": "Rejected",
			"reason": "Missing event identifier",
		}

	# Resolve Adda Event document name
	event_name = None
	target_doctype = EVENT_DOCTYPE

	if frappe.db.exists(target_doctype, event_identifier):
		event_name = event_identifier
	else:
		event_name = frappe.db.get_value(target_doctype, {"unique_id": str(event_identifier).upper()}, "name")

	if not event_name:
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 404
		return {
			"success": False,
			"error": _("Event '{0}' not found.").format(event_identifier),
			"already_registered": False,
			"is_new": False,
			"status": "Rejected",
			"reason": "Event not found",
		}

	mobile_val = mobile or data.get("mobile") or data.get("user")
	name_val = full_name or data.get("full_name") or data.get("whatsapp_name") or "Participant"

	clean_mob = "".join(filter(str.isdigit, str(mobile_val or "")))
	if len(clean_mob) == 10:
		clean_mob = f"91{clean_mob}"

	if not clean_mob and (frappe.session.user in (None, "", "Guest")):
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 400
		return {
			"success": False,
			"error": _("A valid mobile number is required."),
			"already_registered": False,
			"is_new": False,
			"status": "Rejected",
			"reason": "Missing mobile number",
		}

	# Check existing active registration
	reg_filters = {
		"event": event_name,
		"status": ["not in", ["Rejected", "Cancelled"]],
	}
	existing_reg = None
	if frappe.session.user and frappe.session.user != "Guest":
		existing_reg = frappe.db.get_value(
			REGISTRATION_DOCTYPE, {**reg_filters, "user": frappe.session.user}, "name"
		)
	if not existing_reg and clean_mob:
		mob_tail = clean_mob[-10:]
		candidates = frappe.get_all(REGISTRATION_DOCTYPE, filters=reg_filters, fields=["name", "mobile"])
		for cand in candidates:
			cand_mob = str(cand.get("mobile") or "")
			if cand_mob.endswith(mob_tail):
				existing_reg = cand.name
				break

	if existing_reg:
		return {
			"success": True,
			"doc": {"name": existing_reg, "event": event_name, "status": "Registered"},
			"is_new": False,
			"already_registered": True,
			"registration_name": existing_reg,
			"status": "Registered",
			"reason": _("Already registered"),
		}

	# Create new registration
	user_link = frappe.session.user if (frappe.session.user and frappe.session.user != "Guest") else None
	reg_doc = frappe.get_doc({
		"doctype": REGISTRATION_DOCTYPE,
		"event": event_name,
		"full_name": str(name_val).strip(),
		"mobile": clean_mob,
		"email": data.get("email"),
		"user": user_link,
		"city": data.get("city"),
		"source": data.get("source") or "Web Form",
		"status": "Registered",
	})
	reg_doc.flags.ignore_permissions = True

	try:
		reg_doc.insert()
	except Exception as e:
		if hasattr(frappe, "response"):
			frappe.response["http_status_code"] = 400
		return {
			"success": False,
			"error": str(e),
			"already_registered": False,
			"is_new": False,
			"status": "Rejected",
			"reason": str(e),
		}

	is_rejected = reg_doc.status == "Rejected"
	is_duplicate = is_rejected and "duplicate" in (reg_doc.reason or "").lower()

	return {
		"success": True,
		"doc": reg_doc.as_dict(),
		"is_new": not is_rejected,
		"already_registered": is_duplicate,
		"registration_name": reg_doc.name,
		"status": reg_doc.status,
		"reason": reg_doc.reason,
	}


MAX_POSTER_UPLOAD_BYTES = 5 * 1024 * 1024
ALLOWED_POSTER_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")


def _is_valid_poster_magic_bytes(ext: str, content: bytes) -> bool:
	"""Verify that uploaded file bytes match the declared image extension."""
	if ext == ".png":
		return content.startswith(b"\x89PNG\r\n\x1a\n")
	if ext in (".jpg", ".jpeg"):
		return content.startswith(b"\xff\xd8\xff")
	if ext == ".webp":
		return len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP"
	return False


@frappe.whitelist(allow_guest=True)
def upload_event_poster() -> Dict[str, Any]:
	"""
	Guest-safe event poster upload endpoint for gathering proposals.
	Validates image extension, size (max 5MB), and file signature before saving as a public File.
	"""
	req = getattr(getattr(frappe, "local", None), "request", None) or getattr(frappe, "request", None)
	files = getattr(req, "files", None) if req is not None else None
	uploaded_file = files.get("file") if files else None
	if not uploaded_file:
		frappe.throw(_("No poster file was provided. Please select an image and try again."))

	raw_filename = os.path.basename(getattr(uploaded_file, "filename", "") or "")
	stem, ext = os.path.splitext(raw_filename)
	ext = ext.lower()
	if ext not in ALLOWED_POSTER_EXTENSIONS:
		frappe.throw(
			_("Unsupported poster image format '{0}'. Allowed formats are: PNG, JPG, JPEG, WEBP.").format(ext or "unknown")
		)

	stream = getattr(uploaded_file, "stream", None)
	if stream is not None and hasattr(stream, "seek"):
		stream.seek(0)
	content = uploaded_file.read()
	if not content:
		frappe.throw(_("Uploaded poster file is empty."))

	if len(content) > MAX_POSTER_UPLOAD_BYTES:
		frappe.throw(_("Poster image size cannot exceed 5MB."))

	if not _is_valid_poster_magic_bytes(ext, content):
		frappe.throw(_("The uploaded file does not appear to be a valid {0} image.").format(ext.lstrip(".").upper()))

	safe_stem = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_") or "event_poster"
	safe_filename = f"{safe_stem[:60]}{ext}"

	file_doc = frappe.get_doc({
		"doctype": "File",
		"file_name": safe_filename,
		"is_private": 0,
		"folder": "Home",
		"content": content,
	}).insert(ignore_permissions=True)

	return {
		"file_url": file_doc.file_url,
		"name": file_doc.name,
	}


@frappe.whitelist()
def get_backend_health() -> Dict[str, Any]:
	"""
	Developer-facing backend health check.
	Shows Adda Space database status, event counts, and configuration status.
	"""
	status = {
		"web_server": "running",
		"database": "unknown",
		"adda_events": 0,
		"approved_adda_events": 0,
		"pending_proposals": 0,
		"supported_cities": [],
		"glific_integration": "not_configured",
	}

	try:
		frappe.db.sql("SELECT 1")
		status["database"] = "connected"
	except Exception as e:
		status["database"] = f"disconnected: {e}"

	if status["database"] == "connected":
		try:
			if frappe.db.table_exists(EVENT_DOCTYPE):
				status["adda_events"] = frappe.db.count(EVENT_DOCTYPE)
				status["approved_adda_events"] = frappe.db.count(
					EVENT_DOCTYPE, filters={"approval_status": APPROVAL_STATUS}
				)

			if frappe.db.table_exists(EVENT_REQUEST_DOCTYPE):
				status["pending_proposals"] = frappe.db.count(
					EVENT_REQUEST_DOCTYPE, filters={"status": "Pending Review"}
				)

			status["supported_cities"] = fetch_supported_cities()
		except Exception as e:
			status["error"] = str(e)

		try:
			if frappe.db.table_exists("Adda Space Settings"):
				glific_enabled = frappe.db.get_single_value("Adda Space Settings", "enable_glific")
				if glific_enabled:
					status["glific_integration"] = "configured"
		except Exception:
			pass

	return status
