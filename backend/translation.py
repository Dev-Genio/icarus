import logging
import os
from threading import Lock

from .model import DEFAULT_MODEL_URL, Qwen
from .store import database

LANGUAGES = {
    "en": "English", "hi": "Hindi", "ta": "Tamil", "es": "Spanish", "fr": "French",
    "bn": "Bengali", "te": "Telugu", "mr": "Marathi", "de": "German", "pt": "Portuguese",
    "ja": "Japanese", "zh-Hans": "Simplified Chinese",
}
TRANSLATING = Lock()


def translate_titles(path, language, ids, reports=False):
    with database(path) as db:
        slots = ",".join("?" for _ in ids)
        titles = list(dict.fromkeys(row[0] for row in db.execute(
            f"SELECT title FROM events WHERE id IN ({slots})", ids)))
        if reports:
            titles.extend(row[0] for row in db.execute("""
                SELECT title FROM event_reports WHERE event_id = ?
                ORDER BY reported_at DESC LIMIT 7
            """, (ids[0],)))
        titles = list(dict.fromkeys(titles))[:8]
        if not titles:
            return {"translations": {}, "status": "ready"}
        cached = dict(db.execute(
            f"SELECT original, translated FROM title_translations WHERE language = ? "
            f"AND original IN ({','.join('?' for _ in titles)})", (language, *titles)).fetchall())
    pending = [title for title in titles if title not in cached]
    result = {"translations": cached, "status": "ready"}
    if not pending:
        return result
    url = os.environ.get("PPI_MODEL_BASE_URL", DEFAULT_MODEL_URL)
    if not url:
        return result | {"status": "unavailable"}
    if not TRANSLATING.acquire(blocking=False):
        return result | {"status": "busy"}
    try:
        model = Qwen(url)
        model.timeout = min(model.timeout, 35)
        translated = model.translate_headlines(pending, LANGUAGES[language])
        translations = dict(zip(pending, translated, strict=True))
        with database(path) as db:
            db.executemany("INSERT OR IGNORE INTO title_translations VALUES (?, ?, ?)",
                           [(language, original, value) for original, value in translations.items()])
        return {"translations": cached | translations, "status": "ready"}
    except (OSError, ValueError, KeyError) as exc:
        logging.info("Headline translation: %s", type(exc).__name__)
        return result | {"status": "unavailable"}
    finally:
        TRANSLATING.release()
