import json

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

def load_emails():
    with open("backend/data/sample_emails.json", "r", encoding="utf-8") as file:
        emails = json.load(file)
    return emails


def classify_email(email):
    text = " ".join([email["from_name"], email["from_email"], email["subject"], email["body"]])
    text = text.lower()
    email["Priority"] = "Medium"
    matched_keyword = None

    for word in HIGH_PRIORITY_KEYWORDS:
        if word in text:
            email["Priority"] = "High"
            matched_keyword = word
            break

    if matched_keyword is None:
        for word in LOW_PRIORITY_KEYWORDS:
            if word in text:
                email["Priority"] = "Low"
                matched_keyword = word
                break

    if matched_keyword is None:
        for word in MEDIUM_PRIORITY_KEYWORDS:
            if word in text:
                email["Priority"] = "Medium"
                matched_keyword = word
                break

    email["matched_keyword"] = matched_keyword
    email["suggested_action"] = suggest_action(matched_keyword)
    
def suggest_action(matched_keyword):
    if matched_keyword is None:
        return "Review this email when you have time."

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

def print_digest(emails, high_priority_list, medium_priority_list, low_priority_list):
    print("========== Email Digest ==========")
    print(f"Total emails scanned: {len(emails)}")
    print(f"High Priority: {len(high_priority_list)}")
    print(f"Medium Priority: {len(medium_priority_list)}")
    print(f"Low Priority: {len(low_priority_list)}\n")
    print("High Priority: ")
    for index, email in enumerate(high_priority_list, start=1):
        print(f"{index}. {email['subject']}\n From: {email['from_email']}\n Reason: {email['matched_keyword']}\n Suggested action: {email['suggested_action']}\n")

    print("Medium Priority: ")
    for index, email in enumerate(medium_priority_list, start=1):
        
        print(f"{index}. {email['subject']}\n From: {email['from_email']}\n Reason: {email['matched_keyword']}\n Suggested action: {email['suggested_action']}\n")

emails = load_emails()
high_priority_list = []
medium_priority_list = []
low_priority_list = []
for email in emails:
    classify_email(email)
    if email["Priority"] == "High":
        high_priority_list.append(email)
    elif email["Priority"] == "Medium":
        medium_priority_list.append(email)
    elif email["Priority"] == "Low":
        low_priority_list.append(email)

print_digest(emails, high_priority_list, medium_priority_list, low_priority_list)