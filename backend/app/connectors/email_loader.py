from connectors.sample_connector import load_emails as load_sample_emails
from models.email_schema import validate_email

def load_emails():
    valid_emails = []
    emails =load_sample_emails()
    for email in emails:
        missing_fields = validate_email(email)
        if missing_fields:
            raise ValueError(f"Invalid email data. Missing fields: {missing_fields}")
        else:
            valid_emails.append(email)
    return valid_emails