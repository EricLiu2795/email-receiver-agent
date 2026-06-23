import json
def load_emails():
    with open("backend/data/sample_emails.json", "r", encoding="utf-8") as file:
        emails = json.load(file)
    return emails