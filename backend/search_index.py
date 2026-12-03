import re


def initialize_search(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='event_search'").fetchone():
        return
    db.executescript("""
        BEGIN IMMEDIATE;
        CREATE VIRTUAL TABLE IF NOT EXISTS event_search USING fts5(
            event_id UNINDEXED, title, summary, publisher, location, tokenize='unicode61'
        );
        INSERT OR REPLACE INTO event_search(rowid,event_id,title,summary,publisher,location)
            SELECT rowid, id, title, summary, publisher, location FROM events;
        INSERT OR REPLACE INTO event_search(rowid,event_id,title,summary,publisher,location)
            SELECT -rowid, event_id, title, '', publisher, '' FROM event_reports;
        CREATE TRIGGER IF NOT EXISTS search_event_insert AFTER INSERT ON events BEGIN
            INSERT INTO event_search(rowid,event_id,title,summary,publisher,location)
            VALUES(new.rowid, new.id, new.title, new.summary, new.publisher, new.location);
        END;
        CREATE TRIGGER IF NOT EXISTS search_event_update AFTER UPDATE OF title,summary,publisher,location ON events
        WHEN old.title IS NOT new.title OR old.summary IS NOT new.summary
          OR old.publisher IS NOT new.publisher OR old.location IS NOT new.location BEGIN
            UPDATE event_search SET title=new.title, summary=new.summary, publisher=new.publisher, location=new.location
            WHERE rowid=new.rowid;
        END;
        CREATE TRIGGER IF NOT EXISTS search_event_delete AFTER DELETE ON events BEGIN
            DELETE FROM event_search WHERE rowid=old.rowid;
        END;
        CREATE TRIGGER IF NOT EXISTS search_report_insert AFTER INSERT ON event_reports BEGIN
            INSERT INTO event_search(rowid,event_id,title,summary,publisher,location)
            VALUES(-new.rowid, new.event_id, new.title, '', new.publisher, '');
        END;
        CREATE TRIGGER IF NOT EXISTS search_report_update AFTER UPDATE OF event_id,title,publisher ON event_reports BEGIN
            UPDATE event_search SET event_id=new.event_id, title=new.title, publisher=new.publisher WHERE rowid=-new.rowid;
        END;
        CREATE TRIGGER IF NOT EXISTS search_report_delete AFTER DELETE ON event_reports BEGIN
            DELETE FROM event_search WHERE rowid=-old.rowid;
        END;
        COMMIT;
    """)


def search_terms(query):
    words = re.findall(r"[^\W_]+", query.casefold())[:16]
    terms = []
    i = 0
    while i < len(words):
        word = words[i]
        pair = words[i:i + 2]
        if word in {"scoutop", "sc0ut", "sc0utop"} or pair in (["scout", "op"], ["tanmay", "singh"]):
            terms.append(("scoutop", "sc0ut", "scout op", "tanmay singh"))
            i += 2 if pair in (["scout", "op"], ["tanmay", "singh"]) else 1
        else:
            terms.append((word,))
            i += 1
    return terms


def search_expression(query):
    clauses = [" OR ".join(f'"{phrase}"*' for phrase in alternatives) for alternatives in search_terms(query)]
    return " AND ".join(f"({clause})" if " OR " in clause else clause for clause in clauses)


def postgres_search_expression(query):
    clauses = [" | ".join(" <-> ".join(phrase.split()) + ":*" for phrase in alternatives)
               for alternatives in search_terms(query)]
    return " & ".join(f"({clause})" if " | " in clause else clause for clause in clauses)
