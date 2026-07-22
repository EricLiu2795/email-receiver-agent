from models.email_schema import validate_email
from config import ENABLED_CONNECTORS


def get_connector_loader(connector_name):
    if connector_name == "sample":
        from connectors.sample_connector import load_emails as load_sample_emails

        return load_sample_emails

    if connector_name == "gmail":
        from connectors.gmail_connector import load_gmail_emails

        return load_gmail_emails

    if connector_name == "outlook":
        raise NotImplementedError("Outlook connector is not implemented yet.")

    raise ValueError(f"Unsupported connector: {connector_name}")

def load_emails():
    valid_emails = []
    for connector_name in ENABLED_CONNECTORS:
        loader = get_connector_loader(connector_name)
        emails = loader()
        for email in emails:
            missing_fields = validate_email(email)
            if missing_fields:
                raise ValueError(
                    f"Invalid email from {connector_name}. Missing fields: {missing_fields}"
                )
            valid_emails.append(email)
    return valid_emails
