import re
from urllib.parse import urlsplit


PUBLISHER_ACCOUNTS = {
    "bbc": ("bbcnews", "bbcworld", "bbcsport"),
    "guardian": ("theguardian", "guardiannews", "guardiansport", "guardianfootball"),
    "theguardian": ("guardian", "guardiannews", "guardiansport", "guardianfootball"),
    "reuters": ("reutersworld", "reuterssports"),
    "associatedpress": ("ap", "apnews", "apsports"),
    "aljazeera": ("ajenglish", "aljazeeraenglish"),
}
STORY_ACCOUNTS = {
    "arsenal": ("arsenal", "arsenalfc"),
    "chelsea": ("chelseafc",),
    "liverpool": ("lfc", "liverpoolfc"),
    "manchester united": ("manutd", "manchesterunited"),
    "manchester city": ("mancity",),
    "ac milan": ("acmilan",),
    "inter milan": ("inter", "intermilan"),
    "juventus": ("juventusfc", "juventusfces", "juventusfcen"),
    "bcci": ("bcci",),
    "icc": ("icc",),
}
ORG_MARKER = re.compile(r"\b(?:fc|sc|club|team|official|police|ministry|department|university|association|federation)\b", re.I)


def account_key(value):
    return "".join(re.findall(r"[^\W_]+", value.casefold()))


def host_name(url):
    try:
        return (urlsplit(url or "").hostname or "").removeprefix("www.").lower()
    except ValueError:
        return ""


def source_owned(event, post):
    author = (post.get("author_name") or "").strip()
    names = [author]
    try:
        account = urlsplit(post.get("url") or "")
        segments = account.path.strip("/").split("/")
        if account.hostname in {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}:
            if len(segments) >= 3 and segments[1] == "status" and segments[0] != "i":
                names.append(segments[0])
        elif account.hostname in {"bsky.app", "www.bsky.app"} and len(segments) >= 4 and segments[0] == "profile":
            names.append(segments[1])
    except ValueError:
        pass
    handles = {account_key(name) for name in names if name}
    if not handles:
        return False
    publishers = {account_key(event["publisher"] or "")} if "publisher" in event.keys() else set()
    host = host_name(event["url"]) if "url" in event.keys() else ""
    if host:
        domain = host.split(".")
        brand = domain[-3] if len(domain) >= 3 and domain[-2] in {"co", "com", "org", "net"} else domain[-2] if len(domain) >= 2 else ""
        publishers.update((account_key(brand), account_key(host)))
    publisher_accounts = publishers | {alias for name in publishers for alias in PUBLISHER_ACCOUNTS.get(name, ())}
    if handles & {name for name in publisher_accounts if len(name) >= 3} or (host and host in names):
        return True

    headline = event["title"] or ""
    for organization, aliases in STORY_ACCOUNTS.items():
        if handles.intersection(aliases) and re.search(rf"\b{re.escape(organization)}\b", headline, re.I):
            return True
    if not (ORG_MARKER.search(author) or post.get("author_verified_type") in {"business", "government"}):
        return False
    label = re.sub(r"\b(?:official|official account)\b", "", author, flags=re.I).strip(" @")
    if len(account_key(label)) < 5:
        return False
    return bool(re.search(rf"\b{re.escape(label)}\b", headline, re.I))
