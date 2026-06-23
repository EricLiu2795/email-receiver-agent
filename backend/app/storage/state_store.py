import json
def load_state():
    with open("backend/data/state.json", "r", encoding="utf-8") as file:
        state = json.load(file)
    return state

def is_seen(email, state):
    return email["id"] in state["seen_email_ids"]

def mark_seen(email, state):
    if not is_seen(email, state):
        state["seen_email_ids"].append(email["id"])

def save_state(state):
    with open("backend/data/state.json", "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)

