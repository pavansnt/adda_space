# Copyright (c) 2026, reap_benefit and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from adda_space.api.contributors import get_contributors


class TestApiContributors(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.names = []
		for values in (
			{
				"contributor_name": "API Contributor Test Supporter Earlier",
				"contributor_type": "Organisation",
				"contribution_role": "Supporter",
				"display_order": 1,
				"is_active": 1,
			},
			{
				"contributor_name": "API Contributor Test Supporter",
				"contributor_type": "Individual",
				"contribution_role": "Supporter",
				"display_order": 4,
				"is_active": 1,
				"city": "Bengaluru",
				"linkedin_url": "https://www.linkedin.com/in/test",
				"website": "https://example.org",
			},
			{
				"contributor_name": "API Contributor Test Funder",
				"contributor_type": "Organisation",
				"contribution_role": "Funder",
				"display_order": 1,
				"is_active": 1,
			},
			{
				"contributor_name": "API Contributor Test Inactive",
				"contributor_type": "Organisation",
				"contribution_role": "Supporter",
				"is_active": 0,
			},
		):
			old = frappe.db.get_value("Adda Space Contributor", {"contributor_name": values["contributor_name"]}, "name")
			if old:
				frappe.delete_doc("Adda Space Contributor", old, force=True, ignore_permissions=True)
			doc = frappe.get_doc({"doctype": "Adda Space Contributor", **values})
			doc.insert(ignore_permissions=True)
			self.names.append(doc.name)
			if doc.contributor_name == "API Contributor Test Supporter":
				# Simulate stale legacy values that bypassed controller validation.
				frappe.db.set_value(doc.doctype, doc.name, {
					"website": "javascript:alert(1)",
					"image": "/private/files/not-public.png",
				}, update_modified=False)

	def tearDown(self):
		for name in self.names:
			if frappe.db.exists("Adda Space Contributor", name):
				frappe.delete_doc("Adda Space Contributor", name, force=True, ignore_permissions=True)
		frappe.set_user("Administrator")

	def test_public_payload_groups_active_records_and_sanitizes_fields(self):
		result = get_contributors()
		self.assertTrue(result["success"])
		supporter = next(row for row in result["supporters"] if row["contributor_name"] == "API Contributor Test Supporter")
		self.assertEqual(supporter["image"], None)
		self.assertEqual(supporter["website"], None)
		self.assertEqual(supporter["linkedin_url"], "https://www.linkedin.com/in/test")
		self.assertNotIn("internal_notes", supporter)
		self.assertIn("API Contributor Test Funder", [row["contributor_name"] for row in result["funders"]])
		all_names = [row["contributor_name"] for group in ("managing_organisations", "supporters", "funders") for row in result[group]]
		self.assertNotIn("API Contributor Test Inactive", all_names)
		test_supporters = [row["contributor_name"] for row in result["supporters"] if row["contributor_name"].startswith("API Contributor Test Supporter")]
		self.assertEqual(test_supporters, ["API Contributor Test Supporter Earlier", "API Contributor Test Supporter"])

	def test_guest_cannot_manage_contributors(self):
		frappe.set_user("Guest")
		self.assertFalse(frappe.has_permission("Adda Space Contributor", ptype="read"))
		self.assertFalse(frappe.has_permission("Adda Space Contributor", ptype="create"))
		payload = get_contributors()
		self.assertTrue(payload["success"])
		self.assertIn("API Contributor Test Supporter", [row["contributor_name"] for row in payload["supporters"]])
