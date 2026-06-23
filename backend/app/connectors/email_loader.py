from connectors.sample_connector import load_emails as load_sample_emails


def load_emails():
    all_emails = []
    
    emails =load_sample_emails()
    all_emails.extend(emails)
    return emails