# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

from typing import Any, Dict
from urllib.parse import urlsplit

import frappe
from frappe import _


CONTRIBUTOR_DOCTYPE = "Adda Space Contributor"
PUBLIC_FIELDS = [
	"contributor_name",
	"contributor_type",
	"contribution_role",
	"image",
	"city",
	"country",
	"short_description",
	"website",
	"linkedin_url",
]


def _safe_http_url(value: Any) -> str | None:
	value = str(value or "").strip()
	if not value:
		return None
	parsed = urlsplit(value)
	if parsed.scheme not in ("http", "https") or not parsed.hostname:
		return None
	return value


def _public_image(value: Any) -> str | None:
	value = str(value or "").strip()
	if not value or value.startswith(("/private/", "private/")):
		return None
	if value.startswith(("http://", "https://")):
		return _safe_http_url(value)
	if value.startswith(("/files/", "/assets/", "files/", "assets/")):
		return value if value.startswith("/") else "/" + value
	return None


@frappe.whitelist(allow_guest=True)
def get_contributors() -> Dict[str, Any]:
	"""Return active contributor details intended for the public Supporters page."""
	result: Dict[str, Any] = {
		"success": True,
		"managing_organisations": [],
		"supporters": [],
		"funders": [],
	}

	if not frappe.db.table_exists(CONTRIBUTOR_DOCTYPE):
		return result

	try:
		records = frappe.get_all(
			CONTRIBUTOR_DOCTYPE,
			filters={"is_active": 1},
			fields=PUBLIC_FIELDS,
			order_by="display_order asc, contributor_name asc",
		)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Adda Space public contributors API")
		return {
			"success": False,
			"error": _("Contributor information is temporarily unavailable."),
			"managing_organisations": [],
			"supporters": [],
			"funders": [],
		}

	for row in records:
		role = row.get("contribution_role")
		if role == "Managing Organisation":
			group = "managing_organisations"
		elif role == "Supporter":
			group = "supporters"
		elif role == "Funder":
			group = "funders"
		else:
			continue

		result[group].append({
			"contributor_name": row.get("contributor_name"),
			"contributor_type": row.get("contributor_type"),
			"contribution_role": role,
			"image": _public_image(row.get("image")),
			"city": row.get("city"),
			"country": row.get("country"),
			"short_description": row.get("short_description"),
			"website": _safe_http_url(row.get("website")),
			"linkedin_url": _safe_http_url(row.get("linkedin_url")),
		})

	return result
