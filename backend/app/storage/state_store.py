import json
from config import STATE_PATH

def get_default_state():
    return {
        "seen_email_ids": []
    }

def get_email_key(email):
    return f"{email['provider']}:{email['account']}:{email['id']}"

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as file:
            state = json.load(file)
            if "seen_email_ids" not in state:
                state["seen_email_ids"] = []
        return state

    except FileNotFoundError:
        return get_default_state()

    except json.JSONDecodeError:
        return get_default_state()

def is_seen(email, state):
    email_key = get_email_key(email)
    return email_key in state["seen_email_ids"]

def mark_seen(email, state):
    if not is_seen(email, state):
        email_key = get_email_key(email)
        state["seen_email_ids"].append(email_key)

def save_state(state):
    with open(STATE_PATH, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)

