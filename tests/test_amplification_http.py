from contextlib import contextmanager
from threading import Thread

import requests

from guest_database_manager.web_interface import create_web_server


@contextmanager
def running_server(db_path):
    server = create_web_server(host="127.0.0.1", port=0, db_path=db_path)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_amplification_redirect_records_click_and_preserves_utm(temp_db):
    episode_id, _ = temp_db.upsert_episode(
        {
            "guest_name": "Redirect Guest",
            "episode_title": "Redirect Episode",
            "show_notes_url": "https://example.com/episodes/redirect",
            "release_status": "released",
            "production_status": "released",
        }
    )
    with running_server(temp_db.db_path) as base_url:
        response = requests.get(
            f"{base_url}/r/amplify",
            params={"episode": episode_id, "platform": "linkedin", "campaign": "qa_verify"},
            allow_redirects=False,
            timeout=5,
        )

    assert response.status_code == 302
    location = response.headers["Location"]
    assert location.startswith("https://example.com/episodes/redirect")
    assert "utm_source=linkedin" in location
    assert "utm_campaign=qa_verify" in location
    with temp_db._connect() as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM amplification_clicks WHERE episode_id = ? AND platform = 'linkedin'",
            (episode_id,),
        ).fetchone()[0]
    assert count == 1
