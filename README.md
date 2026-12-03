# Icarus

Icarus is a local dashboard for exploring how public discussions react to global news and live events. Select a marker on the rotatable globe or a story in the event list. Filter the globe and newest-first event list by topic, including Politics, Influencers, Military & War, Pop Culture, Markets, and Technology. Every event has a shareable `/events/{id}` link, a publication or occurrence time, and a Sources tab. The person-type, platform, and time filters apply to sentiment counts and the reaction feed.

## Run with live headlines

Use Python 3.11+ and Node.js 20.19+ or 22.12+.

```sh
npm --prefix frontend ci
npm --prefix frontend run build
python3 -m backend.server
```

Open [Icarus](http://127.0.0.1:8000). Public news feeds include BBC News, The Guardian, Le Monde, Al Jazeera English, DW English, UN News, and Tubefilter, with Federal Reserve and ECB releases for Markets. USGS supplies earthquake occurrence times and coordinates. These sources work without API keys or ML packages.

The collector places events on the globe using explicit geographic references in headlines and summaries. Markers are approximate. Headlines with ambiguous or unrecognized locations stay in the list. Place coordinates come from public-domain [Natural Earth populated places](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-populated-places/) and country centroids use Natural Earth boundaries distributed by [world-atlas](https://github.com/topojson/world-atlas). Both projections draw their land and borders from the same simplified [Natural Earth Admin 0 Countries, India point of view](https://www.naturalearthdata.com/blog/admin-0-countries-point-of-views/) dataset (v5.1.1). This depicts India’s claimed boundaries as shown on the [Survey of India political map](https://surveyofindia.gov.in/pages/political-map-of-india).

## Backfill news and public reactions

```sh
python -m backend.backfill --days 7
python -m backend.backfill --india --days 7
```

The backfill reads regional and topic-specific publisher feeds and finds matching public discussion threads. Use `--news-only` or `--reactions-only` to run one part. Results are added to the live database with their original timestamps. Select **Last 7 days** to see them in the dashboard. Historical coverage depends on each source's retention and available discussions.

The India backfill covers national feeds from The Hindu, Indian Express, Hindustan Times, NDTV, News18, and India Today, plus local feeds for six cities and Tamil Nadu, Kerala, and Telangana. EastMojo, Northeast Now, Hub News, Kashmir Life, and Odisha TV extend regional coverage. Hindi, Tamil, and Malayalam news feeds run alongside cricket feeds from Hindustan Times and ESPNcricinfo, plus Bollywood, technology, markets, and conservation sources. The same feeds are part of live collection.

Local Qwen classifies each news event from its headline and publisher summary. Publisher feed labels and headline rules provide provisional topics while events are queued. The live worker fills missing topics automatically, and **Source status → Qwen news topics** shows progress. Run `python -m backend.categorize` to process the stored backlog in one pass.

The globe shows events with a location and at least one reaction under the active filters. The location worker uses Qwen to review unmapped headlines, prioritizing events with reactions. It looks up city, regional, and country coordinates locally. Run `python -m backend.geolocate --reacted-only` to backfill the events that already have reactions.

Events can appear under multiple topic filters. The search field searches stored headlines, summaries, publishers, places, and related report titles across the archive. Results stay newest first, and the time range still controls reaction counts while searching.

Use `python3 -m backend.server --demo` for fictional scenarios and reactions without an internet connection. For React development, keep the Python server running and use `npm --prefix frontend run dev`.

## Public reactions and simulation

Install `vaderSentiment` (included in `requirements-collector.txt`) to collect real public reactions without a model server. Icarus gets public replies from Bluesky, Hacker News, Lemmy and Beehaw, PieFed, Mastodon, and Lobsters, plus linked discussion posts from Bogleheads and the public TradingQ&A, Privacy Guides, Ubuntu, Mozilla, and OpenStreetMap Discourse feeds. Additional Lemmy communities cover Canada and New Zealand. It connects discussions to news through the original article URL or a linked report. Federated duplicates are counted once per event. Each post links back to its source. VADER scores the tone of the text, and person categories remain unknown unless the post explicitly states a recognized role. Coverage depends on available article matches. Individually verified Reddit and X posts can appear as a **Curated sample**, with a paraphrase, manual sentiment label, and the available publication date. Authenticated search remains available. For public permalinks, Icarus can read X posts through the official oEmbed endpoint and verify Reddit discussion links through Reddit Embeds. It discovers links in publisher pages during Playwright enrichment. X posts can become reactions after the model checks that they discuss the event. Reddit embeds that expose no dated comment body remain under **Sources → Public discussions**. Reddit ended its public RSS feeds on November 13, 2026.

```sh
python -m pip install vaderSentiment==3.3.2
python -m backend.server --simulate-reactions
```

The **Reaction data** selector toggles between **Real reactions** and **Simulated reactions**. Counts and feeds follow the selected view. Simulated examples stay out of the live reaction database. Qwen can review real public reactions in either server configuration. Start the server without the flag to display only real reactions.

The model worker also searches public Lemmy discussions for recent news with no collected reactions. For India-focused events it also checks publisher threads on Bluesky, including The Hindu and Scroll. Qwen checks that candidate threads cover the same development before the collector imports their public replies. India collection also scans public Mastodon tags such as `#India`, `#IndianPolitics`, `#Cricket`, and `#Bollywood`. Use `python -m backend.discussion_search --event EVENT_ID` to run the search for a specific event, with optional `--query` to choose the search phrase. Curated samples with only a confirmed publication date appear in day-based filters.

To add public permalinks to a known event, run:

```sh
python -m backend.public_links --event EVENT_ID 'https://x.com/HANDLE/status/POST_ID' 'https://www.reddit.com/r/SUB/comments/POST_ID/'
```

When `OPENAI_API_KEY` is exported from `.env`, Icarus uses OpenAI Decisions to label reactions, classify news topics, identify the country for unmapped events, and match public discussion threads to events. The location worker uses the existing country coordinates and keeps any stored city or regional location. Existing reviewed reactions keep their sentiment and role labels while the worker fills in missing emotions. An empty `PPI_MODEL_BASE_URL` disables the remaining local Qwen workflows, including generated article and stream summaries. [OpenAI Decisions documentation](https://developers.openai.com/api/docs/guides/decisions)

## Connect additional sources and reaction analysis

OpenAI Decisions defaults to 60 attempted requests per UTC day and five per UTC hour, shared across workers and manual backfills that use the same SQLite database. Topic, location, and story-grouping requests together can use up to 12 of the daily requests and one per hour under the defaults. Automatic paid topic and location review focuses on articles with recent reactions. Publisher feeds and URL-matched public reactions keep collecting when the cap is reached. Reactions that require paid relevance checks can be delayed until budget is available.

Set `PPI_DECISIONS_DAILY_CALLS`, `PPI_DECISIONS_HOURLY_CALLS`, and `PPI_DECISIONS_DAILY_NEWS_CALLS` in the collector's environment to tune these limits. Set the daily or hourly limit to zero to pause paid Decisions calls. The limits count attempts, including timeouts, and usage from other installations or API clients is outside this collector's budget.

Python 3.11 is recommended for the live dependencies. Install FFmpeg for stream collection, then install the Python extras and Chromium.

```sh
python3.11 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-collector.txt
python -m playwright install chromium
cp .env.example .env
```

Populate only the source settings you intend to use. Load the values into the process environment and start live mode.

```sh
set -a
source .env
set +a
python -m backend.server --live
```

Before publishing the dashboard, set `PPI_PUBLIC_URL` to its public origin, for example `https://icarus.example`. Icarus uses that origin in canonical links and advertises `/sitemap.xml` in `/robots.txt`. The sitemap includes the dashboard, privacy page, and canonical stories with linked public reactions. Local and demo pages opt out of indexing. Agents can start at `/llms.txt` for public JSON API examples or `/feed.xml` for the complete paginated public story archive. The feed includes reports, tags, locations, public discussion links, and collected reactions. Follow the Atom `next` link to retrieve older pages.

### Publish dashboard data to Neon

Set `DATABASE_URL` in the server's `.env` to a TLS-enabled Postgres connection string and load it as above.
Use `python -m backend.server --live --publish-neon` to publish the existing SQLite data once.
Live mode publishes again about once a minute. Each publication replaces the previous view in one transaction.
Run only one installation as the publisher for a given Neon database.

Run `python -m backend.server --live --read-only` with the same hosted database to serve the dashboard without running collection jobs. The dashboard, stories, search, linked event pages, and public reactions use the published data. SQLite remains the collector's working store and also holds visitor analytics on the server that receives them. The publication excludes credentials, raw model inputs, and visitor identifiers.

### Vercel

Deploy the repository root. Vercel builds the static dashboard from `frontend` and runs the routes in `api/index.py` as a Python Function. The collector keeps running separately with its existing SQLite database and Neon publisher.

Provision a restricted connection with `python -m backend.hosted_analytics /path/to/private-credential-file` using the Neon owner connection as `DATABASE_URL`. Set the resulting connection string as `ICARUS_DATABASE_URL` in Vercel's server-side environment. This role reads published events and writes consented analytics for the hosted site. Existing local analytics stay in SQLite. Set `ICARUS_DETAILED_REACTIONS=1` if the collector uses detailed reaction classification with OpenAI Decisions or Qwen, so the hosted site keeps the same review threshold without needing the OpenAI key.

The private visitor dashboard is at `/stats`. Set a randomly generated password of at least 32 characters as the server-side `ICARUS_STATS_PASSWORD`. Sessions expire after eight hours. Signing out revokes the session, and changing the password invalidates all existing sessions. Existing hosted databases need the `stats_sessions` table in `icarus_metrics` with SELECT, INSERT, and DELETE access for the Vercel role.

Launch-alert email signups are stored in the private `icarus_metrics.launch_alert_signups` table. The Vercel role only needs INSERT access to this table. Signup does not send an email.

The authenticated Launch signups tab uses `ICARUS_SIGNUPS_DATABASE_URL` on Vercel. Set it to a separate PostgreSQL role with schema USAGE and SELECT on `icarus_metrics.launch_alert_signups` only. The public signup endpoint continues to use the insert-only role.

- **Search and article extraction.** Set `BRAVE_API_KEY` to supplement publisher feeds with Brave News Search. When Qwen is connected, Playwright reads accessible article text for event enrichment. The collector uses feed or search descriptions when article text is unavailable. Set `PPI_PLAYWRIGHT=0` to use descriptions only.
- **Reddit and X.** Supply a valid Reddit OAuth token with read access and an X bearer token with recent-search access. The collector samples Reddit discussions and public X posts for each recent event. Brave Web Search also helps discover Reddit discussions. Replace the Reddit token when it expires.
- **Qwen in LM Studio.** Load a local Qwen model such as `qwen/qwen3.5-9b`. The collector checks `http://127.0.0.1:1234/v1/models` and selects a Qwen model. Change the address with `PPI_MODEL_BASE_URL`, pin an identifier with `PPI_MODEL_ID`, or set `PPI_MODEL_API_KEY` if LM Studio requires an API token. An empty `PPI_MODEL_BASE_URL` disables model calls. `PPI_MODEL_TIMEOUT_SECONDS` sets the model API’s idle timeout. Qwen enriches headlines and reviews matching public reactions using JSON schema output. Headlines and baseline sentiment remain available while the model is offline. Clear `OPENAI_API_KEY` to route detailed reaction review, discussion matching, story grouping, and public social collection and backfills through the local Qwen server. This reuses the OpenAI Decisions questions and answer choices without using the paid request budget.
- **Headline translations.** On macOS, run `bash ops/macos/install-translation-models.sh "/Library/Application Support/Icarus/.venv" "/Library/Application Support/Icarus/translation-models"` to install the offline [Helsinki-NLP OPUS-MT models](https://huggingface.co/Helsinki-NLP/opus-mt-en-mul). Set `PPI_TRANSLATION_MODEL_DIR` to that model folder in the collector's environment. The collector translates up to 12 recent story and report headlines per language every 10 minutes and publishes the results to Neon. The local and hosted dashboards use the same translation cache and show original headlines when translations are missing. Model setup downloads dependencies and weights. Inference runs on the Mac without an API key or a network connection.
- **Live video.** Set `PPI_STREAMS` to an operator-controlled JSON file such as the example below. Each entry represents one ongoing event, with a unique ID per event. Use a trusted direct HTTP(S) media URL, such as HLS. FFmpeg extracts a bounded clip and sample frames. Whisper transcribes the audio locally, and Qwen summarizes the clip using the transcript and frames.

```json
[
  {
    "id": "city-transport-briefing",
    "title": "City transport briefing",
    "category": "Society",
    "context": "The briefing is taking place in New York City.",
    "url": "https://your-broadcaster.example/briefing.m3u8",
    "source_url": "https://your-broadcaster.example/briefing"
  }
]
```

Headlines are polled every 10 minutes by default. Public reactions run on a separate 10-second schedule, and deeper Reddit and X discovery runs every minute. Each worker runs one pass at a time. Set `--interval` to change the headline interval, `--poll-ttl` to change the 20-second timeout for headline and fast reaction polls, or `--collect-once` for a single pass. The browser polls the dashboard and opened reaction feeds every 10 seconds with a 20-second request timeout and waits for each request to finish. Local model analysis retains its separate schedule and timeout. Live data persists in `data/live.sqlite3`. The default server binds only to loopback. Open the mode indicator in the header to see source status.

## Regional trends and article keywords

Icarus reads the public Google Trends RSS editions every 10 minutes, including India, selected Indian states, and country editions across continents. Each edition contributes its latest queries from the last 24 hours and the related publisher reports supplied by Google. Use `PPI_TREND_REGIONS` to override the comma-separated region codes. The region describes where people searched. Article locations come from the reporting.

Choose a topic to see regional searches linked to reporting in that topic. Click a keyword to filter the news further. Open an event’s Keywords tab for article tags, the latest observed search volume bucket by region, and the previous bucket when it changed. Related reports have their own tags under Sources. Search volume describes the query and region. It is independent of the article’s reactions. Trend reports without a publisher timestamp show when Icarus first found them.

## Display language

Use the language selector under View filters for English, Hindi, Tamil, Spanish, or French. The setting is saved in the browser and localizes dashboard controls and dates. Headlines and report titles are displayed in their original language.

## Search news from Python or an agent

Set `PPI_SEARXNG_URL` to a [SearXNG instance with JSON output enabled](https://docs.searxng.org/dev/search_api.html). Call `backend.news_search.search_news(query, days=7, limit=20)` from Python or run the CLI for JSON output. Search-driven backfills import results with a usable publication timestamp.

```sh
python -m backend.news_search 'flooding in Queensland' --days 7
python -m backend.backfill --news-only --days 7 --query 'flooding in Queensland'
```

Agents can also use the community [SearXNG MCP server](https://github.com/knuckles-team/searxng-mcp). [DDGS](https://github.com/deedy5/ddgs) offers a Python `news()` method for quick experiments. [Trafilatura](https://trafilatura.readthedocs.io/en/latest/usage-python.html) extracts article text and metadata from the URLs search returns.

## Reaction records

Icarus shows source-post tone, reaction tone, event or source-post stance, and expressed emotion as distinct labels. The Decisions request includes the public author name when available for role review. Nationality, residence, and political leaning describe explicit claims in the reaction. The API returns these fields in `decision_context`. The live worker reprocesses older reactions.

Story grouping uses Decisions to check whether reports cover the same development. A grouped event keeps its publisher links under **Sources** and counts a public reaction once per story. Person and entity tags connect separate developments and can filter the dashboard. Existing event URLs resolve to their grouped story.

## Site analytics

Run `python -m backend.analytics --days 7` to read the local report, or use `--db` for a different SQLite file. Required Only retains the theme and sends a random browser ID for the distinct-browser count across the selected UTC dates. The masthead shows today’s distinct browsers using India Standard Time and an estimated lifetime distinct count, seeded from retained data. A deliberate non-English display-language choice also saves that language and browser time zone under `required_only_preferences`. All adds visit counts, page loads, visible time, inbound referrer domains, browser languages, time zones, viewport classes, and counts for selected controls. Language, cookie settings, and the privacy policy are in the footer.

Run `python -m backend.social_backfill --days 7` with the configured Decisions API key to check related publisher reports and a daily sample of events for X embeds. A reaction counts only after X oEmbed returns text for the same post ID, its timestamp is within the window, and the relevance check passes. A `--manifest` JSON file can supply extra related articles and public-search Reddit threads keyed by event ID. Reddit entries use `url`, `title`, and an ISO `date`. Verified threads appear under Sources and only independently verified reaction records affect sentiment totals.

The live server also runs a public Reddit and X worker on a 60-second interval with a 150-second timeout and no overlapping runs. It checks recent events and related articles for social links, looks up additional links through public search, and revisits eligible events as reports arrive. If configured, `PPI_SEARXNG_URL` or `BRAVE_API_KEY` supplies indexed search; otherwise the worker uses public search pages and RSS results. Reddit comment permalinks come from visible public thread pages or indexed results. Each comment requires its own Reddit embed with the expected thread, comment ID, body, and date, followed by an event relevance check. When Reddit rate-limits embeds, the worker saves pending permalinks and reschedules verification using the server's retry delay or a 15-minute fallback. Reddit discussion links stay separate from reaction totals. **Source status** reports availability and inserts.

Run `python -m backend.public_social --days 7 --limit 50` for a larger automatic pass, or use `--manifest` to provide surfaced public permalinks. The manifest maps event IDs to objects with optional `links` and `comments` arrays. The worker and command share a database lock.

For individual Reddit comments found in public search, run `python -m backend.reddit_backfill --days 7 --manifest comments.json`. The manifest maps each event ID to an array of comment permalinks. The importer checks the comment ID, parent thread, body, and publication timestamp in Reddit's public comment embed before reviewing relevance and counting the reaction. It uses the configured Decisions API and needs no Reddit login.

`GET /api/dashboard` returns event aggregates. `GET /api/events/{id}/reactions` returns up to 20 recent reaction records by default. Use `limit=60` for the longer view shown in the dashboard. Both accept `hours` (6, 24, 72, 168), `platform` (bluesky, hacker_news, lemmy, piefed, mastodon, lobsters, bogleheads, discourse, reddit, x), and `person` (one of the roles below). With simulation enabled, add `reactions=simulated` to request generated examples.

```json
{
  "event_id": "news-example",
  "person_category": "affected_participant",
  "sentiment": "positive",
  "reaction": "The change would shorten their commute.",
  "platform": "reddit",
  "posted_at": "2026-12-03T08:00:00+00:00",
  "url": null
}
```

Person categories are `affected_participant`, `industry_professional`, `journalist`, `public_official`, `researcher`, `member_of_public`, and `unknown`. Roles use explicit evidence in the post. Neutral includes mixed, unclear, and factual reactions. Markers use approximate city or country coordinates, and events without a clear location stay in the list. Counts describe the sampled posts. They do not measure the general population or establish a causal relationship.

Qwen scores the author's stance toward the event using the headline, summary, and available discussion context. The Reactions tab shows the subject and reason for each reviewed label. Unrelated replies are excluded. Reactions awaiting review are visible and only reviewed or curated labels contribute to the sentiment breakdown. To review a specific event, run `python -m backend.sentiment --event EVENT_ID`.

### Chrome reactions and the local operations dashboard

With the current Mac collector installed and Qwen available in LM Studio, run
`./ops/macos/install-chrome-bridge.sh` from a terminal in the logged-in Mac user account.
It starts a loopback-only LaunchAgent and prints the extension folder. In Chrome, open
`chrome://extensions`, enable Developer mode, and select **Load unpacked** with that
folder. Use the Chrome profile signed in to Reddit and X.

The extension checks Icarus-provided targets in batches of up to five tabs, with at least
five seconds between batch starts. It includes relevant X trending hashtags and backs
off an affected site for five, 15, then 45 minutes on repeated visible access limits. It sends
reactions to the local collector for Qwen review. Chrome keeps its site cookies within
the profile. The bridge generates its own local token at install time.

Open [Icarus Operations](http://127.0.0.1:18746/console) for collection, translations,
scraping, and Qwen timing. The dashboard refreshes every five seconds. Its Qwen generation
estimate uses the streamed output window, with full-request throughput and latency shown
separately. The dashboard and Chrome extension run on the Mac.
