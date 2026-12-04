# Copyright (c) 2026, reap_benefit and contributors
# For license information, please see license.txt

from contextlib import contextmanager
import hashlib
import json
import mimetypes
import os
from typing import Any
from urllib.parse import unquote, urlsplit

import frappe
from frappe import _
from frappe.utils import get_datetime, get_url, now_datetime
import requests

EVENT_DOCTYPE = "Adda Event"
ELIGIBLE_EVENT_TYPES = frozenset({"Adda", "Solver Jam", "Solve Con"})
SYNC_ENDPOINT_PATH = "/api/method/adda_space_sync_event"
UPLOAD_ENDPOINT_PATH = "/api/method/upload_file"
DEFAULT_EVENT_IMAGE = "/assets/adda_space/images/default_event_poster.jpg"
DEFAULT_TIMEOUT_SECONDS = 15
DEFAULT_MAX_RETRIES = 3
RETRYABLE_STATUS_CODES = frozenset({408, 429, 500, 502, 503, 504})
NON_RETRYABLE_STATUS_CODES = frozenset({400, 401, 403, 404, 422})
SYNC_FIELDS = (
	"solve_ninja_event_id",
	"solve_ninja_sync_status",
	"solve_ninja_last_synced_at",
	"solve_ninja_sync_error",
	"solve_ninja_payload_hash",
	"solve_ninja_retry_count",
)


class SolveNinjaSyncError(Exception):
	"""Raised when outbound Solve Ninja sync fails."""

	def __init__(self, message: str, *, retryable: bool = True, status_code: int | None = None):
		super().__init__(message)
		self.retryable = retryable
		self.status_code = status_code


def _as_bool(value: Any, default: bool = False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	if isinstance(value, (int, float)):
		return bool(value)
	text = str(value).strip().lower()
	if text in ("1", "true", "yes", "on"):
		return True
	if text in ("0", "false", "no", "off", ""):
		return False
	return default


def _get_site_conf() -> dict[str, Any]:
	conf = getattr(frappe, "conf", None)
	if isinstance(conf, dict):
		return conf
	if hasattr(frappe, "get_site_config"):
		try:
			site_conf = frappe.get_site_config()
			if isinstance(site_conf, dict):
				return site_conf
		except Exception:
			pass
	return {}


def get_solve_ninja_config() -> dict[str, Any]:
	"""Load Solve Ninja integration settings from server-side site configuration."""
	conf = _get_site_conf()

	raw_base = str(conf.get("solve_ninja_base_url") or "").strip().rstrip("/")
	if raw_base.endswith(SYNC_ENDPOINT_PATH):
		site_base_url = raw_base[: -len(SYNC_ENDPOINT_PATH)].rstrip("/")
		sync_url = raw_base
	elif raw_base:
		site_base_url = raw_base
		sync_url = f"{site_base_url}{SYNC_ENDPOINT_PATH}"
	else:
		site_base_url = ""
		sync_url = ""

	api_key = str(conf.get("solve_ninja_api_key") or "").strip()
	api_secret = str(conf.get("solve_ninja_api_secret") or "").strip()
	combined_token = str(conf.get("solve_ninja_api_token") or "").strip()
	if not (api_key and api_secret) and ":" in combined_token:
		api_key, api_secret = [part.strip() for part in combined_token.split(":", 1)]

	token = f"{api_key}:{api_secret}" if (api_key and api_secret) else ""
	has_credentials = bool(site_base_url and token)
	explicit_enabled = conf.get("solve_ninja_sync_enabled")
	enabled = has_credentials and _as_bool(explicit_enabled, default=True)

	try:
		timeout = float(conf.get("solve_ninja_timeout") or DEFAULT_TIMEOUT_SECONDS)
		if timeout <= 0:
			timeout = DEFAULT_TIMEOUT_SECONDS
	except (TypeError, ValueError):
		timeout = DEFAULT_TIMEOUT_SECONDS

	try:
		max_retries = int(
			conf.get("solve_ninja_max_retries")
			if conf.get("solve_ninja_max_retries") is not None
			else DEFAULT_MAX_RETRIES
		)
		if max_retries < 0:
			max_retries = DEFAULT_MAX_RETRIES
	except (TypeError, ValueError):
		max_retries = DEFAULT_MAX_RETRIES

	adda_space_base_url = str(conf.get("adda_space_base_url") or "").strip().rstrip("/")
	if not adda_space_base_url:
		try:
			adda_space_base_url = str(get_url() or "").strip().rstrip("/")
		except Exception:
			adda_space_base_url = ""

	return {
		"enabled": enabled,
		"configured": has_credentials,
		"site_base_url": site_base_url,
		"sync_url": sync_url,
		"upload_url": f"{site_base_url}{UPLOAD_ENDPOINT_PATH}" if site_base_url else "",
		"token": token,
		"timeout": timeout,
		"max_retries": max_retries,
		"adda_space_base_url": adda_space_base_url,
		"upload_images": _as_bool(conf.get("solve_ninja_upload_images"), default=True),
	}


def _doc_get(doc: Any, key: str, default: Any = None) -> Any:
	if isinstance(doc, dict) or hasattr(doc, "get"):
		return doc.get(key, default)
	return getattr(doc, key, default)


def is_event_eligible(doc: Any) -> bool:
	"""
	Return True only for Approved Adda, Solver Jam, or Solve Con events
	that were created or approved by an authenticated user.
	"""
	if not doc:
		return False
	approval_status = str(_doc_get(doc, "approval_status") or "").strip()
	event_type = str(_doc_get(doc, "type") or "").strip()
	if approval_status != "Approved" or event_type not in ELIGIBLE_EVENT_TYPES:
		return False
	owner = _doc_get(doc, "owner")
	modified_by = _doc_get(doc, "modified_by")
	if owner == "Guest" and modified_by in (None, "", "Guest"):
		return False
	return True


def _has_sync_fields() -> bool:
	try:
		if hasattr(frappe, "db") and frappe.db and hasattr(frappe.db, "has_column"):
			return bool(frappe.db.has_column(EVENT_DOCTYPE, "solve_ninja_event_id"))
	except Exception:
		pass
	try:
		meta = frappe.get_meta(EVENT_DOCTYPE)
		return bool(meta and meta.has_field("solve_ninja_event_id"))
	except Exception:
		return False


def _update_sync_fields(event_name: str, values: dict[str, Any]) -> None:
	if not event_name or not values or not _has_sync_fields():
		return
	frappe.db.set_value(EVENT_DOCTYPE, event_name, values, update_modified=False)


def _format_datetime_str(value: Any) -> str:
	if not value:
		return ""
	try:
		return get_datetime(value).replace(microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
	except Exception:
		return str(value).strip()[:19]


def _raw_cover_image(doc: Any) -> str:
	raw = str(_doc_get(doc, "cover_image") or _doc_get(doc, "image") or "").strip()
	if not raw or raw.lower() in ("none", "null", "undefined"):
		return DEFAULT_EVENT_IMAGE
	return raw


def _is_valid_http_url(url: str) -> bool:
	parsed = urlsplit(url)
	return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _find_public_copy_path(private_path: str) -> str | None:
	filename = private_path.split("/")[-1]
	if not filename:
		return None
	public_path = f"/files/{filename}"
	try:
		site_path = getattr(getattr(frappe, "local", None), "site_path", None)
		if site_path and os.path.exists(os.path.join(site_path, "public", "files", filename)):
			return public_path
		if hasattr(frappe, "db") and frappe.db and frappe.db.exists("File", {"file_url": public_path}):
			return public_path
	except Exception:
		pass
	return None


def _read_local_file_bytes(file_path: str) -> tuple[str, bytes]:
	"""Read bytes for a local Frappe /files/, /private/files/, or /assets/ path."""
	clean_path = file_path.split("?", 1)[0].split("#", 1)[0].strip()
	normalized = clean_path if clean_path.startswith("/") else f"/{clean_path}"
	filename = os.path.basename(normalized) or "cover_image.jpg"

	candidate_paths: list[str] = []
	site_path = getattr(getattr(frappe, "local", None), "site_path", None)
	if site_path:
		if normalized.startswith("/private/files/"):
			rel = normalized[len("/private/files/") :]
			candidate_paths.append(os.path.join(site_path, "private", "files", rel))
		elif normalized.startswith("/files/"):
			rel = normalized[len("/files/") :]
			candidate_paths.append(os.path.join(site_path, "public", "files", rel))

	if normalized.startswith("/assets/adda_space/"):
		try:
			rel = normalized[len("/assets/adda_space/") :]
			candidate_paths.append(frappe.get_app_path("adda_space", "public", rel))
		except Exception:
			pass

	if normalized.startswith("/assets/"):
		sites_path = getattr(getattr(frappe, "local", None), "sites_path", None)
		if sites_path:
			candidate_paths.append(os.path.join(sites_path, normalized.lstrip("/")))

	for disk_path in candidate_paths:
		if disk_path and os.path.isfile(disk_path):
			with open(disk_path, "rb") as handle:
				return filename, handle.read()

	if hasattr(frappe, "db") and frappe.db and frappe.db.exists("File", {"file_url": normalized}):
		file_name = frappe.db.get_value("File", {"file_url": normalized}, "name")
		file_doc = frappe.get_doc("File", file_name)
		content = file_doc.get_content()
		if isinstance(content, str):
			content = content.encode("utf-8")
		return file_doc.file_name or filename, content

	raise SolveNinjaSyncError(
		_("Cover image '{0}' could not be read on Adda Space for transfer.").format(file_path),
		retryable=False,
	)


def _normalize_uploaded_file_url(file_url: str, site_base_url: str) -> str:
	"""Return a relative /files/... path for uploaded Frappe files on Solve Ninja."""
	cleaned = str(file_url or "").strip()
	if not cleaned:
		return ""
	if cleaned.startswith(("http://", "https://")):
		base = str(site_base_url or "").strip().rstrip("/")
		if base:
			parsed_file = urlsplit(cleaned)
			parsed_base = urlsplit(base)
			if (
				parsed_file.scheme.lower() == parsed_base.scheme.lower()
				and parsed_file.netloc.lower() == parsed_base.netloc.lower()
				and parsed_file.path.startswith("/files/")
			):
				return parsed_file.path
		raise SolveNinjaSyncError(
			"Solve Ninja upload_file returned a file URL outside its public /files/ path.",
			retryable=False,
		)
	path = cleaned if cleaned.startswith("/") else f"/{cleaned}"
	if not path.startswith("/files/"):
		raise SolveNinjaSyncError(
			"Solve Ninja upload_file returned a file URL outside its public /files/ path.",
			retryable=False,
		)
	return path


def _upload_bytes_to_solve_ninja(
	filename: str,
	content: bytes,
	mime_type: str | None,
	event_name: str,
	config: dict[str, Any],
) -> str:
	"""Upload raw image bytes to Solve Ninja as a public file and return its relative path."""
	upload_url = config.get("upload_url")
	if not upload_url or not _is_valid_http_url(upload_url):
		raise SolveNinjaSyncError("Invalid Solve Ninja upload_file URL.", retryable=False)

	resolved_mime = mime_type or mimetypes.guess_type(filename)[0] or "application/octet-stream"
	headers = {
		"Authorization": f"token {config['token']}",
		"Accept": "application/json",
	}

	try:
		response = requests.post(
			upload_url,
			headers=headers,
			files={"file": (filename, content, resolved_mime)},
			data={"is_private": "0", "folder": "Home"},
			timeout=config["timeout"],
		)
	except requests.RequestException as exc:
		raise SolveNinjaSyncError(
			f"Failed uploading cover image for {event_name}: {exc}",
			retryable=True,
		) from exc

	if response.status_code >= 400:
		retryable = response.status_code in RETRYABLE_STATUS_CODES
		raise SolveNinjaSyncError(
			f"Solve Ninja upload_file returned HTTP {response.status_code}: {_extract_error_detail(response)}",
			retryable=retryable,
			status_code=response.status_code,
		)

	try:
		body = response.json()
	except ValueError as exc:
		raise SolveNinjaSyncError("Solve Ninja upload_file returned invalid JSON.", retryable=True) from exc

	msg = body.get("message") if isinstance(body, dict) else None
	file_url = ""
	if isinstance(msg, dict):
		file_url = str(msg.get("file_url") or "").strip()
	elif isinstance(body, dict):
		file_url = str(body.get("file_url") or "").strip()

	if not file_url:
		raise SolveNinjaSyncError(
			"Solve Ninja upload_file response did not include file_url.",
			retryable=False,
		)

	return _normalize_uploaded_file_url(file_url, config.get("site_base_url") or "")


def _download_remote_image_bytes(image_url: str, config: dict[str, Any]) -> tuple[str, bytes, str]:
	"""Download an external image URL so it can be uploaded directly to Solve Ninja."""
	if not _is_valid_http_url(image_url):
		raise SolveNinjaSyncError("Cover image URL must use HTTP or HTTPS.", retryable=False)
	try:
		response = requests.get(image_url, timeout=config["timeout"])
	except requests.RequestException as exc:
		raise SolveNinjaSyncError(
			f"Failed downloading cover image '{image_url}': {exc}",
			retryable=True,
		) from exc

	if response.status_code >= 400:
		retryable = response.status_code in RETRYABLE_STATUS_CODES or (
			response.status_code not in NON_RETRYABLE_STATUS_CODES and response.status_code >= 500
		)
		raise SolveNinjaSyncError(
			f"Downloading cover image '{image_url}' returned HTTP {response.status_code}.",
			retryable=retryable,
			status_code=response.status_code,
		)

	content = response.content or b""
	if not content:
		raise SolveNinjaSyncError(
			f"Downloaded cover image '{image_url}' was empty.",
			retryable=False,
		)

	raw_ct = response.headers.get("Content-Type") if hasattr(response, "headers") and response.headers else ""
	content_type = str(raw_ct or "").split(";", 1)[0].strip().lower()
	if content_type.startswith(("text/html", "application/json", "application/xml", "text/plain")):
		raise SolveNinjaSyncError(
			f"Cover image URL '{image_url}' returned non-image Content-Type '{content_type}'.",
			retryable=False,
		)

	parsed_path = unquote(urlsplit(image_url).path or "")
	filename = os.path.basename(parsed_path.rstrip("/")) or "cover_image"
	if "." not in filename:
		ext = mimetypes.guess_extension(content_type) if content_type else None
		if ext == ".jpe":
			ext = ".jpg"
		filename = f"{filename}{ext or '.jpg'}"

	mime_type = (
		content_type
		if content_type.startswith("image/")
		else (mimetypes.guess_type(filename)[0] or "application/octet-stream")
	)
	return filename, content, mime_type


def _upload_image_to_solve_ninja(file_path: str, event_name: str, config: dict[str, Any]) -> str:
	"""Upload a local cover image to Solve Ninja as a public file and return its relative path."""
	filename, content = _read_local_file_bytes(file_path)
	mime_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
	return _upload_bytes_to_solve_ninja(filename, content, mime_type, event_name, config)


def resolve_cover_image(doc: Any, config: dict[str, Any]) -> str:
	"""
	Resolve Adda Event.cover_image for Solve Ninja.
	- When upload_images is enabled (default), upload local or remote images via
	  Solve Ninja's /api/method/upload_file and return the relative /files/... path.
	- Private attachments (/private/files/...) always upload if no public copy exists.
	- When upload_images is disabled, return external URLs or resolve relative paths
	  against adda_space_base_url.
	"""
	event_name = str(_doc_get(doc, "name") or "")
	raw = _raw_cover_image(doc)
	if raw.startswith("//"):
		raw = f"https:{raw}"

	if raw.startswith(("http://", "https://")):
		if not config.get("upload_images"):
			return raw

		adda_base = str(config.get("adda_space_base_url") or "").strip().rstrip("/")
		parsed_raw = urlsplit(raw)
		if adda_base:
			parsed_base = urlsplit(adda_base)
			if (
				parsed_raw.scheme.lower() == parsed_base.scheme.lower()
				and parsed_raw.netloc.lower() == parsed_base.netloc.lower()
				and parsed_raw.path.startswith(("/files/", "/private/files/", "/assets/"))
			):
				try:
					return _upload_image_to_solve_ninja(parsed_raw.path, event_name, config)
				except SolveNinjaSyncError:
					pass

		filename, content, mime_type = _download_remote_image_bytes(raw, config)
		return _upload_bytes_to_solve_ninja(filename, content, mime_type, event_name, config)

	normalized = raw if raw.startswith("/") else f"/{raw}"
	if normalized.startswith("/private/files/"):
		public_copy = _find_public_copy_path(normalized)
		if public_copy:
			normalized = public_copy
		else:
			return _upload_image_to_solve_ninja(normalized, event_name, config)

	if config.get("upload_images"):
		return _upload_image_to_solve_ninja(normalized, event_name, config)

	base_url = str(config.get("adda_space_base_url") or "").strip().rstrip("/")
	if not base_url or not _is_valid_http_url(base_url):
		raise SolveNinjaSyncError(
			"Cannot resolve relative cover_image without a valid adda_space_base_url / site host_name.",
			retryable=False,
		)
	return f"{base_url}{normalized}"


def compute_event_hash(doc: Any, config: dict[str, Any]) -> str:
	"""Compute a deterministic hash of all synced Adda Event attributes without network calls."""
	snapshot = {
		"custom_adda_space_event_id": str(_doc_get(doc, "name") or ""),
		"title": str(_doc_get(doc, "title") or "").strip(),
		"type": str(_doc_get(doc, "type") or "").strip(),
		"description": str(_doc_get(doc, "description") or "").strip(),
		"start_date_time": _format_datetime_str(_doc_get(doc, "start_date_time")),
		"end_date_time": _format_datetime_str(_doc_get(doc, "end_date_time")),
		"city": str(_doc_get(doc, "city") or "").strip(),
		"people_expected": int(_doc_get(doc, "people_expected") or 0),
		"cover_image": _raw_cover_image(doc),
		"adda_space_base_url": str(config.get("adda_space_base_url") or ""),
		"upload_images": bool(config.get("upload_images")),
		"relative_uploaded_image_path": bool(config.get("upload_images")),
	}
	encoded = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
	return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def build_sync_payload(doc: Any, cover_image_url: str) -> dict[str, Any]:
	"""Build the exact payload expected by Solve Ninja's /api/method/adda_space_sync_event."""
	return {
		"custom_adda_space_event_id": str(_doc_get(doc, "name") or ""),
		"title": str(_doc_get(doc, "title") or "").strip(),
		"type": str(_doc_get(doc, "type") or "").strip(),
		"description": str(_doc_get(doc, "description") or "").strip(),
		"start_date_time": _format_datetime_str(_doc_get(doc, "start_date_time")),
		"end_date_time": _format_datetime_str(_doc_get(doc, "end_date_time")),
		"city": str(_doc_get(doc, "city") or "").strip(),
		"people_expected": int(_doc_get(doc, "people_expected") or 0),
		"cover_image": cover_image_url,
	}


def _extract_error_detail(response: requests.Response) -> str:
	try:
		data = response.json()
	except ValueError:
		return (response.text or "").strip()[:300]

	if isinstance(data, dict):
		for key in ("exception", "exc", "_server_messages", "error", "message"):
			val = data.get(key)
			if isinstance(val, dict):
				val = val.get("error") or val.get("message") or json.dumps(val)
			if val:
				return str(val).strip()[:300]
	return str(data).strip()[:300]


def _extract_remote_event_id(body: Any, expected_event_id: str | None = None) -> str:
	if not isinstance(body, dict):
		raise SolveNinjaSyncError(
			"Solve Ninja sync returned unexpected non-object JSON response.",
			retryable=False,
		)

	msg = body.get("message")
	if not isinstance(msg, dict):
		raise SolveNinjaSyncError(
			"Solve Ninja sync response missing 'message' object.",
			retryable=False,
		)

	if msg.get("success") is False:
		err = msg.get("error") or msg.get("message") or "Destination rejected event sync."
		raise SolveNinjaSyncError(str(err), retryable=False)

	status = str(msg.get("status") or "").strip().lower()
	if status != "success":
		err = (
			msg.get("error")
			or msg.get("message")
			or f"Solve Ninja sync returned unsuccessful status '{msg.get('status') or 'missing'}'."
		)
		raise SolveNinjaSyncError(str(err), retryable=False)

	if expected_event_id:
		returned_external_id = str(msg.get("adda_space_event_id") or "").strip()
		if returned_external_id != str(expected_event_id).strip():
			raise SolveNinjaSyncError(
				f"Solve Ninja response adda_space_event_id '{returned_external_id}' did not match '{expected_event_id}'.",
				retryable=False,
			)

	remote_id = ""
	for key in ("solve_event_name", "name", "solve_event", "event", "id", "docname"):
		if msg.get(key):
			remote_id = str(msg[key]).strip()
			break

	if not remote_id:
		for nested_key in ("doc", "data"):
			nested = msg.get(nested_key)
			if isinstance(nested, dict):
				for key in ("solve_event_name", "name"):
					if nested.get(key):
						remote_id = str(nested[key]).strip()
						break
			if remote_id:
				break

	if not remote_id:
		raise SolveNinjaSyncError(
			"Solve Ninja sync succeeded but response did not contain remote Solve Event name.",
			retryable=False,
		)
	return remote_id


def _post_sync_payload(payload: dict[str, Any], config: dict[str, Any]) -> str:
	sync_url = config.get("sync_url") or ""
	if not _is_valid_http_url(sync_url):
		raise SolveNinjaSyncError("Invalid Solve Ninja sync URL.", retryable=False)

	headers = {
		"Authorization": f"token {config['token']}",
		"Content-Type": "application/json",
		"Accept": "application/json",
	}

	try:
		response = requests.post(
			sync_url,
			headers=headers,
			json=payload,
			timeout=config["timeout"],
		)
	except requests.RequestException as exc:
		raise SolveNinjaSyncError(f"Network error calling Solve Ninja: {exc}", retryable=True) from exc

	if response.status_code >= 400:
		retryable = response.status_code in RETRYABLE_STATUS_CODES or (
			response.status_code not in NON_RETRYABLE_STATUS_CODES and response.status_code >= 500
		)
		raise SolveNinjaSyncError(
			f"Solve Ninja sync returned HTTP {response.status_code}: {_extract_error_detail(response)}",
			retryable=retryable,
			status_code=response.status_code,
		)

	try:
		body = response.json()
	except ValueError as exc:
		raise SolveNinjaSyncError("Solve Ninja sync returned invalid JSON.", retryable=True) from exc

	expected_event_id = str(payload.get("custom_adda_space_event_id") or "").strip() or None
	return _extract_remote_event_id(body, expected_event_id=expected_event_id)


def _sanitize_error_message(message: str, config: dict[str, Any] | None = None) -> str:
	text = str(message or "Unknown sync error")
	if config and config.get("token"):
		text = text.replace(config["token"], "[REDACTED]")
		if ":" in config["token"]:
			key, secret = config["token"].split(":", 1)
			if key:
				text = text.replace(key, "[REDACTED]")
			if secret:
				text = text.replace(secret, "[REDACTED]")
	return text[:1000]


def _log_sync_error(event_name: str, message: str, config: dict[str, Any] | None = None) -> str:
	safe_message = _sanitize_error_message(message, config)
	try:
		frappe.log_error(
			title=f"Solve Ninja Sync Error: {event_name}",
			message=safe_message,
		)
	except Exception:
		pass
	return safe_message


def _get_queued_job_status(job_id: str) -> str | None:
	try:
		from frappe.utils.background_jobs import get_job

		job = get_job(job_id)
		if job is not None:
			return job.get_status(refresh=True)
	except Exception:
		pass
	return None


def _enqueue_sync_job(event_name: str, status: str | None = None) -> bool:
	"""Enqueue background sync after DB commit, avoiding duplicate queued jobs."""
	base_job_id = f"solve_ninja_sync:{event_name}"
	if status is None:
		status = _get_queued_job_status(base_job_id)
	if status == "queued":
		return False

	enqueue_kwargs: dict[str, Any] = {
		"queue": "short",
		"enqueue_after_commit": True,
		"event_name": event_name,
	}
	if status == "started":
		# A prior job is already executing on an older snapshot; queue a follow-up run.
		enqueue_kwargs["job_id"] = f"{base_job_id}:{frappe.generate_hash(length=6)}"
	else:
		enqueue_kwargs["job_id"] = base_job_id
		enqueue_kwargs["deduplicate"] = True

	frappe.enqueue("adda_space.integrations.solve_ninja.sync_event", **enqueue_kwargs)
	return True


@contextmanager
def _event_sync_lock(event_name: str):
	lock = None
	try:
		cache = getattr(frappe, "cache", None)
		if cache and hasattr(cache, "lock"):
			lock = cache.lock(f"solve_ninja_sync_lock:{event_name}", timeout=60)
	except Exception:
		lock = None

	if lock is not None:
		with lock:
			yield
	else:
		yield


def handle_event_update(doc: Any, method: str | None = None) -> None:
	"""
	Adda Event on_update hook.
	Covers insert, Desk save, AddaEvent.approve(), submit(), AddaEventRequest.approve(),
	and create_adda_event() without blocking saves or duplicating jobs on insert.
	"""
	flags = getattr(frappe, "flags", None)
	if flags and any(
		getattr(flags, flag, False)
		for flag in ("in_import", "in_migrate", "in_patch", "in_install", "skip_solve_ninja_sync")
	):
		return

	if not doc or not doc.get("name"):
		return

	config = get_solve_ninja_config()
	if not config["enabled"]:
		return

	if not is_event_eligible(doc):
		if doc.get("solve_ninja_event_id") and str(doc.get("approval_status") or "").strip() == "Rejected":
			_update_sync_fields(
				doc.name,
				{
					"solve_ninja_sync_status": "Failed",
					"solve_ninja_sync_error": "Event was rejected locally; remote Solve Event unpublish requires Solve Ninja endpoint support.",
					"solve_ninja_retry_count": config["max_retries"],
				},
			)
		elif str(doc.get("type") or "").strip().lower() == "custom event" and not doc.get("solve_ninja_event_id"):
			if doc.get("solve_ninja_sync_status") != "Skipped":
				_update_sync_fields(doc.name, {"solve_ninja_sync_status": "Skipped"})
		return

	payload_hash = compute_event_hash(doc, config)
	if (
		doc.get("solve_ninja_sync_status") == "Synced"
		and doc.get("solve_ninja_event_id")
		and doc.get("solve_ninja_payload_hash") == payload_hash
	):
		return

	base_job_id = f"solve_ninja_sync:{doc.name}"
	job_status = _get_queued_job_status(base_job_id)
	if job_status == "queued":
		return

	if doc.get("solve_ninja_sync_status") != "Pending":
		_update_sync_fields(doc.name, {"solve_ninja_sync_status": "Pending"})

	try:
		_enqueue_sync_job(doc.name, status=job_status)
	except Exception as exc:
		safe_err = _log_sync_error(doc.name, f"Failed to enqueue Solve Ninja sync job: {exc}", config)
		_update_sync_fields(
			doc.name,
			{
				"solve_ninja_sync_status": "Failed",
				"solve_ninja_sync_error": safe_err,
			},
		)


def sync_event(event_name: str) -> dict[str, Any]:
	"""
	Background job to push an eligible Adda Event to Solve Ninja.
	Re-fetches latest DB record and re-checks eligibility before sending.
	"""
	config = get_solve_ninja_config()
	if not config["enabled"]:
		return {"status": "disabled", "event": event_name}

	with _event_sync_lock(event_name):
		if not frappe.db.exists(EVENT_DOCTYPE, event_name):
			return {"status": "missing", "event": event_name}

		doc = frappe.get_doc(EVENT_DOCTYPE, event_name)
		if not is_event_eligible(doc):
			# Note: Do not overwrite solve_ninja_event_id if a previously synced event was later rejected.
			if doc.get("solve_ninja_event_id") and str(doc.get("approval_status") or "").strip() == "Rejected":
				_update_sync_fields(
					doc.name,
					{
						"solve_ninja_sync_status": "Failed",
						"solve_ninja_sync_error": "Event was rejected locally; remote Solve Event unpublish requires Solve Ninja endpoint support.",
						"solve_ninja_retry_count": config["max_retries"],
					},
				)
			elif not doc.get("solve_ninja_event_id"):
				next_status = (
					"Skipped"
					if str(doc.get("type") or "").strip().lower() == "custom event"
					else "Not Synced"
				)
				_update_sync_fields(doc.name, {"solve_ninja_sync_status": next_status})
			return {"status": "ineligible", "event": event_name}

		payload_hash = compute_event_hash(doc, config)
		if (
			doc.get("solve_ninja_sync_status") == "Synced"
			and doc.get("solve_ninja_event_id")
			and doc.get("solve_ninja_payload_hash") == payload_hash
		):
			return {
				"status": "unchanged",
				"event": event_name,
				"solve_ninja_event_id": doc.get("solve_ninja_event_id"),
			}

		try:
			cover_image_url = resolve_cover_image(doc, config)
			payload = build_sync_payload(doc, cover_image_url)
			remote_event_id = _post_sync_payload(payload, config)
		except SolveNinjaSyncError as exc:
			safe_err = _log_sync_error(doc.name, str(exc), config)
			current_retries = int(doc.get("solve_ninja_retry_count") or 0)
			next_retries = (current_retries + 1) if exc.retryable else max(config["max_retries"], current_retries)
			_update_sync_fields(
				doc.name,
				{
					"solve_ninja_sync_status": "Failed",
					"solve_ninja_sync_error": safe_err,
					"solve_ninja_retry_count": next_retries,
				},
			)
			return {"status": "failed", "event": event_name, "error": safe_err, "retryable": exc.retryable}
		except Exception as exc:
			safe_err = _log_sync_error(doc.name, f"Unexpected Solve Ninja sync error: {exc}", config)
			current_retries = int(doc.get("solve_ninja_retry_count") or 0)
			_update_sync_fields(
				doc.name,
				{
					"solve_ninja_sync_status": "Failed",
					"solve_ninja_sync_error": safe_err,
					"solve_ninja_retry_count": current_retries + 1,
				},
			)
			return {"status": "failed", "event": event_name, "error": safe_err, "retryable": True}

		_update_sync_fields(
			doc.name,
			{
				"solve_ninja_event_id": remote_event_id,
				"solve_ninja_sync_status": "Synced",
				"solve_ninja_last_synced_at": now_datetime(),
				"solve_ninja_payload_hash": payload_hash,
				"solve_ninja_sync_error": None,
				"solve_ninja_retry_count": 0,
			},
		)
		return {"status": "synced", "event": event_name, "solve_ninja_event_id": remote_event_id}


def retry_failed_syncs() -> list[str]:
	"""Scheduled task to retry eligible Failed events within configured retry limits."""
	config = get_solve_ninja_config()
	if not config["enabled"] or not _has_sync_fields():
		return []

	if not frappe.db.table_exists(EVENT_DOCTYPE):
		return []

	failed_events = frappe.get_all(
		EVENT_DOCTYPE,
		filters={
			"approval_status": "Approved",
			"type": ["in", sorted(ELIGIBLE_EVENT_TYPES)],
			"solve_ninja_sync_status": "Failed",
			"solve_ninja_retry_count": ["<", config["max_retries"]],
		},
		pluck="name",
		order_by="modified asc",
		limit=50,
	)

	queued: list[str] = []
	for event_name in failed_events:
		try:
			if _enqueue_sync_job(event_name):
				_update_sync_fields(event_name, {"solve_ninja_sync_status": "Pending"})
				queued.append(event_name)
		except Exception as exc:
			_log_sync_error(event_name, f"Retry enqueue failed: {exc}", config)
	return queued
