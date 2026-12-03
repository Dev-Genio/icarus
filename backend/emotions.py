import re
from enum import StrEnum


class Emotion(StrEnum):
    ANGER = "anger"
    FEAR = "fear"
    SADNESS = "sadness"
    JOY = "joy"
    DISGUST = "disgust"
    SURPRISE = "surprise"
    HOPE = "hope"
    RELIEF = "relief"
    AMUSEMENT = "amusement"
    UNCLEAR = "unclear"


_SELF_REPORT = re.compile(r"^i(?:\s+(?:am|feel)|['’]m)\s+(?:very\s+|really\s+)?(\w+)\b", re.I)
_HOPE = re.compile(r"^i\s+(?:really\s+)?hope\b", re.I)
_CUES = {
    "angry": Emotion.ANGER, "furious": Emotion.ANGER, "outraged": Emotion.ANGER,
    "afraid": Emotion.FEAR, "scared": Emotion.FEAR, "worried": Emotion.FEAR, "terrified": Emotion.FEAR,
    "sad": Emotion.SADNESS, "heartbroken": Emotion.SADNESS,
    "happy": Emotion.JOY, "delighted": Emotion.JOY, "thrilled": Emotion.JOY,
    "disgusted": Emotion.DISGUST, "surprised": Emotion.SURPRISE,
    "hopeful": Emotion.HOPE, "relieved": Emotion.RELIEF, "amused": Emotion.AMUSEMENT,
}


def expressed_emotion(text):
    """Recognize explicit English self-reports while contextual review is pending."""
    text = (text or "").lstrip()
    if _HOPE.match(text):
        return Emotion.HOPE
    match = _SELF_REPORT.match(text)
    return _CUES.get(match[1].lower()) if match else None
