# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import frappe


DEFAULT_ADDA_SPACE_CITIES = {"bengaluru", "mysuru", "jalandhar"}


def execute():
	"""Enable Has Adda Space on Bengaluru, Mysuru, and Jalandhar cities."""
	if not frappe.db.table_exists("Adda City"):
		return

	if not frappe.db.has_column("Adda City", "has_adda_space"):
		return

	cities = frappe.get_all("Adda City", fields=["name", "city_name", "has_adda_space"])
	for city in cities:
		label = (city.get("city_name") or city.get("name") or "").strip().lower()
		if label in DEFAULT_ADDA_SPACE_CITIES and not city.get("has_adda_space"):
			frappe.db.set_value("Adda City", city.name, "has_adda_space", 1, update_modified=False)
