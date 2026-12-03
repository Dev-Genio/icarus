"""Extract explicitly written hashtags from public reaction text."""

import re

HASHTAG = re.compile(r"(?<![\w/])#([^\W][\w]{1,63})")
URL = re.compile(r"https?://\S+", re.IGNORECASE)


def extract_hashtags(text):
    tags = {}
    for match in HASHTAG.finditer(URL.sub("", text or "")):
        value = match[1]
        if not value.isdecimal():
            tags.setdefault(value.casefold(), value)
        if len(tags) >= 16:
            break
    return list(tags.values())
