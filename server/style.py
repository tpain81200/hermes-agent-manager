"""How an agent talks when it speaks: brief, warm, storyteller, or the owner's own words.

Hermes has a place made for this, `voice.instructions` in each profile's config. It is added to the model's copy of a
spoken turn only: typed messages, the stored conversation, the system prompt and the conversation in the chat app stay as
they are. The style is therefore kept there and nowhere else, so a text written in Hermes itself shows up here as "custom".
"""
from __future__ import annotations

MAX_CUSTOM = 600
STYLES = {
    "standard": ("Standard", ""),
    "brief": ("Brief", "Be as brief as you can. Give the answer in one short sentence, two at most, with no greeting, small talk "
                       "or closing question. Add detail only when asked."),
    "warm": ("Warm", "Sound warm, relaxed and personal, like a good friend who is glad to help. Use everyday words, react briefly to "
                     "what was said, and stay honest and to the point. Do not flatter."),
    "storyteller": ("Storyteller", "Tell it like a good storyteller: set the scene, use vivid but true details and let it build to the point. "
                                   "Three to six flowing sentences are fine here, even where shorter answers are the rule. Never invent facts. "
                                   "Answer a simple yes or no question directly first."),
}


def read(cfg: dict) -> dict:
    """{style, custom} from a profile's Hermes config."""
    voice = cfg.get("voice")
    text = str(voice.get("instructions") or "").strip() if isinstance(voice, dict) else ""
    style = next((k for k, (_, t) in STYLES.items() if t == text), "custom")
    return {"style": style, "custom": text if style == "custom" else ""}


def text_for(style, custom) -> str:
    if style in STYLES:
        return STYLES[style][1]
    if style != "custom":
        raise ValueError("unknown speaking style")
    text = " ".join("".join(c if c.isprintable() else " " for c in str(custom or "")).split())
    if not text:
        raise ValueError("Write how the agent should speak first.")
    if len(text) > MAX_CUSTOM:
        raise ValueError(f"That is too long ({MAX_CUSTOM} characters at most).")
    return text
