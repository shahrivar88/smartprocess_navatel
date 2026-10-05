"""Recording paths must be relative and must come from a trusted Navatel record."""

STORAGE_PRIVATE_FILE = "فایل خصوصی (Private File)"
STORAGE_DO_NOT_STORE = "ذخیره نشود"


class RecordingPathRejected(Exception):
    pass


def assert_safe_recording_path(rec_path: str) -> str:
    if not isinstance(rec_path, str):
        raise RecordingPathRejected("recording path must be a string")
    raw = rec_path.strip()
    if not raw or raw.startswith(("/", "\\")) or "\\" in raw or "://" in raw or raw.startswith("//"):
        raise RecordingPathRejected("absolute paths and URLs are rejected")
    if ".." in raw.split("/") or "?" in raw or "#" in raw or "\x00" in raw:
        raise RecordingPathRejected("path traversal is rejected")
    parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise RecordingPathRejected("empty path segments are rejected")
    allowed = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/-")
    if any(char not in allowed for char in raw):
        raise RecordingPathRejected("recording path contains a character that is not allowed")
    return raw


def assert_trusted_recording_path(rec_path: str, trusted_paths: set[str]) -> str:
    safe = assert_safe_recording_path(rec_path)
    if safe not in trusted_paths:
        raise RecordingPathRejected("recording path is not an exact value from a trusted Navatel record")
    return safe


def store_private_recording(content: bytes, rec_path: str, call_log: str | None = None) -> str:
    """Save bytes already downloaded from a trusted path. Not called during tests."""
    import frappe

    settings = frappe.get_single("Navatel Settings")
    if not settings.recording_enabled or settings.recording_storage_mode != STORAGE_PRIVATE_FILE:
        frappe.throw("ذخیرهٔ فایل ضبط به‌صورت فایل خصوصی غیرفعال است", frappe.ValidationError)
    safe = assert_safe_recording_path(rec_path)
    payload = {
        "doctype": "File",
        "file_name": safe.replace("/", "_"),
        "content": content,
        "is_private": 1,
    }
    if call_log:
        payload["attached_to_doctype"] = "CRM Call Log"
        payload["attached_to_name"] = call_log
    file_doc = frappe.get_doc(payload).insert()
    return file_doc.file_url
