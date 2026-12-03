import random
from datetime import timedelta

from .emotions import Emotion, expressed_emotion
from .store import Person, now, save_event, save_reaction, stamp

# Fictional scenarios used to exercise filtering and map interaction.
SCENARIOS = [
    ("nyc-transit", "New York approves overnight subway expansion", "Society", "New York, United States", 40.71, -74.01,
     "A proposal to expand overnight subway frequency passed a city funding vote. Riders are discussing shorter waits, while others raised questions about staffing and the cost of running more trains.",
     324, (62, 24, 14), 2,
     ["Extra trains after midnight would make my commute home much easier.", "The vote passed. The service schedule is still pending.", "They need to address staffing before they promise more trains."]),
    ("london-rates", "Bank of England holds interest rates steady", "Markets", "London, United Kingdom", 51.51, -0.13,
     "The central bank kept its policy rate unchanged. Online discussions focused on borrowing costs and the timing of possible cuts.",
     258, (23, 42, 35), 3,
     ["A steady rate gives our business some breathing room.", "The next inflation release will tell us more.", "This keeps mortgage payments high for even longer."]),
    ("brussels-ai", "EU lawmakers advance AI transparency rules", "Politics", "Brussels, Belgium", 50.85, 4.35,
     "A committee backed new disclosure requirements for AI systems, sending the proposal to the next stage of debate.",
     196, (48, 23, 29), 4,
     ["Clear disclosures would make these tools easier to trust.", "The committee vote is only one step.", "Small developers will struggle with the reporting burden."]),
    ("tokyo-rail", "Tokyo unveils plans for airport rail upgrades", "Society", "Tokyo, Japan", 35.68, 139.69,
     "Transport officials outlined rail upgrades aimed at reducing airport travel times and easing congestion.",
     164, (68, 22, 10), 5,
     ["A faster airport connection would make a real difference.", "Construction dates haven't been announced.", "Weekend disruptions are going to be a problem."]),
    ("delhi-energy", "India launches a new phase of rooftop solar grants", "Climate", "New Delhi, India", 28.61, 77.21,
     "The latest funding round prioritizes household installations and lower-income applicants.",
     143, (54, 25, 21), 6,
     ["The grant could finally bring the cost within reach.", "I want to see the eligibility rules first.", "The paperwork still sounds difficult for renters."]),
    ("sf-keynote", "Developers react to a live AI keynote", "Technology", "San Francisco, United States", 37.77, -122.42,
     "A live product keynote introduced a new set of developer tools. Viewers discussed pricing, access, and early demos.",
     211, (45, 30, 25), 7,
     ["The demo could save hours of setup time.", "There was no release date in the presentation.", "The pricing makes it hard for small teams."]),
    ("sao-transit", "São Paulo begins weekend electric bus trial", "Climate", "São Paulo, Brazil", -23.55, -46.63,
     "Transit operators began trialling electric buses on selected weekend routes.",
     94, (64, 21, 15), 12,
     ["Quieter buses would be great for our street.", "The trial covers two routes for now.", "The trial should start in more underserved areas."]),
    ("sydney-housing", "Sydney council releases a housing supply proposal", "Politics", "Sydney, Australia", -33.87, 151.21,
     "A draft planning proposal would allow more homes near existing transit corridors.",
     88, (31, 24, 45), 28,
     ["More apartments near stations would help.", "This is still open for consultation.", "The proposal leaves out much-needed infrastructure."]),
]


def seed(db):
    if db.execute("SELECT 1 FROM events LIMIT 1").fetchone():
        return
    clock = now()
    for key, title, category, location, lat, lon, summary, count, weights, age, quotes in SCENARIOS:
        occurred = clock - timedelta(hours=age)
        save_event(db, dict(id=key, title=title, category=category, location=location, lat=lat, lon=lon,
                            summary=summary, url=None, publisher="Sample live stream" if key == "sf-keynote" else "Sample headline",
                            occurred_at=stamp(occurred), query=title))
        randomizer = random.Random(key)
        duration = 4 if age >= 12 else age
        sentiments = ("positive", "neutral", "negative")
        for index in range(count):
            sentiment = randomizer.choices(sentiments, weights)[0]
            person = randomizer.choices(list(Person), (39, 23, 6, 4, 14, 4, 10))[0]
            quote = quotes[sentiments.index(sentiment)]
            save_reaction(db, dict(
                platform=randomizer.choices(("reddit", "x"), (55, 45))[0], analysis_method="sample",
                source_id=f"{key}-{index}", event_id=key, person_category=person, sentiment=sentiment,
                reaction=quote, emotion=expressed_emotion(quote) or Emotion.UNCLEAR, url=None,
                posted_at=stamp(occurred + timedelta(seconds=randomizer.randrange(duration * 3600))),
            ))
