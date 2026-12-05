import logging
import os
import re
from datetime import timedelta
from pathlib import Path

from .store import database, now, source_state, stamp

LANGUAGES = {
    "en": ("en", "eng"), "hi": ("hi", "hin"), "ta": ("ta", "tam"),
    "es": ("es", "spa"), "fr": ("fr", "fra"), "bn": ("bn", "ben"),
    "te": ("te", "tel"), "mr": ("mr", "mar"), "de": ("de", "deu"),
    "pt": ("pt", "por"), "ja": ("ja", "jpn"), "zh-Hans": ("zh", "cmn_Hans"),
}
SOURCE = "Headline translations"
BATCH_SIZE = 12
RECENT_TITLES = """
    SELECT id AS event_id, title, occurred_at AS seen_at FROM events WHERE occurred_at >= ?
    UNION ALL
    SELECT event_id, title, reported_at AS seen_at FROM event_reports WHERE reported_at >= ?
"""


class OpusModel:
    def __init__(self, directory):
        from ctranslate2 import Translator
        from sentencepiece import SentencePieceProcessor

        self.model = Translator(str(directory), device="cpu", compute_type="int8", intra_threads=2)
        self.source = SentencePieceProcessor(model_file=str(directory / "source.spm"))
        self.target = SentencePieceProcessor(model_file=str(directory / "target.spm"))

    def translate(self, titles, prefix=None):
        if not titles:
            return []
        tokens = [[*self.source.encode(title, out_type=str), "</s>"] for title in titles]
        if prefix:
            tokens = [[f">>{prefix}<<", *pieces] for pieces in tokens]
        results = self.model.translate_batch(tokens, beam_size=4, no_repeat_ngram_size=3, max_decoding_length=120)
        return [self.target.decode(result.hypotheses[0]).strip() for result in results]


ENGLISH_FUNCTION_WORDS = set("a an and after as at before by for from has have in is of on over the to under was were will with".split())
ENGLISH_HEADLINE_VERBS = set(
    "asks approves announces bans blocks confirms demands denies faces finds launches orders passes plans "
    "rejects reports says seeks signs stops urges warns wins".split()
)


def already_english(title):
    # A transliterated work or person's name can dominate language detection.
    # Check the headline clause independently and retain the complete original.
    clause = title.rsplit(":", 1)[-1].strip()
    if not clause.isascii():
        return False
    words = re.findall(r"[a-z]+", clause.casefold())
    return (len(words) >= 5 and any(word in ENGLISH_HEADLINE_VERBS for word in words)
            and sum(word in ENGLISH_FUNCTION_WORDS for word in words) >= 2)


class LocalTranslator:
    def __init__(self, directory):
        from langid import classify

        self.classify = classify
        self.directory = directory
        self.english = {}
        self.source_languages = {}
        self.to_english = None
        self.from_english = None

    def translate(self, titles, language):
        source_code, target_tag = LANGUAGES[language]
        for title in titles:
            if title not in self.source_languages:
                self.source_languages[title] = "en" if already_english(title) else self.classify(title)[0]
        pending = [title for title in titles if self.source_languages[title] != source_code]
        english_needed = [title for title in pending if title not in self.english
                          and self.source_languages[title] != "en"]
        if english_needed:
            if self.to_english is None:
                self.to_english = OpusModel(self.directory / "mul-eng")
            english = self.to_english.translate(english_needed)
            self.english.update(zip(english_needed, english, strict=True))
        english_titles = [self.english.get(title, title) for title in pending]
        if english_titles and language != "en":
            if self.from_english is None:
                self.from_english = OpusModel(self.directory / "eng-mul")
            values = self.from_english.translate(english_titles, target_tag)
        else:
            values = english_titles
        translations = dict(zip(pending, values, strict=True))
        return [translations.get(title, title) or title for title in titles]


def collect_translations(path):
    models = os.environ.get("PPI_TRANSLATION_MODEL_DIR")
    if not models:
        return
    translator = None
    cutoff = stamp(now() - timedelta(days=7))
    with database(path) as db:
        db.execute(f"""
            DELETE FROM nmt_title_translations WHERE original NOT IN (
                SELECT title FROM ({RECENT_TITLES}) AS recent
            )
        """, (cutoff, cutoff))
    completed = 0
    for language in LANGUAGES:
        with database(path) as db:
            titles = [row["title"] for row in db.execute(f"""
                WITH recent AS ({RECENT_TITLES})
                SELECT title FROM recent
                WHERE title <> '' AND NOT EXISTS (
                    SELECT 1 FROM nmt_title_translations WHERE language=? AND original=recent.title
                )
                GROUP BY title ORDER BY MAX(EXISTS (
                    SELECT 1 FROM reactions WHERE event_id=recent.event_id AND analysis_method <> 'excluded'
                )) DESC, MAX(seen_at) DESC, title LIMIT ?
            """, (cutoff, cutoff, language, BATCH_SIZE))]
        if not titles:
            continue
        try:
            if translator is None:
                translator = LocalTranslator(Path(models))
            translated = translator.translate(titles, language)
        except (ImportError, OSError, RuntimeError, ValueError) as error:
            logging.warning("Headline translation failed for %s (%s).", language, type(error).__name__)
            with database(path) as db:
                source_state(db, SOURCE, "degraded", "Translation batch failed. Untranslated headlines will be retried.")
            return
        with database(path) as db:
            db.executemany("INSERT OR IGNORE INTO nmt_title_translations VALUES (?, ?, ?)",
                           ((language, title, value) for title, value in zip(titles, translated, strict=True)))
        completed += len(titles)
    with database(path) as db:
        source_state(db, SOURCE, "connected", f"Prepared {completed} headline translations this cycle.")


def cached_translations(db, language, titles):
    titles = tuple(dict.fromkeys(titles))
    if not titles:
        return {}
    if getattr(db, "postgres", False):
        access = db.execute("""
            SELECT has_table_privilege(to_regclass('icarus.nmt_title_translations'), 'SELECT') AS readable
        """).fetchone()
        if not access["readable"]:
            return {}
    translations = {title: title for title in titles if language == "en" and already_english(title)}
    titles = tuple(title for title in titles if title not in translations)
    for start in range(0, len(titles), 200):
        batch = titles[start:start + 200]
        slots = ",".join("?" for _ in batch)
        rows = db.execute(f"""
            SELECT original, translated FROM nmt_title_translations
            WHERE language=? AND original IN ({slots})
        """, (language, *batch))
        translations.update((row["original"], row["translated"]) for row in rows)
    return translations


def translate_titles(db, language, ids, reports=False):
    slots = ",".join("?" for _ in ids)
    titles = [row["title"] for row in db.execute(f"SELECT title FROM events WHERE id IN ({slots})", ids)]
    if reports:
        titles.extend(row["title"] for row in db.execute("""
            SELECT title FROM event_reports WHERE event_id=? ORDER BY reported_at DESC LIMIT 7
        """, (ids[0],)))
    translations = cached_translations(db, language, titles)
    return {"translations": translations, "status": "ready" if all(title in translations for title in titles) else "pending"}


def add_display_titles(db, language, events):
    entries = [item for event in events for item in (event, *event.get("reports", []))]
    translations = cached_translations(db, language, (item["title"] for item in entries))
    for item in entries:
        if (translated := translations.get(item["title"])) and translated != item["title"]:
            item["display_title"] = translated
