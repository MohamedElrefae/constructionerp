import json

import frappe
from frappe import _
from frappe.translate import (
    MERGED_TRANSLATION_KEY,
    USER_TRANSLATION_KEY,
    strip_html_tags,
)
from frappe.utils import cint


def _normalize_source_text(source: str) -> str:
    source = source or ""
    if not source:
        return ""
    if "\x00" in source:
        frappe.throw(_("source_text contains embedded NUL"))
    return source


def _get_runtime_translation_rows(language, source_text, context=""):
    """Return non-catalog rows for one effective Frappe translation key.

    Frappe resolves translations by ``(language, source_text, context)``; the
    source app is not part of that runtime key. Older patches may have created
    duplicates, so callers must choose a deterministic canonical row.
    """
    fields = ["name", "context", "creation", "modified"]
    has_catalog_field = frappe.db.has_column("Translation", "ct_is_catalog_entry")
    if has_catalog_field:
        fields.append("ct_is_catalog_entry")

    rows = frappe.get_all(
        "Translation",
        filters={"language": language, "source_text": source_text},
        fields=fields,
        order_by="modified desc, creation desc, name desc",
        limit_page_length=0,
    )
    return [
        row
        for row in rows
        if (row.context or "") == (context or "")
        and (not has_catalog_field or not cint(row.ct_is_catalog_entry))
    ]


def upsert_runtime_translation(
    source_text,
    translated_text,
    language="ar",
    context="",
    app=None,
    ignore_permissions=False,
):
    """Create or update the canonical DB row that overrides app catalogs.

    Delegates to the canonical translation_service for digest/origin handling.
    """
    from construction.translation_service import upsert_runtime_translation as _svc

    res = _svc(
        source_text,
        translated_text,
        language=language,
        context=context or "",
        app=app,
        origin="Site Override",
        ignore_permissions=ignore_permissions,
    )
    if isinstance(res, dict):
        return res.get("name")
    return res


def _get_catalog_translation_rows(language, source_text, context="", app=None):
    if not frappe.db.has_column("Translation", "ct_is_catalog_entry"):
        return []
    filters = {
        "language": language,
        "source_text": source_text,
        "ct_is_catalog_entry": 1,
    }
    if app:
        filters["ct_app"] = app
    return [
        row
        for row in frappe.get_all(
            "Translation",
            filters=filters,
            fields=["name", "context", "translated_text", "ct_review_status"],
            limit_page_length=0,
        )
        if (row.context or "") == (context or "")
    ]


def _update_catalog_review_value(language, source_text, translated_text, context="", app=None):
    """Show an approved value in catalog rows without changing the .po baseline."""
    rows = _get_catalog_translation_rows(language, source_text, context, app)
    for row in rows:
        if row.translated_text == translated_text and row.ct_review_status == "Approved":
            continue
        frappe.db.set_value(
            "Translation",
            row.name,
            {
                "translated_text": translated_text,
                "ct_review_status": "Approved",
            },
        )
    return len(rows)


@frappe.whitelist()
def update_translations_for_source_safe(source=None, translation_dict=None):
    """Safer replacement for frappe.translate.update_translations_for_source.

    - Never deletes existing records as a side effect.
    - Updates one row per language for the provided source text.
    - Creates missing language rows with empty context.
    """
    frappe.only_for("System Manager")
    source = _normalize_source_text(source)
    if not source or not translation_dict:
        return []

    if isinstance(translation_dict, str):
        translation_dict = json.loads(translation_dict)

    # Only keep non-empty language keys
    normalized = {}
    for lang, translated_text in (translation_dict or {}).items():
        lang = (lang or "").strip()
        if not lang:
            continue
        normalized[lang] = translated_text or ""

    if not normalized:
        return []

    updated = []
    for lang, translated_text in normalized.items():
        name = upsert_runtime_translation(source, translated_text, language=lang)
        if name:
            updated.append(name)

    return updated


MISSING_SOURCES_SQL = """
	select t.source_text
	from `tabTranslation` t
	where ifnull(t.source_text, '') != ''
	group by t.source_text
	having sum(case when t.language='ar' then 1 else 0 end)=0
	order by t.source_text
	limit %(limit)s
"""


@frappe.whitelist()
def seed_missing_arabic_translations(limit=500):
    """Report source texts missing Arabic entries — WITHOUT creating rows.

    Creating rows with ``translated_text = source_text`` (English) produced junk
    translations that masked real ones. This is now report-only; a safer import
    path (reviewed, insert-only) lives in ``construction.insert_translations``.
    """
    frappe.only_for("System Manager")
    limit = max(1, min(cint(limit) or 500, 5000))
    rows = frappe.db.sql(MISSING_SOURCES_SQL, {"limit": limit}, as_dict=True)
    return {"created": 0, "checked": len(rows), "missing": [r["source_text"] for r in rows]}


@frappe.whitelist()
def get_missing_arabic_translation_sources(limit=1000):
    """Return source texts (not row names) that have no Arabic entry at all."""
    frappe.only_for("System Manager")
    limit = max(1, min(cint(limit) or 1000, 5000))
    rows = frappe.db.sql(MISSING_SOURCES_SQL, {"limit": limit}, as_dict=True)
    return [r["source_text"] for r in rows]


@frappe.whitelist()
def get_placeholder_arabic_translation_sources(limit=1000):
    """Return source texts whose Arabic value still equals the English source (placeholder junk)."""
    frappe.only_for("System Manager")
    limit = max(1, min(cint(limit) or 1000, 5000))
    rows = frappe.db.sql(
        """
		select distinct source_text
		from `tabTranslation`
		where language='ar'
		  and ifnull(source_text,'') != ''
		  and ifnull(translated_text,'') = ifnull(source_text,'')
		order by source_text
		limit %(limit)s
		""",
        {"limit": limit},
        as_dict=True,
    )
    return [r["source_text"] for r in rows]


@frappe.whitelist()
def normalize_translation_keys():
    """Trim source_text whitespace and normalize common Arabic translation mistakes."""
    frappe.only_for("System Manager")
    updated = 0
    for row in frappe.get_all(
        "Translation",
        fields=["name", "language", "source_text", "translated_text", "context"],
        filters={"source_text": ("is", "set")},
    ):
        source = row.source_text or ""
        trimmed = source.strip()
        if trimmed and trimmed != source:
            frappe.db.set_value("Translation", row.name, "source_text", trimmed, update_modified=False)
            updated += 1

    # Repair known BOQ Item Stage Arabic record if it was saved with wrong language/source
    candidates = frappe.get_all(
        "Translation",
        fields=["name", "language", "source_text", "translated_text"],
        filters={"source_text": ("like", "%BOQ Item Stage%")},
    )
    for row in candidates:
        if "BOQ Item Stage" not in (row.source_text or ""):
            continue
        if row.translated_text and row.translated_text.strip() and row.language != "ar":
            frappe.db.set_value("Translation", row.name, "language", "ar", update_modified=False)
            frappe.db.set_value(
                "Translation", row.name, "source_text", "BOQ Item Stage", update_modified=False
            )
            updated += 1

    return {"updated": updated}


def _load_glossary():
    path = frappe.get_app_path("construction", "data", "glossary", "egyptian_construction_glossary.json")
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    glossary = {}
    for term in data.get("terms", []):
        if term.get("en") and term.get("ar"):
            glossary[term["en"].strip()] = term["ar"].strip()
    return glossary


@frappe.whitelist()
def apply_glossary_corrections(dry_run=True):
    """Apply the canonical Egyptian glossary as effective runtime translations."""
    frappe.only_for("System Manager")
    dry_run = bool(dry_run)
    glossary = _load_glossary()
    if not glossary:
        return {"checked": 0, "updated": 0, "created": 0, "preview": []}

    from frappe.translate import get_all_translations

    preview = []
    updated = created = 0
    effective = get_all_translations("ar")
    for source_text, canonical in glossary.items():
        current = effective.get(source_text, "")
        catalog_rows = _get_catalog_translation_rows("ar", source_text)
        catalog_needs_update = any(
            row.translated_text != canonical or row.ct_review_status != "Approved" for row in catalog_rows
        )
        if current == canonical and not catalog_needs_update:
            continue
        runtime_rows = _get_runtime_translation_rows("ar", source_text)
        preview.append(
            {
                "name": runtime_rows[0].name if runtime_rows else None,
                "source_text": source_text,
                "context": "",
                "before": current,
                "after": canonical,
                "action": "update" if runtime_rows else "create",
            }
        )
        if not dry_run:
            upsert_runtime_translation(
                source_text,
                canonical,
                language="ar",
                ignore_permissions=True,
            )
            _update_catalog_review_value("ar", source_text, canonical)
            if runtime_rows:
                updated += 1
            else:
                created += 1

    return {"checked": len(glossary), "updated": updated, "created": created, "preview": preview}


REVIEW_QUEUE_COLUMNS = ["app", "source_text", "suggested_ar", "status"]
APPROVED_STATUSES = {"approved", "ok", "correct", "done", ""}


def _read_review_queue(path=None):
    import csv

    path = path or frappe.get_app_path("construction", "data", "translations", "review_queue.csv")
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        return [row for row in reader if (row.get("suggested_ar") or "").strip()]


@frappe.whitelist()
def import_review_queue(dry_run=True, enable_status_gate=False):
    """Apply rows from the packaged review queue into the DB as Arabic translations."""
    frappe.only_for("System Manager")
    dry_run = bool(dry_run)
    enable_status_gate = bool(enable_status_gate)
    rows = _read_review_queue()
    total = len(rows)

    preview = []
    created = updated = skipped = 0
    for row in rows:
        source = (row.get("source_text") or "").strip()
        value = (row.get("suggested_ar") or "").strip()
        if not source or not value:
            skipped += 1
            continue
        if (
            enable_status_gate
            and (row.get("status") or "unreviewed").strip().lower() not in APPROVED_STATUSES
        ):
            skipped += 1
            continue

        runtime_rows = _get_runtime_translation_rows("ar", source)
        existing = runtime_rows[0].name if runtime_rows else None
        current = frappe.db.get_value("Translation", existing, "translated_text") if existing else ""
        app = (row.get("app") or "").strip() or None
        catalog_rows = _get_catalog_translation_rows("ar", source, app=app)
        catalog_needs_update = any(
            catalog_row.translated_text != value or catalog_row.ct_review_status != "Approved"
            for catalog_row in catalog_rows
        )
        if current == value and not catalog_needs_update:
            skipped += 1
            continue

        if existing:
            preview.append({"source_text": source, "before": current, "after": value, "action": "update"})
            if not dry_run:
                if current != value:
                    upsert_runtime_translation(
                        source,
                        value,
                        language="ar",
                        app=app,
                        ignore_permissions=True,
                    )
                _update_catalog_review_value("ar", source, value, app=app)
                updated += 1
        else:
            preview.append({"source_text": source, "before": "", "after": value, "action": "create"})
            if not dry_run:
                upsert_runtime_translation(
                    source,
                    value,
                    language="ar",
                    app=app,
                    ignore_permissions=True,
                )
                _update_catalog_review_value("ar", source, value, app=app)
                created += 1

    return {"total": total, "created": created, "updated": updated, "skipped": skipped, "preview": preview}


# ─────────────────────────────────────────────────────────────────────────
# Translation Catalog Workbench
#
# Mirrors every msgid from the installed apps' Arabic .po files into
# ``tabTranslation`` so translators can edit any UI string from the standard
# list. Catalog rows are excluded from the runtime cache by the monkey-patch
# in ``construction.__init__``; only existing runtime translations affect the UI.
# ─────────────────────────────────────────────────────────────────────────

from pathlib import Path

from babel.messages.pofile import read_po

CATALOG_APPS = ["frappe", "erpnext", "construction"]


def _ensure_catalog_fields():
    """Create custom fields lazily (safe to call from API/patch)."""
    from construction.setup.translation_catalog_fields import ensure_custom_fields

    ensure_custom_fields()


_REQUIRED_CATALOG_FIELDS = (
    "ct_is_catalog_entry",
    "ct_app",
    "ct_po_translation",
    "ct_review_status",
    "ct_catalog_synced_at",
)


def _require_catalog_fields():
    """Check catalog schema without performing DDL in a catalog transaction.

    Operators can install missing fields through the normal setup/migration
    path; these POST endpoints must not create schema as a side effect.
    """
    missing = [
        fieldname
        for fieldname in _REQUIRED_CATALOG_FIELDS
        if not frappe.db.has_column("Translation", fieldname)
    ]
    if missing:
        frappe.throw(_("catalog fields not present"))


def _clear_catalog_caches_after_commit():
    """Best-effort cache invalidation after the catalog DB commit succeeds."""

    def _log_failure(description):
        try:
            frappe.logger("translation_tools").exception(
                "Committed translation catalog, but %s failed", description
            )
        except Exception:
            # The database is already committed. Logging must not turn this
            # best-effort callback into a failed HTTP response either.
            pass

    operations = (
        (
            "translation catalog cache-key invalidation",
            lambda: frappe.cache.delete_value(
                keys=["bootinfo", USER_TRANSLATION_KEY, MERGED_TRANSLATION_KEY]
            ),
        ),
        ("translation catalog cache clearing", frappe.clear_cache),
    )
    for description, operation in operations:
        try:
            operation()
        except Exception:
            _log_failure(description)


def _po_path_for_app(app):
    return Path(frappe.get_app_path(app)) / "locale" / "ar.po"


@frappe.whitelist()
def get_translation_catalog_stats():
    """Return counts of catalog vs existing runtime Arabic Translation rows."""
    frappe.only_for("System Manager")
    _ensure_catalog_fields()
    return {
        "total_ar": frappe.db.count("Translation", {"language": "ar"}),
        "catalog_entries": frappe.db.count("Translation", {"language": "ar", "ct_is_catalog_entry": 1}),
        "existing_runtime_translations": frappe.db.count(
            "Translation", {"language": "ar", "ct_is_catalog_entry": 0}
        ),
        "missing_arabic": frappe.db.count(
            "Translation",
            {
                "language": "ar",
                "ct_is_catalog_entry": 1,
                "ct_po_translation": ["in", ["", None]],
            },
        ),
    }


@frappe.whitelist(methods=["POST"])
def sync_translation_catalog(apps=None, dry_run=True, batch_size=1000):
    """Seed/update Translation rows from each app's Arabic .po catalog.

    - Creates a row for every msgid that does not yet exist.
    - Updates ``ct_po_translation`` when the .po file changes.
    - Never overwrites an existing runtime translation's ``translated_text``.
    - Catalog rows are excluded from the runtime translation cache.

    New catalog rows are bulk-inserted for performance (tens of thousands of
    msgids can be synced in seconds rather than minutes).
    """
    frappe.only_for("System Manager")
    _require_catalog_fields()

    apps = apps or CATALOG_APPS
    if isinstance(apps, str):
        apps = frappe.parse_json(apps)

    dry_run = bool(dry_run)
    batch_size = cint(batch_size) or 1000

    # Build an index of existing catalog rows.
    existing_catalog = {}
    for row in frappe.get_all(
        "Translation",
        filters={"language": "ar", "ct_is_catalog_entry": 1},
        fields=["name", "source_text", "context", "ct_app"],
        limit_page_length=0,
    ):
        key = (row.source_text, row.context or "", row.ct_app or "")
        existing_catalog[key] = row.name

    created = updated = 0
    synced_at = frappe.utils.now()
    pending_inserts = []

    has_digest = frappe.db.has_column("Translation", "ct_key_digest")
    has_norm = frappe.db.has_column("Translation", "ct_search_normalized")
    has_origin = frappe.db.has_column("Translation", "ct_origin")
    fields = [
        "name",
        "language",
        "source_text",
        "translated_text",
        "context",
        "owner",
        "creation",
        "modified",
        "modified_by",
        "docstatus",
        "idx",
        "ct_is_catalog_entry",
        "ct_app",
        "ct_po_translation",
        "ct_review_status",
        "ct_catalog_synced_at",
    ]
    if has_digest:
        fields.append("ct_key_digest")
    if has_norm:
        fields.append("ct_search_normalized")
    if has_origin:
        fields.append("ct_origin")

    def _flush_inserts():
        if not pending_inserts:
            return
        frappe.db.bulk_insert(
            "Translation",
            fields,
            pending_inserts,
            chunk_size=batch_size,
        )
        pending_inserts.clear()

    for app in apps:
        po_path = _po_path_for_app(app)
        if not po_path.exists():
            continue

        with po_path.open("rb") as handle:
            catalog = read_po(handle, locale="ar")

        for message in catalog:
            if not message.id:
                continue

            source_text = message.id
            context = message.context or ""
            po_translation = message.string or ""
            key = (source_text, context, app)

            if key in existing_catalog:
                name = existing_catalog[key]
                current_po = frappe.db.get_value("Translation", name, "ct_po_translation")
                if current_po != po_translation:
                    if not dry_run:
                        upd = {
                            "ct_po_translation": po_translation,
                            "ct_catalog_synced_at": synced_at,
                            "ct_review_status": "Approved" if po_translation else "Pending",
                        }
                        if has_digest:
                            import hashlib
                            import json as _json

                            payload = ["ar", source_text, context or "", app or "", "catalog"]
                            raw = _json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                            upd["ct_key_digest"] = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                        if has_norm:
                            upd["ct_search_normalized"] = strip_html_tags(source_text or "").strip()
                        frappe.db.set_value("Translation", name, upd, update_modified=False)
                    updated += 1
            else:
                if not dry_run:
                    import hashlib
                    import json as _json

                    digest_val = ""
                    norm_val = ""
                    if has_digest:
                        payload = ["ar", source_text, context or "", app or "", "catalog"]
                        raw = _json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
                        digest_val = hashlib.sha256(raw.encode("utf-8")).hexdigest()
                    if has_norm:
                        norm_val = strip_html_tags(source_text or "").strip()
                    row_tuple = (
                        frappe.generate_hash(length=10),
                        "ar",
                        source_text,
                        po_translation,
                        context,
                        frappe.session.user,
                        synced_at,
                        synced_at,
                        frappe.session.user,
                        0,
                        0,
                        1,
                        app,
                        po_translation,
                        "Approved" if po_translation else "Pending",
                        synced_at,
                    )
                    if has_digest:
                        row_tuple += (digest_val,)
                    if has_norm:
                        row_tuple += (norm_val,)
                    if has_origin:
                        row_tuple += ("",)
                    pending_inserts.append(row_tuple)
                created += 1

            if len(pending_inserts) >= batch_size and not dry_run:
                _flush_inserts()

    if not dry_run:
        _flush_inserts()
        if created or updated:
            frappe.db.after_commit.add(_clear_catalog_caches_after_commit)

    return {
        "apps": apps,
        "created": created,
        "updated": updated,
        "dry_run": dry_run,
    }


@frappe.whitelist(methods=["POST"])
def reset_catalog_overrides(apps=None, dry_run=True):
    """Remove catalog rows that no longer exist in the .po files (cleanup).

    Use this sparingly; it is mainly for removing strings that were deleted
    from upstream catalogs.
    """
    frappe.only_for("System Manager")
    _require_catalog_fields()

    apps = apps or CATALOG_APPS
    if isinstance(apps, str):
        apps = frappe.parse_json(apps)

    dry_run = bool(dry_run)

    # Collect all current catalog keys from .po files.
    valid_keys = set()
    for app in apps:
        po_path = _po_path_for_app(app)
        if not po_path.exists():
            continue
        with po_path.open("rb") as handle:
            catalog = read_po(handle, locale="ar")
        for message in catalog:
            if message.id:
                valid_keys.add((message.id, message.context or "", app))

    to_delete = []
    for row in frappe.get_all(
        "Translation",
        filters={
            "language": "ar",
            "ct_is_catalog_entry": 1,
            "ct_app": ["in", apps],
        },
        fields=["name", "source_text", "context", "ct_app"],
        limit_page_length=0,
    ):
        key = (row.source_text, row.context or "", row.ct_app or "")
        if key not in valid_keys:
            to_delete.append(row.name)

    if not dry_run:
        for name in to_delete:
            frappe.db.delete("Translation", name)
        if to_delete:
            frappe.db.after_commit.add(_clear_catalog_caches_after_commit)

    return {"deleted": len(to_delete), "dry_run": dry_run}


@frappe.whitelist()
def search_arabic_translations(search_text, limit=100):
    """Search both source_text and translated_text for the given string."""
    frappe.only_for("System Manager")
    if not search_text:
        return []

    limit = max(1, min(cint(limit) or 100, 1000))
    like = f"%{search_text}%"

    rows = frappe.db.sql(
        """
        SELECT name, source_text, translated_text, context, ct_app, ct_is_catalog_entry
        FROM `tabTranslation`
        WHERE language = 'ar'
          AND (
              source_text LIKE %(search)s
              OR translated_text LIKE %(search)s
          )
        ORDER BY ct_is_catalog_entry ASC, modified DESC
        LIMIT %(limit)s
        """,
        {"search": like, "limit": limit},
        as_dict=True,
    )
    return rows
