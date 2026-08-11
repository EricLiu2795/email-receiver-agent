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


def get_hydration_provider_factories(connector_name):
    """Return provider-capability factories for a connector composition.

    Provider selection stays in the connector boundary; the hydration service
    itself only consumes the provider-neutral capability.
    """
    if connector_name == "gmail":
        from connectors.gmail_connector import GmailConversationHydrationProvider

        return {
            "gmail": lambda account: GmailConversationHydrationProvider(account_name=account)
        }
    return {}

def load_emails():
    normalized_emails = []
    for connector_name in ENABLED_CONNECTORS:
        loader = get_connector_loader(connector_name)
        emails = loader()
        for email in emails:
            if not isinstance(email, NormalizedEmail):
                raise ValueError(f"Connector {connector_name} did not return a NormalizedEmail.")
            normalized_emails.append(email)
    return normalized_emails
