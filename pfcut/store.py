"""The card library: every card ever cut, searchable and reusable.

This is what makes "use precut cards it's seen before" work. Before researching a
claim fresh, the orchestrator queries here; anything scoring above the reuse
threshold is used as-is.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from .config import CARD_DB_PATH
from .models import Card, Cite, Span

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    id TEXT PRIMARY KEY,
    tag TEXT NOT NULL,
    body TEXT NOT NULL,
    cite_json TEXT NOT NULL,
    spans_json TEXT NOT NULL,
    claim TEXT, topic TEXT, side TEXT, warrant TEXT,
    strength REAL, source_tier INTEGER, created TEXT,
    url TEXT, author TEXT, year TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS cards_fts USING fts5(
    tag, body, claim, topic, warrant, author,
    content='cards', content_rowid='rowid'
);
CREATE TRIGGER IF NOT EXISTS cards_ai AFTER INSERT ON cards BEGIN
    INSERT INTO cards_fts(rowid, tag, body, claim, topic, warrant, author)
    VALUES (new.rowid, new.tag, new.body, new.claim, new.topic, new.warrant, new.author);
END;
CREATE TRIGGER IF NOT EXISTS cards_ad AFTER DELETE ON cards BEGIN
    INSERT INTO cards_fts(cards_fts, rowid, tag, body, claim, topic, warrant, author)
    VALUES ('delete', old.rowid, old.tag, old.body, old.claim, old.topic, old.warrant, old.author);
END;
CREATE INDEX IF NOT EXISTS idx_cards_topic ON cards(topic, side);
CREATE INDEX IF NOT EXISTS idx_cards_url ON cards(url);
"""


class CardStore:
    def __init__(self, path: Path | str = CARD_DB_PATH):
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    # --- writes --------------------------------------------------------------
    def add(self, card: Card) -> bool:
        """Insert a card. Returns False if we already had it (same source + text)."""
        if self.get(card.id):
            return False
        self.conn.execute(
            """INSERT INTO cards (id, tag, body, cite_json, spans_json, claim, topic,
                                  side, warrant, strength, source_tier, created, url, author, year)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                card.id, card.tag, card.body,
                card.cite.model_dump_json(),
                json.dumps([s.model_dump() for s in card.spans]),
                card.claim, card.topic, card.side, card.warrant,
                card.strength, card.source_tier, card.created,
                card.cite.url, card.cite.author_last, card.cite.year,
            ),
        )
        self.conn.commit()
        return True

    def add_all(self, cards: list[Card]) -> int:
        return sum(1 for c in cards if self.add(c))

    def delete(self, card_id: str) -> None:
        self.conn.execute("DELETE FROM cards WHERE id = ?", (card_id,))
        self.conn.commit()

    # --- reads ---------------------------------------------------------------
    def get(self, card_id: str) -> Card | None:
        row = self.conn.execute("SELECT * FROM cards WHERE id = ?", (card_id,)).fetchone()
        return _row_to_card(row) if row else None

    def search(self, query: str, *, topic: str | None = None, side: str | None = None,
               limit: int = 20) -> list[tuple[Card, float]]:
        """Full-text search over the library. Returns (card, bm25-derived score)."""
        terms = _fts_query(query)
        if not terms:
            return []
        sql = """SELECT c.*, bm25(cards_fts, 3.0, 1.0, 2.0, 1.0, 1.5, 1.0) AS rank
                 FROM cards_fts JOIN cards c ON c.rowid = cards_fts.rowid
                 WHERE cards_fts MATCH ?"""
        params: list = [terms]
        if topic:
            sql += " AND c.topic = ?"
            params.append(topic)
        if side:
            sql += " AND c.side IN (?, 'neutral')"
            params.append(side)
        sql += " ORDER BY rank LIMIT ?"
        params.append(limit)
        try:
            rows = self.conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        out = []
        for r in rows:
            # bm25 returns negative numbers; more negative = better match.
            score = min(1.0, max(0.0, -float(r["rank"]) / 20.0))
            out.append((_row_to_card(r), score))
        return out

    def by_topic(self, topic: str, side: str | None = None) -> list[Card]:
        sql = "SELECT * FROM cards WHERE topic = ?"
        params: list = [topic]
        if side:
            sql += " AND side = ?"
            params.append(side)
        sql += " ORDER BY strength DESC"
        return [_row_to_card(r) for r in self.conn.execute(sql, params)]

    def has_url(self, url: str) -> bool:
        return bool(self.conn.execute("SELECT 1 FROM cards WHERE url = ? LIMIT 1", (url,)).fetchone())

    def count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) c FROM cards").fetchone()["c"]

    def topics(self) -> list[tuple[str, int]]:
        rows = self.conn.execute(
            "SELECT topic, COUNT(*) n FROM cards WHERE topic != '' GROUP BY topic ORDER BY n DESC"
        )
        return [(r["topic"], r["n"]) for r in rows]

    def close(self) -> None:
        self.conn.close()


def _fts_query(q: str) -> str:
    """Turn free text into a forgiving OR query FTS5 will accept."""
    words = [w for w in "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in q).split() if len(w) > 2]
    return " OR ".join(words[:24])


def _row_to_card(row: sqlite3.Row) -> Card:
    return Card(
        id=row["id"],
        tag=row["tag"],
        body=row["body"],
        cite=Cite.model_validate_json(row["cite_json"]),
        spans=[Span(**s) for s in json.loads(row["spans_json"])],
        claim=row["claim"] or "",
        topic=row["topic"] or "",
        side=row["side"] or "neutral",
        warrant=row["warrant"] or "",
        strength=row["strength"] or 0.0,
        source_tier=row["source_tier"] or 3,
        created=row["created"] or "",
    )
