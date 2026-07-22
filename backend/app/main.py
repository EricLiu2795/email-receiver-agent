from connectors.email_loader import load_emails
from classifiers.rule_classifier import bucket_emails
from digest.digest_generator import generate_digest
from digest.classification_adapter import to_legacy_digest_dict
from notifier.console_notifier import console_notifier
from storage.state_store import load_state, is_seen, mark_seen, save_state
from storage.state_adapter import to_state_email_dict

def main():
    emails = load_emails()
    state = load_state()
    new_emails = []
    for email in emails:
        state_email = to_state_email_dict(email)
        if not is_seen(state_email, state):
            new_emails.append(email)
            mark_seen(state_email, state)
    if not new_emails:
        console_notifier("No new emails found.")

    else:
        buckets = bucket_emails(new_emails)
        high_priority_list = [to_legacy_digest_dict(email) for email in buckets.high]
        medium_priority_list = [to_legacy_digest_dict(email) for email in buckets.medium]
        low_priority_list = [to_legacy_digest_dict(email) for email in buckets.low]
        digest_emails = high_priority_list + medium_priority_list + low_priority_list
        lines = generate_digest(digest_emails, high_priority_list, medium_priority_list, low_priority_list)
        console_notifier(lines)

    save_state(state)

if __name__ == "__main__":
    main()
