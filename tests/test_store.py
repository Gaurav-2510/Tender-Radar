from tender_radar import db
from tender_radar.models import RawRecord, normalize_record
from tender_radar.search import search_tenders


def _tender(title="EOI for Marine Logistics", closing="2040-06-22", entity="ExxonMobil"):
    record = RawRecord(
        source_id="src",
        fields={"title": title, "closing_date": closing, "issuing_entity": entity,
                "published_date": "2026-06-02"},
    )
    return normalize_record(record, source_name="Test Source")


def test_history_tracks_new_update_and_unchanged(tmp_path):
    conn = db.connect(tmp_path / "t.db")

    first = _tender()
    assert db.upsert_tender(conn, first, "run1") == "new"
    assert db.upsert_tender(conn, _tender(), "run2") == "unchanged"

    # Closing date pushed out -> same identity is impossible (uid includes the
    # closing date when there is no reference), so change the issuing entity.
    changed = _tender(entity="Mozambique Rovuma Venture")
    assert changed.uid == first.uid
    assert db.upsert_tender(conn, changed, "run3") == "updated"

    events = db.fetch_events(conn, first.uid)
    types = [e["event_type"] for e in events]
    assert "NEW" in types and "UPDATED" in types
    diff = next(e for e in events if e["field"] == "issuing_entity")
    assert diff["old_value"] == "ExxonMobil"
    assert diff["new_value"] == "Mozambique Rovuma Venture"


def test_delisted_event_recorded_once(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    tender = _tender()
    db.upsert_tender(conn, tender, "run1")

    other = _tender(title="Different EOI")
    db.upsert_tender(conn, other, "run2")

    assert db.mark_missing(conn, "src", {other.uid}, "run2") == 1
    assert db.mark_missing(conn, "src", {other.uid}, "run3") == 0


def test_full_text_search_and_filters(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    db.upsert_tender(conn, _tender(), "run1")
    db.upsert_tender(conn, _tender(title="Catering services", closing="2020-01-01"), "run1")

    assert len(search_tenders(conn, "logistics")) == 1
    assert len(search_tenders(conn, status="ACTIVE")) == 1
    assert len(search_tenders(conn, status="CLOSED")) == 1
    assert search_tenders(conn, "catering")[0]["title"] == "Catering services"
    assert search_tenders(conn, closing_after="2030-01-01")[0]["status"] == "ACTIVE"
