from connectors.sample_connector import load_emails
from classifiers.rule_classifier import bucket_emails
from digest.digest_generator import generate_digest
from notifier.console_notifier import console_notifier
from storage.state_store import load_state, is_seen, mark_seen, save_state

def main():
    emails = load_emails()
    state = load_state()
    new_emails = []
    for email in emails:
        if not is_seen(email, state):
            new_emails.append(email)
            mark_seen(email, state)
    if not new_emails:
        console_notifier("No new emails found.")

    else:
        high_priority_list, medium_priority_list, low_priority_list = bucket_emails(new_emails)
        lines = generate_digest(new_emails, high_priority_list, medium_priority_list, low_priority_list)
        console_notifier(lines)

    save_state(state)

if __name__ == "__main__":
    main()
