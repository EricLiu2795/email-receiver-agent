from config import ENABLED_CONNECTORS
from models.normalized_email import NormalizedEmail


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
            if not isinstance(email, NormalizedEmail):
                raise ValueError(f"Connector {connector_name} did not return a NormalizedEmail.")
            valid_emails.append(email.to_pipeline_dict())
    return valid_emails
