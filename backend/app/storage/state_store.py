import json
from config import STATE_PATH

DEFAULT_STATE = {
    "seen_email_ids": []
}

def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as file:
            state = json.load(file)
            if "seen_email_ids" not in state:
                state["seen_email_ids"] = []
        return state

    except FileNotFoundError:
        return DEFAULT_STATE.copy()

    except json.JSONDecodeError:
        return DEFAULT_STATE.copy()

def is_seen(email, state):
    return email["id"] in state["seen_email_ids"]

def mark_seen(email, state):
    if not is_seen(email, state):
        state["seen_email_ids"].append(email["id"])

def save_state(state):
    with open(STATE_PATH, "w", encoding="utf-8") as file:
        json.dump(state, file, indent=2)

