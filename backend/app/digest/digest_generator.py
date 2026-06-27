def generate_digest(emails, high_priority_list, medium_priority_list, low_priority_list):
    lines = []
    lines.append("========== Email Digest ==========")
    lines.append(f"Total emails scanned: {len(emails)}")
    lines.append(f"High Priority: {len(high_priority_list)}")
    lines.append(f"Medium Priority: {len(medium_priority_list)}")
    lines.append(f"Low Priority: {len(low_priority_list)}\n")
    lines.append("High Priority: ")
    for index, email in enumerate(high_priority_list, start=1):
        lines.append(f"{index}. {email['subject']}\n From: {email['from_email']}\n Reason: {email['matched_keyword']}\n Suggested action: {email['suggested_action']}\n")

    lines.append("Medium Priority: ")
    for index, email in enumerate(medium_priority_list, start=1):
        
        lines.append(f"{index}. {email['subject']}\n From: {email['from_name']}\n Email: {email['from_email']}\n Reason: {email['matched_keyword']}\n Suggested action: {email['suggested_action']}\n")

    return "\n".join(lines)