import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime

FINANCE_APPROVER_ROLES = frozenset({"Accountant", "Accounts Manager", "System Manager"})


class IPCFinancialAccountProfile(Document):
    """Company-level Finance-approved mapping of IPC settlement components to GL accounts."""

    def _previous(self):
        getter = getattr(self, "get_doc_before_save", None)
        if callable(getter):
            try:
                return getter()
            except Exception:
                return None
        return getattr(self, "_doc_before_save", None)

    def _require_finance(self, message: str) -> None:
        user = frappe.session.user
        if not set(frappe.get_roles(user)) & FINANCE_APPROVER_ROLES:
            frappe.throw(_(message), frappe.PermissionError)

    @staticmethod
    def _mapping_signature(rows) -> tuple:
        return tuple(
            sorted(
                (
                    (row.get("component_type") or "").strip(),
                    (row.get("account") or "").strip(),
                    (row.get("cost_center") or "").strip(),
                )
                for row in (rows or ())
            )
        )

    def validate(self):
        if not self.company:
            frappe.throw(_("Company is required."), frappe.ValidationError)
        company_currency = frappe.db.get_value("Company", self.company, "default_currency")
        if not company_currency:
            frappe.throw(_("Company {0} does not exist.").format(self.company), frappe.DoesNotExistError)

        previous = self._previous()
        if previous is not None:
            previous_company = (previous.get("company") or "").strip()
            if previous_company and previous_company != (self.company or "").strip():
                frappe.throw(
                    _("Company cannot be changed after the IPC Financial Account Profile is created."),
                    frappe.ValidationError,
                )
            previous_status = (previous.get("status") or "").strip()
            if previous_status == "Approved":
                # An approved mapping defines settlement posting; only Finance may edit or
                # retire it, even if another role has generic DocType write permission.
                self._require_finance("Only Finance can edit an approved IPC Financial Account Profile.")

        if self.company_currency and self.company_currency != company_currency:
            frappe.throw(
                _("Company Currency must match the company default currency {0}.").format(company_currency),
                frappe.ValidationError,
            )
        self.company_currency = company_currency

        seen = set()
        for row in self.accounts or ():
            component = (row.component_type or "").strip()
            if not component:
                frappe.throw(_("Every account mapping row requires a component type."))
            if component in seen:
                frappe.throw(
                    _("Component '{0}' is mapped more than once.").format(component),
                    frappe.ValidationError,
                )
            seen.add(component)
            if not row.account:
                frappe.throw(
                    _("Component '{0}' requires an account.").format(component),
                    frappe.ValidationError,
                )
            account = frappe.db.get_value(
                "Account",
                row.account,
                ["company", "account_currency", "is_group"],
                as_dict=True,
            )
            if not account:
                frappe.throw(_("Account {0} does not exist.").format(row.account), frappe.DoesNotExistError)
            if account.company != self.company:
                frappe.throw(
                    _("Account {0} belongs to company {1}.").format(row.account, account.company),
                    frappe.ValidationError,
                )
            if int(account.is_group or 0) == 1:
                frappe.throw(
                    _("Account {0} is a group account.").format(row.account),
                    frappe.ValidationError,
                )
            if account.account_currency and account.account_currency != self.company_currency:
                frappe.throw(
                    _("Account {0} currency does not match the company currency.").format(row.account),
                    frappe.ValidationError,
                )
            if (row.cost_center or "").strip():
                cost_center = frappe.db.get_value(
                    "Cost Center", row.cost_center, ["company", "is_group"], as_dict=True
                )
                if not cost_center:
                    frappe.throw(
                        _("Cost Center {0} does not exist.").format(row.cost_center),
                        frappe.DoesNotExistError,
                    )
                if (cost_center.get("company") or "") != self.company:
                    frappe.throw(
                        _("Cost Center {0} belongs to another company.").format(row.cost_center),
                        frappe.ValidationError,
                    )
                if int(cost_center.get("is_group") or 0) == 1:
                    frappe.throw(
                        _("Cost Center {0} is a group cost center.").format(row.cost_center),
                        frappe.ValidationError,
                    )

        if self.status == "Approved":
            self._require_finance("Only Finance can approve an IPC Financial Account Profile.")
            previous_approved = previous is not None and ((previous.get("status") or "") == "Approved")
            content_changed = not previous_approved or self._mapping_signature(
                self.accounts
            ) != self._mapping_signature(previous.get("accounts"))
            if content_changed or not (previous.get("approved_by") if previous else None):
                self.approved_by = frappe.session.user
                self.approved_on = now_datetime()
            else:
                # A notes-only edit keeps the original Finance approval signature.
                self.approved_by = previous.get("approved_by")
                self.approved_on = previous.get("approved_on")
        elif previous is not None and (previous.get("status") or "") == "Approved":
            # Retiring/reopening an approved mapping is a Finance action.
            self._require_finance("Only Finance can retire an approved IPC Financial Account Profile.")
            self.approved_by = None
            self.approved_on = None
        else:
            self.approved_by = None
            self.approved_on = None

    def get_mapping(self) -> dict:
        return {
            (row.component_type or "").strip(): row
            for row in (self.accounts or ())
            if (row.component_type or "").strip()
        }
