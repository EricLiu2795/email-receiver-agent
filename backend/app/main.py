from connectors.sample_connector import load_emails
from classifiers.rule_classifier import bucket_emails
from digest.digest_generator import generate_digest
from notifier.console_notifier import console_notifier

emails = load_emails()
high_priority_list, medium_priority_list, low_priority_list = bucket_emails(emails)
lines = generate_digest(emails, high_priority_list, medium_priority_list, low_priority_list)
console_notifier(lines)