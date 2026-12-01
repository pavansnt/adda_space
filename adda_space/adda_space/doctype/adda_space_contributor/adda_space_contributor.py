# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.model.document import Document


CONTRIBUTOR_TYPES = {"Individual", "Organisation"}
CONTRIBUTION_ROLES = {"Managing Organisation", "Supporter", "Funder"}


class AddaSpaceContributor(Document):
	def validate(self):
		self.clean_fields()
		self.validate_options()
		self.validate_urls()
		if self.contributor_type == "Organisation":
			self.linkedin_url = None

	def clean_fields(self):
		for fieldname in (
			"contributor_name", "city", "country", "short_description", "website", "linkedin_url"
		):
			value = self.get(fieldname)
			if isinstance(value, str):
				self.set(fieldname, value.strip() or None)

	def validate_options(self):
		if self.contributor_type not in CONTRIBUTOR_TYPES:
			frappe.throw(_("Choose Individual or Organisation as the contributor type."))
		if self.contribution_role not in CONTRIBUTION_ROLES:
			frappe.throw(_("Choose a valid contribution role."))
		if self.display_order is not None and self.display_order < 0:
			frappe.throw(_("Display Order cannot be negative."))

	def validate_urls(self):
		for fieldname, label in (("website", _("Website")), ("linkedin_url", _("LinkedIn URL"))):
			value = self.get(fieldname)
			if not value:
				continue
			parsed = urlsplit(value)
			if parsed.scheme not in ("http", "https") or not parsed.hostname:
				frappe.throw(_("{0} must be a complete http or https URL.").format(label))
