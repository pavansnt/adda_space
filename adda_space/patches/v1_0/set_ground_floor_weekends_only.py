# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import frappe


def execute():
	"""Restrict Ground Floor in Bengaluru to weekend-only availability."""
	if not frappe.db.table_exists("Adda Room"):
		return

	if not frappe.db.has_column("Adda Room", "weekends_only"):
		return

	rooms = frappe.get_all(
		"Adda Room",
		filters={"city": "Bengaluru"},
		fields=["name", "room_name", "weekends_only"],
	)
	for room in rooms:
		label = (room.get("room_name") or room.get("name") or "").lower()
		if "ground floor" in label and not room.get("weekends_only"):
			frappe.db.set_value("Adda Room", room.name, "weekends_only", 1, update_modified=False)
