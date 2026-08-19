"""Experimental activation evidence-window helpers (evaluation-only).

The only experimental variable is bounded conversation evidence scope for the
activation stage.  Production activation behavior (single latest meaningful
message) is untouched; this module is used by the ablation runner and the
window-aware interpreter entry point.
"""

from __future__ import annotations

from models.normalized_email import NormalizedEmail


WINDOW_LATEST_1 = "latest_1"
WINDOW_LATEST_3 = "latest_3"
WINDOW_FULL = "full"
WINDOW_VARIANTS = (WINDOW_LATEST_1, WINDOW_LATEST_3, WINDOW_FULL)


WINDOW_ACTIVATION_INSTRUCTIONS = (
    "Assess the supplied recent Conversation evidence as one bounded communication "
    "window. Return only the required structured object. Cite only supplied evidence IDs. "
    "Determine whether the CURRENT conversation state contains at least one strong "
    "activation fact: a necessary user step, material user risk, or a meaningful "
    "user-initiated operational process that remains relevant. A partial reply may "
    "leave an operational process active even when the latest individual message does "
    "not explicitly ask the user to act; compare earlier requests or requirements with "
    "later replies when evidence is available. Do not activate merely because a "
    "historical process once existed; fully resolved historical evidence remains "
    "dormant. Passive acknowledgements, newsletters, and promotions remain dormant "
    "unless one of the explicit activation facts is currently present. Use exactly "
    "these reason codes, with no duplicates: user_action_required, material_user_risk, "
    "user_process_initiation, passive_notification, informational_only, unclear. Do "
    "not discover processes, match Actions, authorize mutations, return confidence, or "
    "quote message content."
)


def is_meaningful(message: NormalizedEmail) -> bool:
    """Mirror the production meaningful-message rule exactly."""
    return bool(message.subject.strip() or message.body.strip())


def select_window(messages: tuple[NormalizedEmail, ...], variant: str) -> tuple[NormalizedEmail, ...]:
    """Bounded chronological evidence window over MEANINGFUL messages.

    - latest_1: the latest meaningful message
    - latest_3: the latest min(3, N) meaningful messages
    - full:     every meaningful message in chronological order

    If no message is meaningful, falls back to the latest message(s), matching
    the production fallback.  Evidence IDs are preserved (no fabrication).
    """
    if variant not in WINDOW_VARIANTS:
        raise ValueError(f"Unknown activation window variant: {variant!r}.")
    meaningful = tuple(message for message in messages if is_meaningful(message))
    pool = meaningful if meaningful else tuple(messages)
    if variant == WINDOW_LATEST_1:
        return pool[-1:]
    if variant == WINDOW_LATEST_3:
        return pool[-3:]
    return pool


def select_activation_window(messages, max_messages: int = 3):
    """Generic bounded window selector (future product compatibility).

    Returns the latest ``max_messages`` meaningful messages (falling back to the
    latest message when nothing is meaningful), preserving chronological order and
    evidence IDs.  Equivalent to ``select_window(messages, "latest_3")`` for the
    default depth of 3.  This task does not productionize the setting.
    """
    if not isinstance(max_messages, int) or isinstance(max_messages, bool) or max_messages <= 0:
        raise ValueError("max_messages must be a positive integer.")
    meaningful = tuple(message for message in messages if is_meaningful(message))
    pool = meaningful if meaningful else tuple(messages)
    return pool[-max_messages:]
