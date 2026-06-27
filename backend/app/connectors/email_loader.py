from connectors.sample_connector import load_emails as load_sample_emails
from connectors.gmail_connector import load_gmail_emails
from connectors.outlook_connector import load_outlook_emails
from models.email_schema import validate_email
from config import ENABLED_CONNECTORS, GMAIL_MAX_RESULTS 

connector_loaders = [
    ("sample", load_sample_emails),
    ("gmail", load_gmail_emails),
    ("outlook", load_outlook_emails),
]

def load_emails():
    valid_emails = []
    for connector_name, loader in connector_loaders:
        if connector_name in ENABLED_CONNECTORS:
            emails = loader(GMAIL_MAX_RESULTS)
            for email in emails:
                missing_fields = validate_email(email)
                if missing_fields:
                    raise ValueError(f"Invalid email from {connector_name}. Missing fields: {missing_fields}")
                valid_emails.append(email)
    return valid_emails