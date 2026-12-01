"""Source-linked draft timeline extracted from indexed case text."""
import re
from datetime import datetime
from . import intelligence

DATE = re.compile(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})\b")


def timeline(case_id: str) -> list[dict]:
    intelligence.init_db()
    with intelligence._connect() as conn:
        rows = conn.execute("""SELECT p.id, p.document_id, d.name, p.location, p.content
            FROM intelligence_chunk_parents p JOIN intelligence_documents d ON d.id=p.document_id
            WHERE p.case_id=%s ORDER BY d.created_at, p.id""", (case_id,)).fetchall()
    events = []
    seen = set()
    for row in rows:
        for match in DATE.finditer(row["content"]):
            try:
                date = datetime(int(match[3]), int(match[2]), int(match[1])).date().isoformat()
            except ValueError:
                continue
            start = max(0, match.start() - 100)
            end = min(len(row["content"]), match.end() + 140)
            excerpt = row["content"][start:end].replace("\n", " ").strip()
            key = (row["id"], date, excerpt)
            if key in seen:
                continue
            seen.add(key)
            events.append({"date": date, "date_type": "mentioned", "excerpt": excerpt,
                           "source_id": row["id"], "document_id": row["document_id"],
                           "name": row["name"], "location": row["location"],
                           "status": "pendente de conferência"})
    return sorted(events, key=lambda item: (item["date"], item["name"], item["source_id"]))
