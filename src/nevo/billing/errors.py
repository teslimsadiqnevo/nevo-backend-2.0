class BillingError(Exception):
    code = "billing_error"
    public_message = "Billing is temporarily unavailable."


class BillingSchoolContextError(BillingError):
    code = "missing_school_context"
    public_message = "A school context is required for billing."


class BillingNotFoundError(BillingError):
    code = "billing_not_found"
    public_message = "Billing details were not found for this school."


class BillingPaymentMethodError(BillingError):
    code = "invalid_payment_method"
    public_message = "Payment method details could not be saved."


class SchoolNotFoundError(BillingError):
    code = "school_not_found"
    public_message = "School not found."


class BillingContactExistsError(BillingError):
    code = "billing_contact_exists"
    public_message = "A billing contact with that email already exists."


class BillingContactNotFoundError(BillingError):
    code = "billing_contact_not_found"
    public_message = "Billing contact not found."


class InvoiceNotFoundError(BillingError):
    code = "invoice_not_found"
    public_message = "Invoice not found."


class InvoiceAlreadyPaidError(BillingError):
    code = "invoice_already_paid"
    public_message = "This invoice is already paid."
