"""Finding earlier sessions by what happened in them, from any folder."""

from pathlib import Path

from voice_agent_bridge.backends import SessionInfo
from voice_agent_bridge.session_search import Candidate, query_words, rank

NOW = 1_800_000_000.0
HOME = Path("/Users/me")
ROBBIE = HOME / "projects" / "hello-robbie"


def candidate(title, folder, text, hours_ago):
    return Candidate(SessionInfo(title, title, folder, NOW - hours_ago * 3600, ""), f"{title}\n{folder}\n{text}")


SESSIONS = [
    candidate("Ontology improvements", ROBBIE, "refine the hello robbie ontology classes", 48),
    candidate(
        "Upload CEO decks",
        HOME,
        'upload these four PDF files to the Hello Robbie bucket {"command": "aws s3 cp deck.pdf"}',
        20,
    ),
    candidate("Fix keyboard", HOME / "projects" / "playground", "android keyboard crash", 3),
]


def test_the_session_is_found_by_its_content_even_from_another_folder():
    found = rank(SESSIONS, "upload four PDFs Hello Robbie", near=ROBBIE, now=NOW, limit=5)
    assert found[0].title == "Upload CEO decks"


def test_the_project_only_ranks_first_on_a_tie():
    found = rank(SESSIONS, "hello robbie", near=ROBBIE, now=NOW, limit=5)
    assert [s.title for s in found] == ["Ontology improvements", "Upload CEO decks"]


def test_within_days_keeps_recent_sessions_only():
    found = rank(SESSIONS, "hello robbie", now=NOW, within_days=1, limit=5)
    assert [s.title for s in found] == ["Upload CEO decks"]


def test_weak_matches_are_dropped():
    assert rank(SESSIONS, "kubernetes helm chart rollout", now=NOW, limit=5) == []


def test_the_bridges_own_search_sessions_rank_below_the_work():
    search = candidate(
        "voice: did my four PDF uploads for Hello Robbie finish", HOME, "upload four pdf hello robbie", 0
    )
    found = rank([*SESSIONS, search], "upload four PDFs Hello Robbie", demote_prefix="voice: ", now=NOW, limit=5)
    assert [s.title for s in found][:2] == ["Upload CEO decks", search.info.title]


def test_filler_words_do_not_count():
    assert query_words("What was the status of the PDF upload yesterday?") == ["pdf", "upload"]
