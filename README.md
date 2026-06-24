Mail Agent is a personal email triage assistant. It checks multiple inboxes, identifies important emails, and sends a concise digest twice per day.

Current MVP:
- Loads sample emails from local JSON
- Classifies emails into High, Medium, and Low priority using rule-based keywords
- Generates a terminal digest with matched keywords and suggested actions

Next steps:
- Refactor code into modules
- Add Gmail connector
- Add LLM-based classifier
- Add notification channel