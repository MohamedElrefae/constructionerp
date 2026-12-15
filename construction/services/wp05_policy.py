"""WP05 role/field/file projection policy (pure, offline-testable).

Sources: WP02 specialist evidence pack sections 7 (role-by-field matrix and
8-field GM summary), 8 (file classification/attachment rights) and the
approved WP02 role templates/expected matrix.  The 684 approved expected
matrix outcomes are preserved unchanged; WP05 adds restricted server
projections as a separate delivery contract for the same nine identities.

Nothing in this module grants native source access.  It answers:
  * which fields a persona may receive from a restricted projection;
  * which native document fields are stripped for every mandate user;
  * which file classifications may be previewed/downloaded/uploaded;
  * the exact 8-field GM summary contract.
"""

from __future__ import annotations

GENERIC_DENIAL_EN = "This record or action is unavailable."
GENERIC_DENIAL_AR = "هذا السجل أو الإجراء غير متاح."

# Native BOQ totals/rates and measurement reference rates are NEVER delivered
# through native document/list serialization to the nine mandate users;
# role-approved rate values are delivered only through the checked rate
# projection API.
NATIVE_STRIP_FIELDS = {
    "BOQ Header": frozenset(
        {
            "total_contract_value",
            "total_estimated_value",
            "total_budgeted_cost",
            "total_revised_budget_cost",
            "total_revised_value",
            "total_certified_value",
            "rate_change_threshold_pct",
        }
    ),
    "BOQ Item": frozenset(
        {
            "contract_unit_price",
            "est_unit_cost",
            "est_unit_price",
            "current_revised_unit_price",
            "current_revised_value",
            "line_total",
            "calculated_sell_price",
            "est_line_total",
            "overhead_pct",
            "profit_pct",
            "overhead_amount",
            "profit_amount",
            "tender_tax_pct",
            "tender_tax_amount",
            "current_rate_bands_json",
            "half_rate",
            "manual_cost_snapshot",
            "active_cost_analysis",
            "cost_basis",
        }
    ),
    "Progress Measurement Line": frozenset(
        {
            "reference_rate",
            "reference_rate_is_explicit",
            "percent_retention",
        }
    ),
    "BOQ Item Stage": frozenset(
        {
            "reference_rate",
            "reference_rate_is_explicit",
            "node_net_value_b",
        }
    ),
    "IPC Measurement Snapshot": frozenset(
        {
            "reference_rate",
            "reference_rate_is_explicit",
            "node_net_value_b",
        }
    ),
    "IPC Calculation Item": frozenset(
        {
            "applicable_rate",
            "contractual_total_value",
            "value_at_contract_rate",
            "value_requiring_commercial_decision",
            "rate_basis_snapshot",
            "rate_bands_snapshot",
            "gross_certified_value",
            "net_value_after_deduction",
            "system_calculated_value",
            "submitted_value",
            "owner_certified_value",
            "approved_value",
            "period_approved_value",
            "prior_approved_cum_value",
            "rate_mix_signal",
        }
    ),
}

# Doctypes whose native source route is always denied to mandate users; their
# allowed fields are served only by the restricted projection API.
PROJECTION_ONLY_NATIVE_DOCTYPES = frozenset(
    {
        "Journal Entry",
        "Sales Invoice",
        "Payment Entry",
        "Contract Held-Fund Pool",
        "Contract Held-Fund Release",
    }
)

# Minimal native response for a projection-only document if a downstream
# route bypasses the permission hook: metadata only, never financial values.
PROJECTION_ONLY_NATIVE_ALLOW = frozenset(
    {
        "name",
        "doctype",
        "company",
        "project",
        "posting_date",
        "docstatus",
        "status",
        "currency",
        "voucher_type",
        "customer",
        "supplier",
    }
)

# Role templates that may receive native operational source detail.
NATIVE_DETAIL_TEMPLATES = frozenset(
    {
        "site-engineer",
        "qs-reviewer",
        "project-manager",
        "contracts-manager",
        "purchase-officer-preparer",
    }
)

_RATE_CONTRACT_FIELDS = frozenset(
    {
        "contract_unit_price",
        "current_revised_unit_price",
        "line_total",
        "current_revised_value",
        "contractual_total_value",
    }
)
_RATE_ALL_FIELDS = _RATE_CONTRACT_FIELDS | frozenset(
    {
        "total_contract_value",
        "total_estimated_value",
        "total_revised_value",
        "total_certified_value",
        "est_unit_price",
        "est_unit_cost",
        "calculated_sell_price",
        "current_rate_bands_json",
    }
)
_COST_FIELDS = frozenset(
    {
        "total_budgeted_cost",
        "total_revised_budget_cost",
        "est_unit_cost",
        "overhead_pct",
        "profit_pct",
        "overhead_amount",
        "profit_amount",
        "manual_cost_snapshot",
        "active_cost_analysis",
    }
)

# Restricted rate projection field contract per template.
RATE_PROJECTION_FIELDS = {
    "site-engineer": frozenset(),
    "qs-reviewer": frozenset({"contract_unit_price"}),
    "qs-observer": frozenset(),
    "project-manager": frozenset({"contract_unit_price", "line_total"}),
    "contracts-manager": _RATE_ALL_FIELDS | _COST_FIELDS,
    "project-accountant-preparer": frozenset({"contract_unit_price", "line_total"}),
    "finance-checker": _RATE_ALL_FIELDS | _COST_FIELDS,
    "purchase-officer-preparer": frozenset(),
    "storekeeper": frozenset(),
    "owner-gm-oversight": frozenset(),
}

# Certificate projection templates and allowed financial grain.
CERTIFICATE_PROJECTION_TEMPLATES = frozenset(
    {
        "qs-reviewer",
        "qs-observer",
        "project-manager",
        "contracts-manager",
        "project-accountant-preparer",
        "finance-checker",
    }
)

CERT_CORE_FIELDS = (
    "name",
    "certificate_number",
    "project",
    "company",
    "currency",
    "status",
    "invoicing_status",
    "ipc_period_start",
    "ipc_period_end",
    "cutoff_date",
    "sequence_no",
    "is_opening_baseline",
    "contract_reference",
)
CERT_FINANCIAL_FIELDS = (
    "cumulative_gross_before_deductions",
    "cumulative_progress_deductions",
    "cumulative_net_certified_work",
    "prior_cumulative_net_certified_work",
    "period_net_certified_work",
    "system_calculated_net_payable",
    "submitted_net_payable",
    "owner_certified_net_payable",
    "approved_net_payable",
    "cumulative_prior_net_payable",
    "cumulative_current_net_payable",
    "closing_advance_balance_snapshot",
    "closing_initial_retention_balance_snapshot",
    "closing_final_retention_balance_snapshot",
    "vat_rate_pct_snapshot",
    "taxable_base_period_snapshot",
    "taxable_base_cum_snapshot",
)
CERT_MEMBER_FIELDS = (
    "boq_header",
    "ipc_calculation",
    "cumulative_gross_before_deductions",
    "cumulative_progress_deductions",
    "cumulative_net_certified_work",
    "period_net_certified_work",
)
CERT_SUMMARY_FIELDS = (
    "name",
    "certificate_number",
    "project",
    "company",
    "currency",
    "status",
    "invoicing_status",
    "ipc_period_start",
    "ipc_period_end",
    "cutoff_date",
    "cumulative_gross_before_deductions",
    "approved_net_payable",
)

# Minimum approved status for the Project Accountant's approved-summary grain.
APPROVED_CERT_STATUSES = frozenset({"Commercial Approved", "Opening Locked"})

CERT_FIELDS_BY_TEMPLATE = {
    "qs-reviewer": CERT_CORE_FIELDS + CERT_FINANCIAL_FIELDS,
    "qs-observer": CERT_SUMMARY_FIELDS,
    "project-manager": CERT_CORE_FIELDS + CERT_FINANCIAL_FIELDS,
    "contracts-manager": CERT_CORE_FIELDS + CERT_FINANCIAL_FIELDS,
    "project-accountant-preparer": (
        *CERT_SUMMARY_FIELDS,
        "closing_advance_balance_snapshot",
        "closing_initial_retention_balance_snapshot",
    ),
    "finance-checker": CERT_CORE_FIELDS + CERT_FINANCIAL_FIELDS,
}

# Journal and finance projection access is limited to the two finance roles
# plus contracts manager for contract-bound finance summaries.
JOURNAL_PROJECTION_TEMPLATES = frozenset(
    {
        "project-accountant-preparer",
        "finance-checker",
    }
)
FINANCE_PROJECTION_TEMPLATES = frozenset(
    {
        "project-accountant-preparer",
        "finance-checker",
        "contracts-manager",
    }
)

JOURNAL_FIELDS = (
    "name",
    "posting_date",
    "voucher_type",
    "company",
    "user_remark",
    "total_debit",
    "total_credit",
    "docstatus",
    "currency",
    "finance_book",
)
JOURNAL_ACCOUNT_FIELDS = (
    "account",
    "debit",
    "credit",
    "cost_center",
    "project",
    "boq_header",
    "party_type",
    "party",
)
# Personal / HR-like account fields are never projected to the nine users.
JOURNAL_ACCOUNT_DENY_FIELDS = frozenset(
    {
        "employee",
        "employee_name",
        "contact",
        "contact_person",
        "bank_account",
        "against_voucher",
        "against_voucher_type",
        "reference_name",
    }
)

FINANCE_FIELDS = {
    "Contract Held-Fund Pool": (
        "name",
        "pool_key",
        "status",
        "company",
        "project",
        "boq_header",
        "contract_reference",
        "currency",
        "cost_center",
        "summary_bucket",
        "pool_code",
        "pool_name",
        "opening_booked_balance",
        "booked_withholdings",
        "settled_releases",
        "active_reservations",
        "available_amount",
        "certified_cumulative",
        "gl_balance",
        "reconciliation_difference",
        "last_reconciled_on",
    ),
    "Contract Held-Fund Release": (
        "name",
        "pool",
        "status",
        "settlement_state",
        "release_reference",
        "company",
        "project",
        "boq_header",
        "contract_reference",
        "currency",
        "release_trigger",
        "tranche_number",
        "settlement_path",
        "release_amount",
        "cash_amount",
        "offset_amount",
        "eligibility_date",
        "posting_date",
        "prepared_by",
        "commercial_approved_by",
        "finance_verified_by",
        "settlement_voucher_type",
        "settlement_voucher_no",
        "settled_amount",
    ),
    "Payment Entry": (
        "name",
        "posting_date",
        "payment_type",
        "company",
        "project",
        "cost_center",
        "party_type",
        "party",
        "paid_amount",
        "received_amount",
        "currency",
        "status",
        "docstatus",
        "reference_no",
    ),
    "Sales Invoice": (
        "name",
        "posting_date",
        "due_date",
        "company",
        "project",
        "cost_center",
        "customer",
        "currency",
        "grand_total",
        "outstanding_amount",
        "paid_amount",
        "status",
        "docstatus",
        "invoicing_status",
    ),
}

# Exact eight approved GM summary fields (plus separate release status).
GM_SUMMARY_FIELDS = (
    "approved_progress_pct",
    "certified_gross_work",
    "billed_incl_tax",
    "net_payable",
    "collected_cash",
    "net_payable_outstanding",
    "retention_held_pool_closing",
    "unrecovered_advance_remaining",
)
GM_SUMMARY_ALLOWED_KEYS = frozenset(
    {
        "company",
        "project",
        "period",
        "period_start",
        "period_end",
        "complete",
        "status",
        "retry_required",
        "retention_released_collected",
        "retention_released_pending",
        *GM_SUMMARY_FIELDS,
    }
)
GM_SUMMARY_DENIED_MARKERS = (
    "unit_rate",
    "margin",
    "cost",
    "personal_data",
    "bank_details",
    "source_record_drilldown",
    "contract_unit_price",
    "reference_rate",
)

# File classifications and attachment rights (WP02 pack section 8).
FIELD_EVIDENCE = "Field Evidence"
ISSUED_DRAWING = "Issued Drawing"
COMMERCIAL_IPC = "Commercial / IPC"
FINANCE_TAX = "Finance / Tax"
HR_PRIVATE = "HR / Private"
GENERIC_FILE = "Generic File"
UNCLASSIFIED = "Unclassified"

FILE_RIGHTS = {
    FIELD_EVIDENCE: {
        "upload": {"site-engineer", "storekeeper"},
        "preview": {"site-engineer", "qs-reviewer", "qs-observer", "project-manager"},
        "download": {"qs-reviewer", "project-manager"},
    },
    ISSUED_DRAWING: {
        "upload": {"project-manager", "contracts-manager"},
        "preview": {
            "site-engineer",
            "qs-reviewer",
            "qs-observer",
            "project-manager",
            "contracts-manager",
        },
        "download": {"site-engineer", "qs-reviewer", "project-manager"},
    },
    COMMERCIAL_IPC: {
        "upload": {"qs-reviewer", "contracts-manager"},
        "preview": {"contracts-manager", "project-accountant-preparer", "finance-checker"},
        "download": {"contracts-manager", "project-accountant-preparer", "finance-checker"},
    },
    FINANCE_TAX: {
        "upload": {"project-accountant-preparer"},
        "preview": {"project-accountant-preparer", "finance-checker"},
        "download": {"project-accountant-preparer", "finance-checker"},
    },
    HR_PRIVATE: {"upload": set(), "preview": set(), "download": set()},
    GENERIC_FILE: {"upload": set(), "preview": set(), "download": set()},
    UNCLASSIFIED: {"upload": set(), "preview": set(), "download": set()},
}

_PARENT_CLASS = {
    "Progress Measurement": FIELD_EVIDENCE,
    "IPC Calculation": COMMERCIAL_IPC,
    "IPC Contract Certificate": COMMERCIAL_IPC,
    "IPC Adjustment": COMMERCIAL_IPC,
    "IPC Financial Summary": FINANCE_TAX,
    "IPC Deduction Line": FINANCE_TAX,
    "Contract Held-Fund Pool": FINANCE_TAX,
    "Contract Held-Fund Release": FINANCE_TAX,
    "BOQ Header": ISSUED_DRAWING,
    "BOQ Item": ISSUED_DRAWING,
    "Project Location": ISSUED_DRAWING,
}


def classify_attachment(attached_to_doctype, attached_to_field=None, file_name=None):
    """Classify an attachment from authoritative parent metadata only."""
    if attached_to_doctype == "Progress Measurement":
        return FIELD_EVIDENCE
    if (
        attached_to_field
        in (
            "owner_ipc_document",
            "supporting_evidence",
            "opening_evidence",
        )
        and attached_to_doctype in _PARENT_CLASS
    ):
        return _PARENT_CLASS[attached_to_doctype]
    if attached_to_doctype in _PARENT_CLASS:
        return _PARENT_CLASS[attached_to_doctype]
    if attached_to_field in ("image", "employee_image") or attached_to_doctype in (
        "Employee",
        "User",
    ):
        return HR_PRIVATE
    if attached_to_doctype in ("File", None, ""):
        return GENERIC_FILE
    return GENERIC_FILE


def file_action_allowed(template, classification, action):
    rights = FILE_RIGHTS.get(classification or UNCLASSIFIED) or {}
    return bool(template and template in (rights.get(action) or set()))


def strip_native_fields(doctype, data):
    """Remove protected native fields from a serialized document dict.

    Applies to every mandate user regardless of role; role-approved values
    are served exclusively by the restricted projection endpoints.
    """
    if not isinstance(data, dict):
        return data
    stripped = set(NATIVE_STRIP_FIELDS.get(doctype) or ())
    if doctype in PROJECTION_ONLY_NATIVE_DOCTYPES:
        return {k: v for k, v in data.items() if k in PROJECTION_ONLY_NATIVE_ALLOW}
    if doctype == "IPC Contract Certificate":
        allowed = (
            set(CERT_CORE_FIELDS)
            | set(CERT_FINANCIAL_FIELDS)
            | {
                "members",
                "financial_summary",
                "deduction_lines",
            }
        )
        metadata = {
            "name",
            "doctype",
            "owner",
            "creation",
            "modified",
            "modified_by",
            "docstatus",
            "idx",
            "amended_from",
            "_user_tags",
            "_comments",
            "_assign",
            "_liked_by",
        }
        for key in list(data.keys()):
            if key not in allowed and key not in metadata:
                data.pop(key, None)
        for row in data.get("members") or []:
            if isinstance(row, dict):
                for key in list(row.keys()):
                    if (
                        key not in CERT_MEMBER_FIELDS
                        and key not in metadata
                        and key
                        not in (
                            "parent",
                            "parentfield",
                            "parenttype",
                            "idx",
                        )
                    ):
                        row.pop(key, None)
        for row in data.get("financial_summary") or []:
            if isinstance(row, dict):
                for key in list(row.keys()):
                    if (
                        key
                        not in (
                            "component_type",
                            "direction",
                            "system_calculated_amount",
                            "owner_certified_amount",
                            "approved_amount",
                            "approval_status",
                        )
                        and key not in metadata
                        and key not in ("parent", "parentfield", "parenttype", "idx")
                    ):
                        row.pop(key, None)
        for row in data.get("deduction_lines") or []:
            if isinstance(row, dict):
                for key in list(row.keys()):
                    if (
                        key
                        not in (
                            "summary_bucket",
                            "period_approved_amount",
                            "approved_cum_amount",
                            "rule_code",
                            "triggered",
                        )
                        and key not in metadata
                        and key not in ("parent", "parentfield", "parenttype", "idx")
                    ):
                        row.pop(key, None)
        return data
    # Child rows nested in serialized docs inherit the child contract even
    # when the parent table itself has no stripped scalar fields.
    child_map = {
        "Progress Measurement": (("lines", "Progress Measurement Line"),),
        "IPC Calculation": (
            ("items", "IPC Calculation Item"),
            ("measurement_snapshots", "IPC Measurement Snapshot"),
        ),
        "BOQ Header": (("items", "BOQ Item"), ("structures", "BOQ Item")),
    }
    for key, child_doctype in child_map.get(doctype, ()):
        rows = data.get(key)
        if isinstance(rows, list):
            data[key] = [
                strip_native_fields(child_doctype, row) if isinstance(row, dict) else row for row in rows
            ]
    if not stripped:
        return data
    for field in stripped:
        data.pop(field, None)
    return data


def forbidden_native_list_fields(doctype, requested_fields):
    """Return requested fieldnames forbidden on a native list response."""
    stripped = set(NATIVE_STRIP_FIELDS.get(doctype) or ())
    if doctype in PROJECTION_ONLY_NATIVE_DOCTYPES:
        return {
            str(f)
            for f in requested_fields
            if str(f).split(" as ")[0].strip("` ") not in PROJECTION_ONLY_NATIVE_ALLOW
        }
    if not stripped:
        return set()
    bad = set()
    for field in requested_fields or ():
        name = str(field)
        if name == "*":
            bad.add("*")
            continue
        base = name.split(" as ")[0].strip("` ")
        base = base.split(".")[-1]
        if base in stripped:
            bad.add(name)
    return bad


def safe_native_list_fields(doctype, requested_fields):
    """Filter a requested field list down to deliverable fields.

    Returns ``None`` when the caller asked for a forbidden explicit field
    (the native route must deny rather than silently return a filtered row).
    """
    if requested_fields in (None, "", []):
        return requested_fields
    if isinstance(requested_fields, str):
        return None if forbidden_native_list_fields(doctype, [requested_fields]) else requested_fields
    bad = forbidden_native_list_fields(doctype, requested_fields)
    if bad:
        return None
    return requested_fields


def template_rate_fields(template):
    return set(RATE_PROJECTION_FIELDS.get(template or "", set()))


def template_certificate_fields(template):
    return list(CERT_FIELDS_BY_TEMPLATE.get(template or "", ()))


def gm_summary_complete_row(
    company,
    project,
    period,
    period_start,
    period_end,
    values,
    retention_released_collected=0.0,
    retention_released_pending=0.0,
):
    """Build the exact 8-field GM row.

    ``values`` must contain all eight fields as finite numbers; missing or
    invalid values yield a suppressed incomplete indicator (never partial sums).
    """
    from decimal import Decimal, InvalidOperation

    required = GM_SUMMARY_FIELDS
    clean = {}
    try:
        for field in required:
            value = values.get(field)
            if value is None:
                raise ValueError(field)
            Decimal(str(value))
            clean[field] = float(value)
        Decimal(str(retention_released_collected))
        Decimal(str(retention_released_pending))
    except (InvalidOperation, ValueError, TypeError):
        return {
            "company": company,
            "project": project,
            "period": period,
            "period_start": period_start,
            "period_end": period_end,
            "complete": False,
            "status": "incomplete",
            "retry_required": True,
        }
    return {
        "company": company,
        "project": project,
        "period": period,
        "period_start": period_start,
        "period_end": period_end,
        "complete": True,
        "status": "complete",
        "retry_required": False,
        **clean,
        "retention_released_collected": float(retention_released_collected),
        "retention_released_pending": float(retention_released_pending),
    }
