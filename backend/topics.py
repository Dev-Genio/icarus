import re
from functools import lru_cache

TOPICS = (
    "Politics", "Influencers", "Military & War", "Pop Culture", "Markets",
    "Technology", "Climate", "Society", "Sports", "Earthquakes", "Other",
)
RULES = (
    ("Sports", r"\b(?:MLB|NBA|W(NBA|TA)|NHL|NFL|FIFA|UEFA|IPL|baseball|basketball|cricket|tennis|rugby|football|Formula (?:One|1)|Olympics)\b"),
    ("Military & War", r"\b(?:drone (?:attack|strike)|air ?strikes?|military|armed conflict|ceasefire|troops|missiles?|naval|defen[cs]e ministry|pentagon|ukraine invasion)\b"),
    ("Influencers", r"\b(?:influencers?|youtubers?|tiktokers?|content creators?|online creators?|streamer|creator economy)\b"),
    ("Pop Culture", r"\b(?:celebrity|pop star|box office|grammys?|oscars?|eurovision|film festival|reality tv|music festival|album release)\b"),
    ("Politics", r"\b(?:elections?|parliament|senate|lawmakers|referendum|cabinet|political party|prime minister)\b"),
    ("Technology", r"\b(?:artificial intelligence|AI models?|cyberattack|cybersecurity|semiconductors|software|smart glasses)\b"),
    ("Climate", r"\b(?:climate|wildfires?|heatwave|emissions|solar power|hurricane|typhoon)\b"),
    ("Markets", r"\b(?:interest rates?|inflation|central bank|stock market|oil prices|bond yields|monetary policy)\b"),
)
PATTERNS = tuple((topic, re.compile(pattern, re.IGNORECASE)) for topic, pattern in RULES)
CREATOR_STORY = re.compile(r"\b(?:influencers?|youtubers?|tiktokers?|streamers?|content creators?|online creators?)\b", re.I)
SCOUTOP = re.compile(r"\b(?:sc[o0]ut[\s-]*op|sc0ut|kaashvi hiranandani)\b", re.I)
SCOUT_NAME = re.compile(r"\b(?:scout|tanmay singh)\b", re.I)
BIGG_BOSS = re.compile(r"\bbigg\s+boss\b|बिग\s+बॉस", re.I)
ESPORTS = re.compile(r"\b(?:bgmi|battlegrounds mobile india|e-?sports)\b", re.I)
COMPETITION = re.compile(r"\b(?:roster|team|competi(?:tion|tive)|tournament|championship|qualifi(?:es|ed|er)|retir(?:es|ed|ement)|returns?|match|league)\b", re.I)


def event_topic(title, category):
    if category in {"Influencers", "Pop Culture", "Earthquakes", "Sports"}:
        return category
    for topic, pattern in PATTERNS:
        if pattern.search(title):
            return topic
    return category if category in TOPICS else "Other"


def event_topics(title, summary, category):
    """Keep the primary category and add independently supported topics."""
    return list(_event_topics(title, summary, category))


@lru_cache(maxsize=12_000)
def _event_topics(title, summary, category):
    topics = [category]
    context = title + " " + (summary or "")[:400]
    reality_tv = BIGG_BOSS.search(context)
    named_creator = SCOUTOP.search(title) or (SCOUT_NAME.search(title) and (reality_tv or ESPORTS.search(context)))
    if named_creator or CREATOR_STORY.search(title):
        topics.append("Influencers")
    if reality_tv and (named_creator or BIGG_BOSS.search(title)):
        topics.append("Pop Culture")
    if ((ESPORTS.search(title) and (not reality_tv or COMPETITION.search(title)))
            or (not reality_tv and COMPETITION.search(title) and ESPORTS.search(summary or ""))):
        topics.append("Sports")
    return tuple(dict.fromkeys(topics))
