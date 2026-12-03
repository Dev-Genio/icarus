from .news import COUNTRY_LABELS, COUNTRY_NAMES

PAGE_SIZES = {10, 20, 50}


def story_country(location):
    if not location:
        return None
    country = COUNTRY_NAMES.get(location.rsplit(",", 1)[-1].strip().casefold())
    return COUNTRY_LABELS.get(country, country)


def story_page(events, *, topic, country, reactions, page, page_size):
    countries = set()
    tags = set()
    filtered = []
    for event in events:
        if topic and topic not in event["topics"]:
            continue
        place = story_country(event["location"])
        if place:
            countries.add(place)
        tags.update(event.get("tags", []))
        country_matches = (country == "all" or (country == "known" and bool(place))
                           or (country == "unknown" and not place) or country == place)
        reaction_matches = reactions == "all" or (reactions == "with") == bool(event["total"])
        if country_matches and reaction_matches:
            filtered.append(event)
    total = len(filtered)
    pages = max(1, (total + page_size - 1) // page_size)
    page = min(page, pages)
    offset = (page - 1) * page_size
    return {
        "events": filtered[offset:offset + page_size],
        "page": page,
        "page_size": page_size,
        "pages": pages,
        "total": total,
        "countries": sorted(countries, key=lambda name: (name.casefold(), name)),
        "tags": sorted(tags, key=lambda name: (name.casefold(), name)),
    }
