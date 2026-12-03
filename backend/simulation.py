import random
import re
from datetime import datetime, timedelta
from functools import lru_cache

from .emotions import Emotion
from .store import Person, Sentiment, now, stamp

PLATFORM = "simulated"

# Each profile defines positive, neutral, and negative viewpoints on a type of story.
PROFILES = (
    (r"airstrike|drone attack|killed|shooting|detonation|hurricane|earthquake|flood",
     (12, 34, 54), (
         "Welcomes steps to help people affected by the incident.",
         "Is following the confirmed details and waiting for an official update.",
         "Is alarmed by the reported harm and wants a stronger response.",
     )),
    (r"senate|government|lawmakers|veto|election|ballot|law |legislation|transparency act",
     (35, 32, 33), (
         "Welcomes the proposal and hopes it leads to concrete action.",
         "Wants to see the final wording and how it will be implemented.",
         "Doubts the decision will address the problem it is meant to solve.",
     )),
    (r"court|judge|legal|trial|charges|lawsuit",
     (29, 45, 26), (
         "Welcomes further scrutiny and hopes the process brings accountability.",
         "Is waiting for the written decision and any next steps.",
         "Is concerned about the precedent and its effect on future cases.",
     )),
    (r"inflation|interest rates|oilfield|market|budget|investment|bank|price",
     (31, 38, 31), (
         "Thinks this could bring some stability and make it easier to plan ahead.",
         "Wants to see how costs and demand change before drawing a conclusion.",
         "Worries the financial effects will fall on households and smaller businesses.",
     )),
    (r"ai model|technology|software|cyber|artificial intelligence",
     (45, 32, 23), (
         "Sees a practical benefit and is interested in testing it.",
         "Wants independent benchmarks and more details on how it works.",
         "Is concerned about reliability and how the technology could be misused.",
     )),
)
DEFAULT_PROFILE = ((34, 40, 26), (
    "Welcomes the development and hopes it leads to a tangible improvement.",
    "Is reserving judgment until more details are available.",
    "Is skeptical that the development will resolve the underlying issue.",
))
ROLE_CONTEXT = {
    Person.AFFECTED: (
        "Hopes it will make daily life easier for people affected.",
        "Wants to know what will change for people directly affected.",
        "Expects people directly affected to bear the costs.",
    ),
    Person.JOURNALIST: (
        "Welcomes the additional information for readers.",
        "Wants independent confirmation of the reported details.",
        "Questions whether the public is getting the full picture.",
    ),
    Person.OFFICIAL: (
        "Supports following through with clear implementation steps.",
        "Is waiting for an implementation plan before taking a position.",
        "Raises concerns about the resources required to follow through.",
    ),
    Person.PROFESSIONAL: (
        "Expects the change to create opportunities in their field.",
        "Is watching for evidence of a practical impact on their field.",
        "Worries the change will add costs and operational uncertainty.",
    ),
    Person.RESEARCHER: (
        "Welcomes the opportunity to measure the effects.",
        "Wants reliable data before concluding what this changes.",
        "Questions whether the evidence supports the claims being made.",
    ),
    Person.PUBLIC: (
        "Hopes the development will benefit the wider community.",
        "Wants to understand what this means for the wider community.",
        "Worries the public will be left with unresolved consequences.",
    ),
}
PERSON_WEIGHTS = (18, 21, 11, 9, 17, 10, 14)
SENTIMENTS = tuple(Sentiment)
ROLE_SHIFT = {
    Person.RESEARCHER: (0, 15, 0),
    Person.JOURNALIST: (0, 15, 0),
    Person.AFFECTED: (0, 0, 12),
}


@lru_cache(maxsize=1024)
def examples(event_id, title, occurred_at):
    clock = datetime.fromisoformat(occurred_at)
    rng = random.Random(event_id)
    profile = next(((weights, lines) for pattern, weights, lines in PROFILES
                    if re.search(pattern, title, flags=re.IGNORECASE)), DEFAULT_PROFILE)
    weights, viewpoints = profile
    result = []
    for index in range(rng.randint(48, 132)):
        role = rng.choices(list(Person), PERSON_WEIGHTS)[0]
        # These choices create different proportions across roles so the person filter is useful in simulation.
        shift = ROLE_SHIFT.get(role, (0, 0, 0))
        sentiment_index = rng.choices(range(3), [weight + extra for weight, extra in zip(weights, shift)])[0]
        viewpoint = viewpoints[sentiment_index]
        if role in ROLE_CONTEXT and rng.random() < .47:
            viewpoint = ROLE_CONTEXT[role][sentiment_index]
        if re.search(r"\bhopes\b", viewpoint, re.I):
            emotion = Emotion.HOPE
        elif re.search(r"\b(?:alarmed|concerned|worries)\b", viewpoint, re.I):
            emotion = Emotion.FEAR
        else:
            emotion = Emotion.UNCLEAR
        result.append(dict(event_id=event_id, person_category=role.value,
                           sentiment=SENTIMENTS[sentiment_index].value, reaction=viewpoint,
                           emotion=emotion.value, emotion_method="simulated",
                           platform=PLATFORM, url=None, simulated=True,
                           posted_at=stamp(clock + timedelta(seconds=20 * index))))
    return tuple(reversed(result))


def matching(event, since, until, platform, person):
    if platform not in {None, PLATFORM}:
        return []
    return [reaction for reaction in examples(event["id"], event["title"], event["occurred_at"])
            if since <= reaction["posted_at"] <= until and
            (person is None or reaction["person_category"] == person)]


def simulate_snapshot(data, hours, platform, person, selected_id=None, *, include_archived=False):
    clock = now()
    since, until = stamp(clock - timedelta(hours=hours)), stamp(clock)
    visible = []
    for event in data["events"]:
        rows = matching(event, since, until, platform, person)
        event["emotions"] = {}
        for row in rows:
            event["counts"][row["sentiment"]] += 1
            emotion = row["emotion"]
            event["emotions"][emotion] = event["emotions"].get(emotion, 0) + 1
        event["total"] = len(rows)
        event["pending"] = 0
        event["platforms"] = {PLATFORM: len(rows)} if rows else {}
        if include_archived or rows or event["occurred_at"] >= since or event["id"] == selected_id:
            visible.append(event)
    data["events"] = visible
    data["reaction_mode"] = "simulated"
    return data


def simulated_reactions(event, hours, platform, person, limit=20):
    clock = now()
    return matching(event, stamp(clock - timedelta(hours=hours)), stamp(clock), platform, person)[:limit]
