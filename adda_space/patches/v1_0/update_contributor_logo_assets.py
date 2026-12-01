# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import frappe


LOGO_UPDATES = {
	"Reap Benefit": {
		"image": "/assets/adda_space/images/reap_benefit_logo_transparent.png",
		"replace_if": (
			None,
			"https://static.wixstatic.com/media/1527e3_dff1235986a446dfadda1feab0f75f4e~mv2.png",
		),
	},
	"Samagata Foundation": {
		"image": "/assets/adda_space/images/samagata_foundation_logo_transparent.png",
		"replace_if": (None,),
	},
}


def execute():
	"""Set the supplied transparent logos without replacing later Desk edits."""
	if not frappe.db.table_exists("Adda Space Contributor"):
		return

	for contributor_name, values in LOGO_UPDATES.items():
		name = frappe.db.get_value("Adda Space Contributor", {"contributor_name": contributor_name}, "name")
		if not name:
			continue
		current_image = frappe.db.get_value("Adda Space Contributor", name, "image")
		if current_image in values["replace_if"]:
			frappe.db.set_value("Adda Space Contributor", name, "image", values["image"])
