from models.classification import ClassificationBuckets, ClassifiedEmail, ClassificationResult
from models.normalized_email import MessageDirection, NormalizedEmail

HIGH_PRIORITY_KEYWORDS = [
    "urgent",
    "important",
    "action required",
    "requires your attention",
    "please respond",
    "please reply",
    "reply with your availability",
    "availability",
    "schedule a meeting",
    "meeting",
    "interview",
    "first-round interview",
    "deadline",
    "due date",
    "before the due date",
    "payment",
    "billing",
    "invoice",
    "account balance",
    "late fee",
    "student account",
    "professor",
    "research",
    "review",
    "confirm",
    "approval",
    "application",
    "recruiter",
    "job offer",
    "internship offer",
    "offer letter",
    "delivery attempted",
    "failed delivery",
    "security alert",
    "password reset",
    "verify your account",
]
MEDIUM_PRIORITY_KEYWORDS = [
    "project",
    "submission",
    "submitted",
    "report",
    "draft",
    "uploaded",
    "document",
    "feedback",
    "update",
    "reminder",
    "follow up",
    "next steps",
    "schedule",
    "roommate",
    "wifi",
    "utility",
    "utilities",
    "rent",
    "lease",
    "maintenance",
    "package",
    "shipment",
    "tracking",
    "no further action is required",
    "event",
    "registration",
    "workshop",
]

LOW_PRIORITY_KEYWORDS = [
    "sale",
    "discount",
    "coupon",
    "promotion",
    "promotional",
    "newsletter",
    "unsubscribe",
    "today only",
    "save",
    "deal",
    "offer ends",
    "new playlists",
    "recommended for you",
    "marketing",
    "extra care",
]

TRACKING_KEYWORDS = {
    "meeting", "interview", "recruiter", "application", "research",
    "professor", "project", "approval", "schedule", "follow up",
    "next steps", "support case", "financial aid",
}

NEGATIVE_ACTION_PHRASES = [
    "no action required",
    "no response needed",
    "you do not need to reply",
    "no reply is necessary",
    "no further action is required",
]

def classify_email(email: NormalizedEmail) -> ClassificationResult:
    """Classify a NormalizedEmail with case-insensitive substring keyword matching."""
    if not isinstance(email, NormalizedEmail):
        raise TypeError("classify_email requires a NormalizedEmail.")

    text = " ".join([email.from_name, email.from_email, email.subject, email.body])
    text = text.lower()
    priority = "low"
    matched_keyword = _first_matching_keyword(text, HIGH_PRIORITY_KEYWORDS)
    if matched_keyword is not None:
        priority = "high"
    else:
        matched_keyword = _first_matching_keyword(text, LOW_PRIORITY_KEYWORDS)
        if matched_keyword is None:
            matched_keyword = _first_matching_keyword(text, MEDIUM_PRIORITY_KEYWORDS)
            if matched_keyword is not None:
                priority = "medium"

    has_negative_phrase = _first_matching_keyword(text, NEGATIVE_ACTION_PHRASES)
    requires_action = priority != "low" and has_negative_phrase is None
    suggested_action = suggest_action(matched_keyword) if requires_action else None
    if matched_keyword is None:
        reason = "No keyword matched; assigned low priority."
    else:
        reason = f"Matched keyword: {matched_keyword}."
    if has_negative_phrase is not None:
        reason = f"{reason} Explicit no-action phrase: {has_negative_phrase}."

    should_track = matched_keyword in TRACKING_KEYWORDS
    tracking_reason = None
    tracking_goal = None
    if should_track:
        tracking_reason = f"The conversation contains an ongoing-process signal: {matched_keyword}."
        tracking_goal = "Monitor future updates, decisions, or requests in this conversation."

    return ClassificationResult(
        priority=priority,
        requires_action=requires_action,
        reason=reason,
        matched_rule=matched_keyword,
        suggested_action=suggested_action,
        should_track_conversation=should_track,
        tracking_reason=tracking_reason,
        tracking_goal=tracking_goal,
    )


def _first_matching_keyword(text, keywords):
    for keyword in keywords:
        if keyword in text:
            return keyword
    return None


def suggest_action(matched_keyword):
    if matched_keyword is None:
        return None

    keyword = matched_keyword.lower()

    if keyword in ["interview", "first-round interview", "availability", "reply with your availability", "please reply", "please respond"]:
        return "Reply with your availability."

    if keyword in ["meeting", "schedule a meeting", "professor"]:
        return "Reply to schedule or confirm the meeting."

    if keyword in ["action required", "requires your attention", "account balance", "student account", "billing", "payment", "invoice", "due date", "deadline", "late fee"]:
        return "Review the related portal or email details and handle it before the deadline."

    if keyword in ["delivery attempted", "failed delivery", "package", "shipment", "tracking"]:
        return "Check the delivery status and update delivery instructions if needed."

    if keyword in ["review", "confirm", "approval", "report", "draft", "uploaded", "document", "feedback"]:
        return "Review the attached or linked material and respond if needed."

    if keyword in ["application", "recruiter", "job offer", "internship offer", "offer letter"]:
        return "Review the opportunity and reply if action is needed."

    if keyword in ["roommate", "wifi", "utility", "utilities", "rent", "lease", "maintenance"]:
        return "Follow up with your roommate or landlord if a decision is needed."

    if keyword in ["security alert", "password reset", "verify your account"]:
        return "Check whether this security message is legitimate before taking action."

    return "Review this email and decide whether a response is needed."

def bucket_emails(emails: list[NormalizedEmail]) -> ClassificationBuckets:
    buckets = ClassificationBuckets()
    for email in emails:
        if email.direction is MessageDirection.OUTBOUND:
            # Outbound messages are retained as conversation evidence.  The
            # legacy action classifier only handles inbound work requests.
            continue
        classified_email = ClassifiedEmail(email=email, classification=classify_email(email))
        if classified_email.classification.priority == "high":
            buckets.high.append(classified_email)
        elif classified_email.classification.priority == "medium":
            buckets.medium.append(classified_email)
        else:
            buckets.low.append(classified_email)
    return buckets
