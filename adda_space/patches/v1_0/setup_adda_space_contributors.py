# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

import frappe


INITIAL_CONTRIBUTORS = [
	{
		"contributor_name": "Reap Benefit",
		"contributor_type": "Organisation",
		"contribution_role": "Managing Organisation",
		"image": "/assets/adda_space/images/reap_benefit_logo_transparent.png",
		"city": "Bengaluru",
		"country": "India",
		"short_description": "Reap Benefit manages Adda Space, an open voluntary community space for conversations, peer learning and grassroots collaboration.",
		"website": "https://www.reapbenefit.org",
		"display_order": 0,
		"is_active": 1,
	},
	{
		"contributor_name": "Samagata Foundation",
		"contributor_type": "Organisation",
		"contribution_role": "Supporter",
		"image": "/assets/adda_space/images/samagata_foundation_logo_transparent.png",
		"city": "Bengaluru",
		"country": "India",
		"short_description": "Samagata Foundation backs Adda Space, an open voluntary community space for conversations, peer learning and grassroots collaboration.",
		"website": "https://samagata.org",
		"display_order": 0,
		"is_active": 1,
	},
]


def execute():
	"""Insert verified initial contributor records without overwriting Desk edits."""
	if not frappe.db.table_exists("Adda Space Contributor"):
		return

	for values in INITIAL_CONTRIBUTORS:
		if frappe.db.exists("Adda Space Contributor", {"contributor_name": values["contributor_name"]}):
			continue
		frappe.get_doc({"doctype": "Adda Space Contributor", **values}).insert(ignore_permissions=True)
