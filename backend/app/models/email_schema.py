REQUIRED_EMAIL_FIELDS = [
    "id",
    "account",
    "provider",
    "from_name",
    "from_email",
    "subject",
    "body",
]

OPTIONAL_EMAIL_FIELDS = [
    "to",
    "received_at",
    "labels",
    "has_attachments"
]

def validate_email(email):
    missing_fields = []
    for field in REQUIRED_EMAIL_FIELDS:
        if field not in email:
            missing_fields.append(field)
    return missing_fields