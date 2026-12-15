from __future__ import annotations

from datetime import datetime, timezone

import frappe
from frappe.model.document import Document


class MandateAuditEvent(Document):
    def validate(self):
        # Append-only history: no confidential values ever enter this store.
        # Event time is server UTC, independent of the site timezone.
        self.event_time = self.event_time or datetime.now(timezone.utc).replace(tzinfo=None)
