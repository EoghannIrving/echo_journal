"""Endpoint tests for the Echo Journal application."""

# Disable fixture name shadowing warnings in test functions.
# pytest expects tests to accept the ``test_client`` fixture as an argument,
# which triggers ``redefined-outer-name`` from pylint.
#
# pylint: disable=redefined-outer-name,too-many-lines,import-outside-toplevel,multiple-imports,wrong-import-order,unused-argument

import base64
import json
import logging
import os
import re
import shutil
import sys
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import aiofiles  # type: ignore  # pylint: disable=import-error
import httpx  # pylint: disable=import-error
import pytest  # pylint: disable=import-error
from fastapi.testclient import TestClient  # pylint: disable=import-error

# Prepare required directories before importing the app
ROOT = Path(__file__).resolve().parents[1]
APP_DIR = Path(tempfile.gettempdir()) / "ej_app"
STATIC_DIR = APP_DIR / "static"
PROMPTS_FILE = APP_DIR / "prompts.yaml"
DATA_ROOT = Path(tempfile.gettempdir()) / "ej_journals"

TEMPLATES_DIR = ROOT / "templates"

os.environ["APP_DIR"] = str(APP_DIR)
os.environ["DATA_DIR"] = str(DATA_ROOT)
os.environ["STATIC_DIR"] = str(STATIC_DIR)
os.environ["PROMPTS_FILE"] = str(PROMPTS_FILE)
os.environ["TEMPLATES_DIR"] = str(TEMPLATES_DIR)

# Ensure directories for the application exist before importing ``main``
STATIC_DIR.mkdir(parents=True, exist_ok=True)
DATA_ROOT.mkdir(parents=True, exist_ok=True)
# copy prompts file if not already
if not PROMPTS_FILE.exists():
    shutil.copy(ROOT / "prompts.yaml", PROMPTS_FILE)
# ensure settings file exists so the app doesn't redirect during tests
SETTINGS_PATH = DATA_ROOT / ".settings" / "settings.yaml"
SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
if not SETTINGS_PATH.exists():
    SETTINGS_PATH.write_text("{}", encoding="utf-8")

# Make sure the package source directory is on ``sys.path`` so modules can be imported
sys.path.insert(0, str(ROOT / "src"))

# Import the application after environment setup
from echo_journal import ai_prompt_utils  # pylint: disable=wrong-import-position
from echo_journal import immich_utils  # pylint: disable=wrong-import-position
from echo_journal import jellyfin_utils  # pylint: disable=wrong-import-position
from echo_journal import main  # type: ignore  # pylint: disable=wrong-import-position
from echo_journal import mindloom_utils  # pylint: disable=wrong-import-position
from echo_journal import numbers_utils  # pylint: disable=wrong-import-position
from echo_journal import weather_utils  # pylint: disable=wrong-import-position
from echo_journal.file_utils import (  # pylint: disable=wrong-import-position
    parse_frontmatter,
    split_frontmatter,
)


@pytest.fixture()
def test_client(tmp_path, monkeypatch):
    """Return a TestClient instance using a temporary journals directory."""
    journals = tmp_path / "journals"
    journals.mkdir()
    monkeypatch.setattr(main, "DATA_DIR", journals)
    monkeypatch.setattr(main.config, "DATA_DIR", journals)

    async def fake_fact(_):
        return "test fact"

    monkeypatch.setattr(main, "fetch_random_fact", fake_fact)
    monkeypatch.setattr(numbers_utils, "fetch_random_fact", fake_fact)
    # ensure settings file exists in case other tests removed it
    main.SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
    if not main.SETTINGS_PATH.exists():
        main.SETTINGS_PATH.write_text("{}", encoding="utf-8")
    client = TestClient(main.app)
    client.get("/")
    token = client.cookies.get("csrftoken")
    if token:
        client.headers.update({"X-CSRF-Token": token})
    return client


def test_index_returns_page(test_client):
    """Requesting the index should return the journal page."""
    resp = test_client.get("/")
    assert resp.status_code == 200
    assert "Echo Journal" in resp.text


def test_mood_energy_prefilled_on_reload(test_client):
    """Mood and energy selections persist when reloading an existing entry."""
    today = date.today().isoformat()
    file_path = main.DATA_DIR / f"{today}.md"
    file_path.write_text(
        "---\nmood: joyful\nenergy: energized\n---\n# Prompt\nA\n\n# Entry\nB",
        encoding="utf-8",
    )
    try:
        resp = test_client.get("/")
        assert resp.status_code == 200
        assert re.search(r'id="mood-select"[^>]*type="range"[^>]*value="5"', resp.text)
        assert re.search(
            r'id="energy-select"[^>]*type="range"[^>]*value="4"', resp.text
        )
    finally:
        file_path.unlink()


def test_mindloom_defaults_prefill_when_no_entry(test_client, monkeypatch):
    """Mindloom defaults should show up when no journal entry exists today."""
    source_date = date.today() - timedelta(days=1)
    snapshot = mindloom_utils.MindloomSnapshot(
        mood="meh",
        energy="ok",
        last_entry_date=source_date,
        has_today_entry=False,
        enabled=True,
        available=True,
    )

    async def fake_snapshot():
        return snapshot

    monkeypatch.setattr(main, "load_mindloom_snapshot", fake_snapshot)
    resp = test_client.get("/")
    assert resp.status_code == 200
    html = resp.text
    assert re.search(r'id="mood-select"[^>]*type="range"[^>]*value="3"', html)
    assert re.search(r'id="energy-select"[^>]*type="range"[^>]*value="3"', html)
    assert (
        f"Using your latest Mindloom mood ({source_date.isoformat()}) as defaults."
        in html
    )
    assert "Mindloom hasn't recorded your mood and energy for today yet" in html


def test_restart_notice_shown_when_yesterday_missing(test_client):
    """Index shows restart message when there's no entry for yesterday."""
    two_days_ago = (date.today() - timedelta(days=2)).isoformat()
    (main.DATA_DIR / f"{two_days_ago}.md").write_text("entry", encoding="utf-8")
    resp = test_client.get("/")
    assert "Restart from today?" in resp.text


def test_restart_notice_absent_when_yesterday_exists(test_client):
    """Restart message not shown if yesterday's entry exists."""
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    (main.DATA_DIR / f"{yesterday}.md").write_text("entry", encoding="utf-8")
    resp = test_client.get("/")
    assert "Restart from today?" not in resp.text


def test_redirect_to_settings_when_prompts_missing(test_client, monkeypatch):
    """Missing prompts file should redirect to the settings page."""
    monkeypatch.setattr(main, "PROMPTS_FILE", Path("/nonexistent.yaml"))
    monkeypatch.setattr(main.config, "PROMPTS_FILE", Path("/nonexistent.yaml"))
    resp = test_client.get("/", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/settings"


def test_redirect_to_settings_when_settings_missing(test_client, monkeypatch):
    """Missing settings file should redirect to the settings page."""
    monkeypatch.setattr(main, "SETTINGS_PATH", Path("/no/settings.yaml"))
    resp = test_client.get("/", follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"] == "/settings"


def test_save_entry_creates_file(test_client):
    """Entries can be saved to disk."""
    payload = {"date": "2020-01-01", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    file_path = main.DATA_DIR / "2020-01-01.md"
    assert file_path.exists()
    text = file_path.read_text(encoding="utf-8")
    assert "entry" in text


def test_save_entry_records_time(test_client, monkeypatch):
    """Saving an entry records the time of day in frontmatter."""
    monkeypatch.setattr(weather_utils, "time_of_day_label", lambda now=None: "Evening")
    monkeypatch.setattr(main, "time_of_day_label", lambda now=None: "Evening")
    payload = {"date": "2020-01-03", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    file_path = main.DATA_DIR / "2020-01-03.md"
    text = file_path.read_text(encoding="utf-8")
    assert "save_time: Evening" in text


def test_save_entry_records_tz_offset(test_client):
    """Entries persist the client timezone offset in frontmatter."""
    payload = {
        "date": "2020-01-04",
        "content": "entry",
        "prompt": "prompt",
        "tz_offset": -120,
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    file_path = main.DATA_DIR / "2020-01-04.md"
    text = file_path.read_text(encoding="utf-8")
    assert "tz_offset: -120" in text


def test_save_entry_uses_timezone_offset(test_client, monkeypatch):
    """Timezone offset should adjust save_time label."""

    class FakeDatetime(datetime):
        """Test helper returning a fixed UTC timestamp for deterministic saves."""

        @classmethod
        def now(cls, tz=None):
            base = cls(2020, 1, 4, 15, 0, 0, tzinfo=timezone.utc)
            if tz is None:
                return base.replace(tzinfo=None)
            return base.astimezone(tz)

    async def fake_wotd():
        return None

    async def fake_weather(lat, lon):
        return None

    monkeypatch.setattr(main, "datetime", FakeDatetime)
    monkeypatch.setattr(weather_utils, "fetch_word_of_day", fake_wotd)
    monkeypatch.setattr(weather_utils, "fetch_weather", fake_weather)
    payload = {
        "date": "2020-01-04",
        "content": "entry",
        "prompt": "prompt",
        "tz_offset": -360,
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    file_path = main.DATA_DIR / "2020-01-04.md"
    text = file_path.read_text(encoding="utf-8")
    assert "save_time: Morning" in text


@pytest.mark.parametrize(
    "payload,utc_time",
    [
        (
            {"date": "2020-01-05", "content": "entry", "prompt": "prompt"},
            datetime(2020, 1, 5, 15, 0, 0, tzinfo=timezone.utc),
        ),
        (
            {
                "date": "2020-01-06",
                "content": "entry",
                "prompt": "prompt",
                "tz_offset": -360,
            },
            datetime(2020, 1, 6, 21, 0, 0, tzinfo=timezone.utc),
        ),
    ],
)
def test_save_entry_records_afternoon(test_client, monkeypatch, payload, utc_time):
    """Saving at 3 PM local time records an Afternoon label."""

    class FakeDatetime(datetime):
        """Provide a controllable datetime for tests."""

        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return utc_time.replace(tzinfo=None)
            return utc_time.astimezone(tz)

    monkeypatch.setattr(main, "datetime", FakeDatetime)
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    file_path = main.DATA_DIR / f"{payload['date']}.md"
    text = file_path.read_text(encoding="utf-8")
    assert "save_time: Afternoon" in text


def test_word_of_day_in_frontmatter(test_client, monkeypatch):
    """Wordnik word of the day is saved in frontmatter when available."""

    async def fake_word():
        return "serendipity", "fortunate discovery"

    monkeypatch.setattr(weather_utils, "fetch_word_of_day", fake_word)
    payload = {"date": "2020-10-10", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-10-10.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "wotd: serendipity" in frontmatter
    assert "wotd_def: fortunate discovery" in frontmatter
    assert "..." not in frontmatter


def test_wordnik_disabled_in_frontmatter(test_client, monkeypatch):
    """Wordnik data should be omitted when integration is disabled."""

    async def fake_word():
        return "serendipity", "fortunate discovery"

    monkeypatch.setattr(weather_utils, "fetch_word_of_day", fake_word)
    payload = {
        "date": "2020-10-11",
        "content": "entry",
        "prompt": "prompt",
        "integrations": {"wordnik": False},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-10-11.md").read_text(encoding="utf-8")
    assert "wotd:" not in text
    assert "wotd_def:" not in text


def test_fact_of_day_in_frontmatter(test_client):
    """Numbers API fact is saved in frontmatter when entry is saved."""
    payload = {"date": "2020-02-02", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-02-02.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "fact: test fact" in frontmatter
    assert "..." not in frontmatter


def test_fact_with_colon_is_yaml_safe(test_client, monkeypatch):
    """Facts containing colons should be quoted and parsed correctly."""

    async def colon_fact(_):
        return "mind-blowing fact: in 1970 something happened"

    monkeypatch.setattr(main, "fetch_random_fact", colon_fact)
    monkeypatch.setattr(numbers_utils, "fetch_random_fact", colon_fact)

    payload = {"date": "2020-02-03", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200

    text = (main.DATA_DIR / "2020-02-03.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    meta = parse_frontmatter(frontmatter or "")
    assert "..." not in frontmatter
    assert meta.get("fact") == "mind-blowing fact: in 1970 something happened"


def test_long_fact_not_truncated(test_client, monkeypatch):
    """Very long facts should be stored completely in frontmatter."""

    long_fact = (
        'The name for Oz in the "Wizard of Oz" was thought up when the creator, '
        'Frank Baum, looked at his filing cabinet and saw a label "O-Z" on one drawer '
        'and "A-N" on the other, leading him to name the magical land.'
    )

    async def long_fact_fn(_):
        return long_fact

    monkeypatch.setattr(main, "fetch_random_fact", long_fact_fn)
    monkeypatch.setattr(numbers_utils, "fetch_random_fact", long_fact_fn)

    payload = {"date": "2020-02-05", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200

    text = (main.DATA_DIR / "2020-02-05.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    meta = parse_frontmatter(frontmatter)
    assert meta.get("fact") == long_fact


def test_fact_unavailable_logs_warning(test_client, monkeypatch, caplog):
    """When the Numbers API fails, a warning is logged and fact omitted."""

    async def none_fact(_):
        return None

    monkeypatch.setattr(main, "fetch_random_fact", none_fact)
    monkeypatch.setattr(numbers_utils, "fetch_random_fact", none_fact)

    payload = {"date": "2020-02-04", "content": "entry", "prompt": "prompt"}
    with caplog.at_level(logging.WARNING, logger="ej.fact"):
        resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200

    text = (main.DATA_DIR / "2020-02-04.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "fact:" not in frontmatter
    assert "No fact found for 2020-02-04" in caplog.text


def test_category_saved_in_frontmatter(test_client):
    """Prompt category should be stored in frontmatter when provided."""
    payload = {
        "date": "2020-12-12",
        "content": "entry",
        "prompt": "prompt",
        "category": "Fun",
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-12-12.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "category: Fun" in frontmatter
    assert "..." not in frontmatter


def test_category_sanitized_and_yaml_safe(test_client):
    """Malicious category input should be sanitized and not break YAML."""
    payload = {
        "date": "2020-12-13",
        "content": "entry",
        "prompt": "prompt",
        "category": "Fun\nBad",
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-12-13.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    meta = parse_frontmatter(frontmatter)
    assert meta["category"] == "Fun Bad"


def test_weather_saved_when_provided(test_client):
    """Weather data is stored in frontmatter when supplied."""
    payload = {
        "date": "2021-01-01",
        "content": "entry",
        "prompt": "prompt",
        "location": {"lat": 1, "lon": 2, "accuracy": 0, "label": "X"},
        "weather": {"temperature": 20, "code": 1},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2021-01-01.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    meta = parse_frontmatter(frontmatter)
    assert meta["weather"] == "20°C code 1"


def test_location_and_weather_update_on_resave(test_client):
    """Subsequent saves should refresh location and weather metadata."""
    payload = {
        "date": "2021-01-04",
        "content": "entry",
        "prompt": "prompt",
        "location": {"lat": 1, "lon": 2, "accuracy": 0, "label": "Town"},
        "weather": {"temperature": 20, "code": 1},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200

    updated = {
        "date": "2021-01-04",
        "content": "entry",
        "prompt": "prompt",
        "location": {"lat": 2, "lon": 3, "accuracy": 0, "label": "New Town"},
        "weather": {"temperature": 25, "code": 3},
    }
    resp = test_client.post("/entry", json=updated)
    assert resp.status_code == 200

    text = (main.DATA_DIR / "2021-01-04.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    meta = parse_frontmatter(frontmatter)
    assert meta["location"] == "New Town"
    assert meta["weather"] == "25°C code 3"


def test_location_disabled_in_frontmatter(test_client):
    """Location is omitted when integration is disabled."""
    payload = {
        "date": "2021-01-02",
        "content": "entry",
        "prompt": "prompt",
        "location": {"lat": 1, "lon": 2, "accuracy": 0, "label": "Town"},
        "weather": {"temperature": 20, "code": 1},
        "integrations": {"location": False},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2021-01-02.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    meta = parse_frontmatter(frontmatter)
    assert "location" not in meta
    assert meta["weather"] == "20°C code 1"


def test_weather_disabled_in_frontmatter(test_client):
    """Weather is omitted when integration is disabled."""
    payload = {
        "date": "2021-01-03",
        "content": "entry",
        "prompt": "prompt",
        "location": {"lat": 1, "lon": 2, "accuracy": 0, "label": "Town"},
        "weather": {"temperature": 20, "code": 1},
        "integrations": {"weather": False},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2021-01-03.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "weather:" not in frontmatter
    assert "location: Town" in frontmatter


def test_mood_and_energy_saved(test_client):
    """Selected mood and energy values are stored in frontmatter."""
    payload = {
        "date": "2021-04-01",
        "content": "entry",
        "prompt": "prompt",
        "mood": "joyful",
        "energy": "energized",
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2021-04-01.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "mood: joyful" in frontmatter
    assert "energy: energized" in frontmatter
    assert "..." not in frontmatter


def test_mood_and_energy_numeric_slider_values_saved(test_client):
    """Numeric slider payload values should be normalized into string fields."""
    payload = {
        "date": "2020-01-13",
        "content": "entry",
        "prompt": "prompt",
        "mood": "5",
        "energy": "4",
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    text = (main.DATA_DIR / "2020-01-13.md").read_text(encoding="utf-8")
    frontmatter, _ = split_frontmatter(text)
    assert frontmatter is not None
    assert "mood: joyful" in frontmatter
    assert "energy: energized" in frontmatter


def test_save_entry_missing_fields(test_client):
    """Saving with missing required fields should return an error."""
    resp = test_client.post("/entry", json={"date": "2020-01-02"})
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"


def test_view_entry_existing(test_client):
    """Existing entries can be viewed in read-only mode."""
    (main.DATA_DIR / "2020-03-03.md").write_text(
        "# Prompt\nA\n\n# Entry\nB", encoding="utf-8"
    )
    resp = test_client.get("/archive/2020-03-03")
    assert resp.status_code == 200
    assert "B" in resp.text
    assert "journal-html" in resp.text


def test_view_entry_sanitized(test_client):
    """Malicious HTML in entries should be escaped."""
    content = "# Prompt\nA\n\n# Entry\n<script>alert('X')</script>"
    (main.DATA_DIR / "2020-03-05.md").write_text(content, encoding="utf-8")
    resp = test_client.get("/archive/2020-03-05")
    assert resp.status_code == 200
    assert "<script>alert('X')" not in resp.text
    assert "&lt;script&gt;" in resp.text


def test_view_entry_multiline_prompt(test_client):
    """Prompts spanning multiple lines should render correctly."""
    content = "# Prompt\nLine1\nLine2\n\n# Entry\nBody"
    (main.DATA_DIR / "2020-03-04.md").write_text(content, encoding="utf-8")
    resp = test_client.get("/archive/2020-03-04")
    assert resp.status_code == 200
    assert "Line1" in resp.text and "Line2" in resp.text
    assert "Body" in resp.text


def test_view_entry_malformed(test_client):
    """Malformed filenames should return 404."""
    (main.DATA_DIR / "bad.md").write_text("No headings here", encoding="utf-8")
    resp = test_client.get("/archive/bad")
    assert resp.status_code == 404


def test_view_entry_missing(test_client):
    """Requesting a missing entry by date returns 404."""
    resp = test_client.get("/archive/2020-04-04")
    assert resp.status_code == 404


def test_archive_view(test_client):
    """The archive page lists all valid entries."""
    (main.DATA_DIR / "2020-05-01.md").write_text(
        "# Prompt\nP\n\n# Entry\nE1", encoding="utf-8"
    )
    (main.DATA_DIR / "2020-05-02.md").write_text(
        "# Prompt\nP\n\n# Entry\nE2", encoding="utf-8"
    )
    (main.DATA_DIR / "badfile.md").write_text("oops", encoding="utf-8")
    subdir = main.DATA_DIR / "2021"
    subdir.mkdir()
    (subdir / "2021-06-01.md").write_text(
        "# Prompt\nP\n\n# Entry\nE3", encoding="utf-8"
    )
    resp = test_client.get("/archive")
    assert resp.status_code == 200
    assert "2020-05-01" in resp.text
    assert "2020-05-02" in resp.text
    assert "2021-06-01" in resp.text
    assert "badfile" in resp.text


def test_archive_view_unreadable_file(test_client, monkeypatch):
    """Unreadable files should be skipped without error."""
    bad_path = main.DATA_DIR / "2020-07-07.md"
    bad_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    orig_open = aiofiles.open

    def open_mock(file, *args, **kwargs):
        if Path(file) == bad_path:
            raise OSError("cannot read")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr(aiofiles, "open", open_mock)

    resp = test_client.get("/archive")
    assert resp.status_code == 200
    assert "2020-07-07" not in resp.text


def test_view_entry_unreadable_file(test_client, monkeypatch):
    """Unreadable entry files should return a 500 error."""
    bad_path = main.DATA_DIR / "2020-08-08.md"
    bad_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    orig_open = aiofiles.open

    def open_mock(file, *args, **kwargs):
        if Path(file) == bad_path:
            raise OSError("cannot read")
        return orig_open(file, *args, **kwargs)

    monkeypatch.setattr(aiofiles, "open", open_mock)

    resp = test_client.get("/archive/2020-08-08")
    assert resp.status_code == 500


def test_view_entry_uses_frontmatter(test_client):
    """Location and weather come from frontmatter when viewing entries."""
    content = (
        "---\n"
        "location: Testville\n"
        "weather: 12\u00b0C code 1\n"
        "---\n"
        "# Prompt\nP\n\n# Entry\nE"
    )
    (main.DATA_DIR / "2020-09-09.md").write_text(content, encoding="utf-8")
    resp = test_client.get("/archive/2020-09-09")
    assert resp.status_code == 200
    assert "Testville" in resp.text
    assert "Weather: Mostly clear, 12°C" in resp.text
    assert "chip-label" in resp.text


def test_view_entry_no_metadata_hidden(test_client):
    """No location or weather chips are shown without metadata."""
    (main.DATA_DIR / "2020-09-10.md").write_text(
        "# Prompt\nP\n\n# Entry\nE", encoding="utf-8"
    )
    resp = test_client.get("/archive/2020-09-10")
    assert resp.status_code == 200
    assert 'id="location-display"' not in resp.text
    assert 'id="weather-display"' not in resp.text


def test_archive_entry_displays_fact_and_meta(test_client):
    """Archive entry page shows fact and exposes metadata."""
    payload = {"date": "2020-02-03", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    resp = test_client.get("/archive/2020-02-03")
    assert resp.status_code == 200
    assert "test fact" in resp.text
    assert 'id="entry-meta"' in resp.text


def test_save_entry_invalid_date(test_client):
    """Entries with malformed date strings should return an error."""
    payload = {"date": "2020-13-40", "content": "bad", "prompt": "p"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    assert not (main.DATA_DIR / "2020-13-40.md").exists()


def test_save_entry_path_traversal(test_client):
    """Directory traversal attempts should be rejected with an error."""
    malicious = "../malicious"
    payload = {"date": malicious, "content": "x", "prompt": "y"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 400
    assert resp.json()["status"] == "error"
    expected = main.DATA_DIR / "malicious.md"
    assert not expected.exists()


def test_view_entry_traversal(test_client):
    """Path traversal attempts in view routes should be denied."""
    resp = test_client.get("/archive/../../etc/passwd")
    assert resp.status_code == 404


def test_stats_page_counts(test_client):
    """Stats page aggregates entry and word counts."""
    (main.DATA_DIR / "2022-01-01.md").write_text(
        "# Prompt\nP\n\n# Entry\none two",
        encoding="utf-8",
    )
    (main.DATA_DIR / "2022-01-02.md").write_text(
        "# Prompt\nP\n\n# Entry\nthree",
        encoding="utf-8",
    )
    (main.DATA_DIR / "2022-02-01.md").write_text(
        "# Prompt\nP\n\n# Entry\nfour five six",
        encoding="utf-8",
    )

    resp = test_client.get("/stats")
    assert resp.status_code == 200
    assert "Total entries: 3" in resp.text
    assert "Total words: 6" in resp.text


def test_stats_page_streaks(test_client):
    """Stats page reports correct day and week streaks."""
    dates = [
        "2022-01-03",
        "2022-01-04",
        "2022-01-05",
        "2022-01-10",
        "2022-01-17",
        "2022-01-31",
    ]
    for d in dates:
        (main.DATA_DIR / f"{d}.md").write_text(
            "# Prompt\nP\n\n# Entry\nE",
            encoding="utf-8",
        )

    resp = test_client.get("/stats")
    assert resp.status_code == 200
    assert "Current daily streak: 1" in resp.text
    assert "Longest daily streak: 3" in resp.text
    assert "Current weekly streak: 1" in resp.text
    assert "Longest weekly streak: 3" in resp.text


def test_archive_filter_and_sort(test_client):
    """Archive endpoint supports filtering and sorting by metadata."""
    entry1 = (
        "---\n"
        "location: Btown\n"
        "weather: 10\u00b0C code 1\n"
        "---\n"
        "# Prompt\nP1\n\n# Entry\nE1"
    )
    entry2 = """---
weather: 12°C code 2
---
# Prompt
P2

# Entry
E2"""
    entry3 = """---
location: Atown
---
# Prompt
P3

# Entry
E3"""
    (main.DATA_DIR / "2021-07-01.md").write_text(entry1, encoding="utf-8")
    (main.DATA_DIR / "2021-07-02.md").write_text(entry2, encoding="utf-8")
    (main.DATA_DIR / "2021-07-03.md").write_text(entry3, encoding="utf-8")

    resp = test_client.get("/archive", params={"filter": "has_location"})
    assert resp.status_code == 200
    assert "2021-07-01" in resp.text
    assert "2021-07-03" in resp.text
    assert "2021-07-02" not in resp.text

    resp2 = test_client.get("/archive", params={"sort_by": "location"})
    assert resp2.status_code == 200
    # When sorted by location, Atown (2021-07-03) should come before Btown
    assert resp2.text.find("2021-07-03") < resp2.text.find("2021-07-01")


def test_archive_filter_has_photos(test_client):
    """Entries can be filtered by those containing photos."""
    md1 = main.DATA_DIR / "2024-01-01.md"
    md1.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    photos_path = main.DATA_DIR / ".meta" / "2024-01-01.photos.json"
    photos_path.parent.mkdir(exist_ok=True)
    photos_path.write_text(json.dumps([{"url": "u", "thumb": "t"}]), encoding="utf-8")

    md2 = main.DATA_DIR / "2024-01-02.md"
    md2.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    resp = test_client.get("/archive", params={"filter": "has_photos"})
    assert resp.status_code == 200
    assert "2024-01-01" in resp.text
    assert "2024-01-02" not in resp.text


def test_archive_current_month_open(test_client):
    """The current month's details section should be expanded."""
    today = datetime.now().date()
    current = today.strftime("%Y-%m-%d")
    (main.DATA_DIR / f"{current}.md").write_text(
        "# Prompt\nP\n\n# Entry\nE", encoding="utf-8"
    )
    (main.DATA_DIR / "2000-01-01.md").write_text(
        "# Prompt\nP\n\n# Entry\nE", encoding="utf-8"
    )

    resp = test_client.get("/archive")
    assert resp.status_code == 200

    month = today.strftime("%Y-%m")
    summary = f'<summary class="cursor-pointer text-base font-medium">{month}</summary>'
    idx = resp.text.find(summary)
    assert idx != -1
    snippet = resp.text[max(0, idx - 50) : idx]
    assert "open" in snippet

    other_summary = (
        '<summary class="cursor-pointer text-base font-medium">2000-01</summary>'
    )
    idx2 = resp.text.find(other_summary)
    assert idx2 != -1
    snippet2 = resp.text[max(0, idx2 - 50) : idx2]
    assert "open" not in snippet2


def test_view_entry_shows_wotd(test_client):
    """Word of the day from frontmatter should appear in view page."""
    content = """---
wotd: luminous
wotd_def: emitting light
---
# Prompt
P

# Entry
E"""
    (main.DATA_DIR / "2021-08-01.md").write_text(content, encoding="utf-8")
    resp = test_client.get("/archive/2021-08-01")
    assert resp.status_code == 200
    assert "luminous" in resp.text
    assert "emitting light" in resp.text


def test_archive_shows_wotd_icon(test_client):
    """Entries with a word of the day show an icon in the archive."""
    content = """---
wotd: zephyr
wotd_def: gentle breeze
---
# Prompt
P

# Entry
E"""
    (main.DATA_DIR / "2021-09-09.md").write_text(content, encoding="utf-8")
    resp = test_client.get("/archive")
    assert resp.status_code == 200
    assert "📖" in resp.text


def test_save_entry_adds_photo_metadata(test_client, monkeypatch):
    """Saving an entry stores photo metadata from Immich."""

    async def fake_fetch(_date_str: str, media_type: str = "IMAGE"):
        _ = media_type
        return [
            {
                "id": "123",
                "originalFileName": "img1.jpg",
                "fileCreatedAt": "2023-01-01T12:00:00Z",
            }
        ]

    monkeypatch.setattr(immich_utils, "fetch_assets_for_date", fake_fetch)
    payload = {"date": "2023-01-01", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    json_path = main.DATA_DIR / ".meta" / "2023-01-01.photos.json"
    assert json_path.exists()
    data = json.loads(json_path.read_text(encoding="utf-8"))
    assert data[0]["caption"] == "img1.jpg"
    assert data[0]["url"] == "/api/asset/123"
    assert data[0]["thumb"] == "/api/thumbnail/123?size=thumbnail"


def test_immich_disabled_skips_photo_metadata(test_client, monkeypatch):
    """Disabling Immich should prevent photo metadata from being saved."""

    async def fake_fetch(_date_str: str, media_type: str = "IMAGE"):
        _ = media_type
        return [
            {
                "id": "123",
                "originalFileName": "img1.jpg",
                "fileCreatedAt": "2023-01-01T12:00:00Z",
            }
        ]

    monkeypatch.setattr(immich_utils, "fetch_assets_for_date", fake_fetch)
    payload = {
        "date": "2023-01-02",
        "content": "entry",
        "prompt": "prompt",
        "integrations": {"immich": False},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    json_path = main.DATA_DIR / ".meta" / "2023-01-02.photos.json"
    assert not json_path.exists()


def test_save_entry_adds_song_metadata(test_client, monkeypatch):
    """Saving an entry stores song metadata from Jellyfin."""

    async def fake_fetch(_date_str: str):
        return [
            {"track": "t1", "artist": "a1", "plays": 3},
            {"track": "t2", "artist": "a2", "plays": 2},
        ]

    monkeypatch.setattr(jellyfin_utils, "fetch_top_songs", fake_fetch)
    payload = {"date": "2023-05-05", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    json_path = main.DATA_DIR / ".meta" / "2023-05-05.songs.json"
    assert json_path.exists()
    songs = json.loads(json_path.read_text(encoding="utf-8"))
    assert songs[0]["track"] == "t1"
    assert songs[0]["artist"] == "a1"
    assert songs[0]["plays"] == 3


def test_save_entry_adds_media_metadata(test_client, monkeypatch):
    """Saving an entry stores movie/TV metadata from Jellyfin."""

    async def fake_fetch(_date_str: str):
        return [{"title": "Movie", "series": ""}]

    monkeypatch.setattr(jellyfin_utils, "fetch_daily_media", fake_fetch)
    payload = {"date": "2023-05-06", "content": "entry", "prompt": "prompt"}
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    json_path = main.DATA_DIR / ".meta" / "2023-05-06.media.json"
    assert json_path.exists()
    media = json.loads(json_path.read_text(encoding="utf-8"))
    assert media[0]["title"] == "Movie"


def test_jellyfin_disabled_skips_metadata(test_client, monkeypatch):
    """Disabling Jellyfin should skip song and media metadata saves."""

    async def fake_fetch_songs(_date_str: str):
        return [{"track": "t1", "artist": "a1", "plays": 1}]

    async def fake_fetch_media(_date_str: str):
        return [{"title": "Movie", "series": ""}]

    monkeypatch.setattr(jellyfin_utils, "fetch_top_songs", fake_fetch_songs)
    monkeypatch.setattr(jellyfin_utils, "fetch_daily_media", fake_fetch_media)
    payload = {
        "date": "2023-05-07",
        "content": "entry",
        "prompt": "prompt",
        "integrations": {"jellyfin": False},
    }
    resp = test_client.post("/entry", json=payload)
    assert resp.status_code == 200
    songs_path = main.DATA_DIR / ".meta" / "2023-05-07.songs.json"
    media_path = main.DATA_DIR / ".meta" / "2023-05-07.media.json"
    assert not songs_path.exists()
    assert not media_path.exists()


def test_backfill_jellyfin_metadata(test_client, monkeypatch):
    """Backfill endpoint creates songs.json and media.json for existing entries."""

    md_path = main.DATA_DIR / "2023-06-06.md"
    md_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    async def fake_fetch_songs(date_str: str):
        assert date_str == "2023-06-06"
        return [{"track": "t", "artist": "a", "plays": 1}]

    async def fake_fetch_media(date_str: str):
        assert date_str == "2023-06-06"
        return [{"title": "m", "series": ""}]

    monkeypatch.setattr(jellyfin_utils, "fetch_top_songs", fake_fetch_songs)
    monkeypatch.setattr(jellyfin_utils, "fetch_daily_media", fake_fetch_media)

    resp = test_client.post("/api/backfill_songs")

    assert resp.status_code == 200
    body = resp.json()
    assert body["songs_added"] == 1
    assert body["media_added"] == 1
    songs_path = main.DATA_DIR / ".meta" / "2023-06-06.songs.json"
    media_path = main.DATA_DIR / ".meta" / "2023-06-06.media.json"
    assert songs_path.exists()
    assert media_path.exists()


def test_refresh_entry_metadata_endpoint(test_client, monkeypatch):
    """Metadata refresh runs each integration for a saved entry."""

    entry_path = main.DATA_DIR / "2023-07-07.md"
    entry_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    called = {"photos": False, "songs": False, "media": False}

    async def fake_photo(date_str, path):
        called["photos"] = True
        assert date_str == "2023-07-07"
        assert path.name == entry_path.name

    async def fake_song(date_str, path, tz_offset=None):
        called["songs"] = True
        assert date_str == "2023-07-07"
        assert path.name == entry_path.name

    async def fake_media(date_str, path, tz_offset=None):
        called["media"] = True
        assert date_str == "2023-07-07"
        assert path.name == entry_path.name

    monkeypatch.setattr(main, "update_photo_metadata", fake_photo)
    monkeypatch.setattr(main, "update_song_metadata", fake_song)
    monkeypatch.setattr(main, "update_media_metadata", fake_media)

    resp = test_client.post("/api/entry/2023-07-07/metadata")
    assert resp.status_code == 200
    assert resp.json()["status"] == "success"
    assert all(called.values())


def test_refresh_entry_metadata_invalid_date(test_client):
    """Invalid entry dates return a 400 before trying to load metadata."""

    resp = test_client.post("/api/entry/not-a-date/metadata")
    assert resp.status_code == 400


def test_archive_shows_photo_icon(test_client, monkeypatch):
    """Entries with a companion photo file show an icon in the archive."""

    async def fake_fetch(_date_str: str, media_type: str = "IMAGE"):
        _ = media_type
        return [
            {
                "id": "123",
                "originalFileName": "img1.jpg",
                "fileCreatedAt": "2023-02-02T08:00:00Z",
            }
        ]

    monkeypatch.setattr(immich_utils, "fetch_assets_for_date", fake_fetch)
    payload = {"date": "2023-02-02", "content": "e", "prompt": "p"}
    test_client.post("/entry", json=payload)

    resp = test_client.get("/archive")
    assert resp.status_code == 200
    assert "📸" in resp.text


def test_view_entry_updates_photo_metadata(test_client, monkeypatch):
    """Viewing an entry should poll Immich for new photos."""
    called = {"flag": False}

    async def fake_update(_date, _path):
        called["flag"] = True

    monkeypatch.setattr(main, "update_photo_metadata", fake_update)

    (main.DATA_DIR / "2023-03-03.md").write_text(
        "# Prompt\nP\n\n# Entry\nE", encoding="utf-8"
    )

    resp = test_client.get("/archive/2023-03-03")
    assert resp.status_code == 200
    assert called["flag"]


def test_view_entry_shows_photos(test_client):
    """Thumbnail images from photos.json are displayed on the entry page."""
    md_path = main.DATA_DIR / "2023-04-04.md"
    md_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    photos = [
        {
            "url": "http://example.com/full1",
            "thumb": "http://example.com/t1",
            "caption": "one",
        },
        {
            "url": "http://example.com/full2",
            "thumb": "http://example.com/t2",
            "caption": "two",
        },
    ]
    json_path = main.DATA_DIR / ".meta" / "2023-04-04.photos.json"
    json_path.parent.mkdir(exist_ok=True)
    json_path.write_text(json.dumps(photos), encoding="utf-8")

    resp = test_client.get("/archive/2023-04-04")
    assert resp.status_code == 200
    assert "http://example.com/t1" in resp.text
    assert "http://example.com/t2" in resp.text


def test_view_entry_shows_songs(test_client):
    """Song info from songs.json should appear on the entry page."""

    md_path = main.DATA_DIR / "2023-07-07.md"
    md_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    songs = [
        {"track": "s1", "artist": "a1", "plays": 2},
        {"track": "s2", "artist": "a2", "plays": 1},
    ]
    json_path = main.DATA_DIR / ".meta" / "2023-07-07.songs.json"
    json_path.parent.mkdir(exist_ok=True)
    json_path.write_text(json.dumps(songs), encoding="utf-8")

    resp = test_client.get("/archive/2023-07-07")
    assert resp.status_code == 200
    assert "s1" in resp.text
    assert "a1" in resp.text


def test_archive_shows_song_icon(test_client):
    """Entries with songs show an icon in the archive."""

    md_path = main.DATA_DIR / "2024-02-02.md"
    md_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    json_path = main.DATA_DIR / ".meta" / "2024-02-02.songs.json"
    json_path.parent.mkdir(exist_ok=True)
    json_path.write_text(json.dumps([{"track": "t", "artist": "a"}]), encoding="utf-8")

    resp = test_client.get("/archive")
    assert resp.status_code == 200
    assert "🎵" in resp.text


def test_archive_filter_has_songs(test_client):
    """Entries can be filtered by those containing songs."""

    md1 = main.DATA_DIR / "2025-01-01.md"
    md1.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    songs_path = main.DATA_DIR / ".meta" / "2025-01-01.songs.json"
    songs_path.parent.mkdir(exist_ok=True)
    songs_path.write_text(json.dumps([{"track": "t", "artist": "a"}]), encoding="utf-8")

    md2 = main.DATA_DIR / "2025-01-02.md"
    md2.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    resp = test_client.get("/archive", params={"filter": "has_songs"})
    if resp.status_code != 200:
        pytest.fail(f"Unexpected status code: {resp.status_code}")
    if "2025-01-01" not in resp.text:
        pytest.fail("'2025-01-01' not found in response")
    if "2025-01-02" in resp.text:
        pytest.fail("'2025-01-02' unexpectedly found in response")


def test_archive_sort_by_songs(test_client):
    """Entries can be sorted by songs metadata."""

    md1 = main.DATA_DIR / "2026-01-01.md"
    md1.write_text("# Prompt\nP1\n\n# Entry\nE1", encoding="utf-8")
    path1 = main.DATA_DIR / ".meta" / "2026-01-01.songs.json"
    path1.parent.mkdir(exist_ok=True)
    path1.write_text(json.dumps([{"track": "b"}]), encoding="utf-8")

    md2 = main.DATA_DIR / "2026-01-02.md"
    md2.write_text("# Prompt\nP2\n\n# Entry\nE2", encoding="utf-8")
    path2 = main.DATA_DIR / ".meta" / "2026-01-02.songs.json"
    path2.parent.mkdir(exist_ok=True)
    path2.write_text(json.dumps([{"track": "a"}]), encoding="utf-8")

    resp = test_client.get("/archive", params={"sort_by": "songs"})
    if resp.status_code != 200:
        pytest.fail(f"Unexpected status code: {resp.status_code}")
    if resp.text.find("2026-01-02") >= resp.text.find("2026-01-01"):
        pytest.fail("Entries not sorted by songs metadata")


def test_view_entry_shows_media(test_client):
    """Media info from media.json should appear on the entry page."""

    md_path = main.DATA_DIR / "2027-01-01.md"
    md_path.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    media_items = [
        {"title": "Ep1", "series": "Show"},
        {"title": "Movie", "series": ""},
    ]
    json_path = main.DATA_DIR / ".meta" / "2027-01-01.media.json"
    json_path.parent.mkdir(exist_ok=True)
    json_path.write_text(json.dumps(media_items), encoding="utf-8")

    resp = test_client.get("/archive/2027-01-01")
    if resp.status_code != 200:
        pytest.fail(f"Unexpected status code: {resp.status_code}")
    if "Show - Ep1" not in resp.text:
        pytest.fail("'Show - Ep1' not found in response")
    if "Movie" not in resp.text:
        pytest.fail("'Movie' not found in response")


def test_archive_filter_has_media(test_client):
    """Entries can be filtered by those containing movies/TV."""

    md1 = main.DATA_DIR / "2028-01-01.md"
    md1.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")
    media_path = main.DATA_DIR / ".meta" / "2028-01-01.media.json"
    media_path.parent.mkdir(exist_ok=True)
    media_path.write_text(json.dumps([{"title": "M"}]), encoding="utf-8")

    md2 = main.DATA_DIR / "2028-01-02.md"
    md2.write_text("# Prompt\nP\n\n# Entry\nE", encoding="utf-8")

    resp = test_client.get("/archive", params={"filter": "has_media"})
    if resp.status_code != 200:
        pytest.fail(f"Unexpected status code: {resp.status_code}")
    if "2028-01-01" not in resp.text:
        pytest.fail("'2028-01-01' not found in response")
    if "2028-01-02" in resp.text:
        pytest.fail("'2028-01-02' unexpectedly found in response")


def test_asset_proxy_download(test_client, monkeypatch):
    """Asset proxy endpoint should fetch original file from Immich."""

    class FakeClient:
        """Async HTTP client stub used to capture requests."""

        def __init__(self):
            self.request_url = None
            self.request_headers = None
            self.request_timeout = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None, timeout=None):
            """Record request details and return a fake image response."""
            self.request_url = url
            self.request_headers = headers
            self.request_timeout = timeout

            class Resp:  # pylint: disable=too-few-public-methods
                """Minimal response stub returned by ``FakeClient``."""

                status_code = 200
                headers = {"content-type": "image/jpeg"}
                content = b"img"

            return Resp()

    client = FakeClient()
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(main, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main, "IMMICH_API_KEY", "secret")
    monkeypatch.setattr(main.config, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main.config, "IMMICH_API_KEY", "secret")
    monkeypatch.setattr(main, "IMMICH_ALLOWED_HOSTS", {"example"})

    resp = test_client.get("/api/asset/abc")

    assert resp.status_code == 200
    assert resp.content == b"img"
    assert resp.headers["content-type"] == "image/jpeg"
    assert client.request_url == "http://example/api/assets/abc/original"
    assert client.request_headers == {"x-api-key": "secret"}
    assert client.request_timeout == 10


def test_asset_proxy_invalid_asset_id(test_client, monkeypatch, caplog):
    """Invalid asset identifiers should return a 400 error."""

    monkeypatch.setattr(main, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main.config, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main, "IMMICH_ALLOWED_HOSTS", {"example"})

    class BoomClient:
        """Async client stub that should never be instantiated."""

        async def __aenter__(self):  # pragma: no cover - should not run
            raise AssertionError("client should not be created")

        async def __aexit__(self, exc_type, exc, tb):  # pragma: no cover
            return False

    monkeypatch.setattr(main.httpx, "AsyncClient", BoomClient)

    with caplog.at_level(logging.WARNING):
        resp = test_client.get("/api/asset/invalid!id")

    assert resp.status_code == 400
    assert "Invalid asset id" in caplog.text


def test_asset_proxy_disallowed_host(test_client, monkeypatch, caplog):
    """Requests should be blocked when IMMICH_URL host is not allowed."""

    monkeypatch.setattr(main, "IMMICH_URL", "http://badhost/api")
    monkeypatch.setattr(main.config, "IMMICH_URL", "http://badhost/api")
    monkeypatch.setattr(main, "IMMICH_ALLOWED_HOSTS", {"example"})

    class BoomClient:
        """Async client stub that should never be instantiated."""

        async def __aenter__(self):  # pragma: no cover - should not run
            raise AssertionError("client should not be created")

        async def __aexit__(self, exc_type, exc, tb):  # pragma: no cover
            return False

    monkeypatch.setattr(main.httpx, "AsyncClient", BoomClient)

    with caplog.at_level(logging.WARNING):
        resp = test_client.get("/api/asset/abc")

    assert resp.status_code == 400
    assert "Blocked Immich host" in caplog.text


def test_refresh_config_vars_adds_immich_host(monkeypatch):
    """Host from IMMICH_URL should be included in allowed host set."""
    monkeypatch.setattr(main.config, "IMMICH_URL", "http://photos.example.com/api")

    main._refresh_config_vars()  # pylint: disable=protected-access
    assert "photos.example.com" in main.IMMICH_ALLOWED_HOSTS

    # Restore default configuration for subsequent tests
    monkeypatch.setattr(main.config, "IMMICH_URL", None)
    main._refresh_config_vars()  # pylint: disable=protected-access


def test_thumbnail_proxy_download(test_client, monkeypatch):
    """Thumbnail proxy endpoint should fetch thumbnail from Immich."""

    class FakeClient:
        """Async HTTP client stub used to capture requests."""

        def __init__(self):
            self.request_url = None
            self.request_headers = None
            self.request_timeout = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, headers=None, timeout=None):
            """Capture request details and return a fake response."""
            self.request_url = url
            self.request_headers = headers
            self.request_timeout = timeout

            class Resp:  # pylint: disable=too-few-public-methods
                """Simple fake HTTP response."""

                status_code = 200
                headers = {"content-type": "image/jpeg"}
                content = b"img"

            return Resp()

    client = FakeClient()
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(main, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main, "IMMICH_API_KEY", "secret")
    monkeypatch.setattr(main.config, "IMMICH_URL", "http://example/api")
    monkeypatch.setattr(main.config, "IMMICH_API_KEY", "secret")
    monkeypatch.setattr(main, "IMMICH_ALLOWED_HOSTS", {"example"})

    resp = test_client.get("/api/thumbnail/abc", params={"size": "preview"})

    assert resp.status_code == 200
    assert resp.content == b"img"
    assert resp.headers["content-type"] == "image/jpeg"
    assert client.request_url == "http://example/api/assets/abc/thumbnail?size=preview"
    assert client.request_headers == {"x-api-key": "secret"}
    assert client.request_timeout == 10


def test_reverse_geocode_network_error(test_client, monkeypatch):
    """Network failures should return fallback coordinates when reverse API is unreachable."""

    class BadClient:
        """Minimal async client that always raises a connection error."""

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(
            self, url, params=None, headers=None, timeout=None
        ):  # pylint: disable=unused-argument
            """Simulate a failed request."""
            raise httpx.ConnectError("boom", request=httpx.Request("GET", url))

    monkeypatch.setattr(main.httpx, "AsyncClient", BadClient)

    resp = test_client.get(
        "/api/reverse_geocode", params={"lat": 1.2345, "lon": 2.3456}
    )

    assert resp.status_code == 200
    payload = resp.json()
    assert payload["display_name"] == "1.2345, 2.3456"
    assert payload["city"] is None
    assert payload["region"] is None
    assert payload["country"] is None


def test_reverse_geocode_locationiq_params(test_client, monkeypatch):
    """LocationIQ requests include API key and coordinate parameters."""

    class FakeClient:
        """Async client stub that records LocationIQ request parameters."""

        def __init__(self):
            self.request_params = None

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def get(self, url, params=None, headers=None, timeout=None):
            self.request_params = params or {}

            class Resp:  # pylint: disable=too-few-public-methods
                """Simple response that mimics the LocationIQ payload."""

                status_code = 200
                headers = {}

                def json(self):
                    return {
                        "display_name": "X",
                        "address": {"city": "C", "state": "S", "country": "CO"},
                    }

                def raise_for_status(self):
                    return None

            return Resp()

    client = FakeClient()
    monkeypatch.setattr(main.httpx, "AsyncClient", lambda: client)
    monkeypatch.setattr(main.config, "LOCATIONIQ_API_KEY", "abc123")

    resp = test_client.get("/api/reverse_geocode", params={"lat": 1.0, "lon": 2.0})
    assert resp.status_code == 200
    assert client.request_params["key"] == "abc123"
    assert float(client.request_params["lat"]) == 1.0
    assert float(client.request_params["lon"]) == 2.0


def test_new_prompt_endpoint(test_client, monkeypatch):
    """/api/new_prompt returns a generated prompt."""

    captured: dict[str, object] = {}

    async def fake_prompt(*, mood=None, energy=None, style=None, debug=False):
        captured["mood"] = mood
        captured["energy"] = energy
        captured["style"] = style
        captured["debug"] = debug
        return {"prompt": "P", "category": "Test"}

    monkeypatch.setattr(main, "generate_prompt", fake_prompt)

    resp = test_client.get("/api/new_prompt?mood=ok&energy=2&style=memory")

    assert resp.status_code == 200
    assert resp.json() == {"prompt": "P", "category": "Test"}
    assert captured["mood"] == "ok"
    assert captured["energy"] == 2
    assert captured["style"] == "memory"
    assert captured["debug"] is False


def test_new_prompt_endpoint_no_params(test_client, monkeypatch):
    """/api/new_prompt still returns a prompt without optional params."""

    async def fake_prompt(*, mood=None, energy=None, style=None, debug=False):
        assert mood is None and energy is None and style is None and debug is False
        return {"prompt": "P", "category": "Test"}

    monkeypatch.setattr(main, "generate_prompt", fake_prompt)

    resp = test_client.get("/api/new_prompt")

    assert resp.status_code == 200
    assert resp.json() == {"prompt": "P", "category": "Test"}


def test_new_prompt_endpoint_debug_param(test_client, monkeypatch):
    """/api/new_prompt forwards the debug flag."""

    captured: dict[str, object] = {}

    async def fake_prompt(*, mood=None, energy=None, style=None, debug=False):
        captured["debug"] = debug
        return {"prompt": "P", "category": "Test"}

    monkeypatch.setattr(main, "generate_prompt", fake_prompt)

    resp = test_client.get("/api/new_prompt?debug=true")

    assert resp.status_code == 200
    assert resp.json() == {"prompt": "P", "category": "Test"}
    assert captured["debug"] is True


def test_save_entry_after_refresh(test_client, monkeypatch):
    """Entries saved after fetching a new prompt use that prompt."""

    async def fake_prompt(
        *, mood=None, energy=None, style=None, debug=False
    ):  # pylint: disable=unused-argument
        return {"prompt": "New", "category": "Cat"}

    monkeypatch.setattr(main, "generate_prompt", fake_prompt)

    resp = test_client.get("/api/new_prompt")
    assert resp.status_code == 200
    data = resp.json()

    payload = {
        "date": "2030-01-01",
        "content": "entry",
        "prompt": data["prompt"],
        "category": data["category"],
    }
    resp2 = test_client.post("/entry", json=payload)

    assert resp2.status_code == 200
    text = (main.DATA_DIR / "2030-01-01.md").read_text(encoding="utf-8")
    assert "New" in text


def test_basic_auth_required(monkeypatch):
    """Requests without credentials should be rejected when auth is enabled."""
    monkeypatch.setenv("BASIC_AUTH_USERNAME", "user")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "pass")
    import importlib

    from echo_journal import config

    importlib.reload(config)
    mod = importlib.reload(main)
    client = TestClient(mod.app)
    client.get("/")
    token = client.cookies.get("csrftoken")
    if token:
        client.headers.update({"X-CSRF-Token": token})
    client.get("/")
    token = client.cookies.get("csrftoken")
    if token:
        client.headers.update({"X-CSRF-Token": token})

    resp = client.get("/")
    assert resp.status_code == 401

    token = base64.b64encode(b"user:pass").decode()
    resp2 = client.get("/", headers={"Authorization": f"Basic {token}"})
    assert resp2.status_code == 200


@pytest.mark.parametrize(
    "header",
    [
        "Basic not_base64",
        f"Basic {base64.b64encode(b'useronly').decode()}",
    ],
)
def test_basic_auth_malformed_headers_logged(monkeypatch, caplog, header):
    """Malformed Basic headers should be rejected and logged."""
    monkeypatch.setenv("BASIC_AUTH_USERNAME", "user")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "pass")
    import importlib

    from echo_journal import config

    importlib.reload(config)
    mod = importlib.reload(main)
    client = TestClient(mod.app)

    called = {}

    def fake_warn(msg, *args, **kwargs):
        called["msg"] = msg % args if args else msg

    monkeypatch.setattr(mod.auth_logger, "warning", fake_warn)

    resp = client.get("/", headers={"Authorization": header})
    assert resp.status_code == 401
    assert "Invalid Basic auth header" in called.get("msg", "")


def test_settings_endpoints(tmp_path, monkeypatch):
    """/api/settings is available without auth when disabled and persists values."""
    settings_file = tmp_path / "settings.yaml"
    settings_file.write_text("FOO: baz\n", encoding="utf-8")

    import importlib

    from echo_journal import config, settings_utils

    monkeypatch.setattr(settings_utils, "SETTINGS_PATH", settings_file)

    # Ensure auth is disabled and reload modules
    monkeypatch.delenv("BASIC_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    importlib.reload(config)
    mod = importlib.reload(main)
    client = TestClient(mod.app)

    # Patch helpers
    monkeypatch.setattr(mod, "load_settings", settings_utils.load_settings)
    monkeypatch.setattr(mod, "save_settings", settings_utils.save_settings)

    # With auth disabled, endpoints should succeed
    resp = client.get("/api/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert body["FOO"] == "baz"

    resp2 = client.post(
        "/api/settings",
        json={"BAR": "qux"},
        headers={"X-CSRF-Token": client.cookies.get("csrftoken", "")},
    )
    assert resp2.status_code == 200
    assert resp2.json()["BAR"] == "qux"
    assert "BAR: qux" in settings_file.read_text(encoding="utf-8")

    # Enable authentication and reload modules
    monkeypatch.setenv("BASIC_AUTH_USERNAME", "user")
    monkeypatch.setenv("BASIC_AUTH_PASSWORD", "pass")
    importlib.reload(config)
    mod = importlib.reload(main)
    client = TestClient(mod.app)

    monkeypatch.setattr(mod, "load_settings", settings_utils.load_settings)
    monkeypatch.setattr(mod, "save_settings", settings_utils.save_settings)

    token = base64.b64encode(b"user:pass").decode()
    resp3 = client.get("/api/settings", headers={"Authorization": f"Basic {token}"})
    assert resp3.status_code == 200
    body = resp3.json()
    assert body["FOO"] == "baz"
    assert body["BASIC_AUTH_USERNAME"] == "user"

    resp4 = client.post(
        "/api/settings",
        json={"BAR": "new"},
        headers={
            "Authorization": f"Basic {token}",
            "X-CSRF-Token": client.cookies.get("csrftoken", ""),
        },
    )
    assert resp4.status_code == 200
    body = resp4.json()
    assert body["BAR"] == "new"
    assert "BAR: new" in settings_file.read_text(encoding="utf-8")

    # Reset modules for subsequent tests
    monkeypatch.delenv("BASIC_AUTH_USERNAME", raising=False)
    monkeypatch.delenv("BASIC_AUTH_PASSWORD", raising=False)
    importlib.reload(config)
    importlib.reload(main)


def test_ai_prompt_missing_key(test_client, monkeypatch):
    """AI endpoint returns 503 when API key is missing."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    token = base64.b64encode(b"user:pass").decode()
    resp = test_client.get(
        "/api/ai_prompt?mood=meh&energy=2", headers={"Authorization": f"Basic {token}"}
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "AI prompt unavailable"


def test_ai_prompt_external_failure(test_client, monkeypatch):
    """AI endpoint returns 503 when external service fails."""
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")

    async def fake_fetch(anchor):
        return None

    monkeypatch.setattr(ai_prompt_utils, "fetch_ai_prompt", fake_fetch)
    token = base64.b64encode(b"user:pass").decode()
    resp = test_client.get(
        "/api/ai_prompt?mood=meh&energy=2", headers={"Authorization": f"Basic {token}"}
    )
    assert resp.status_code == 503
    assert resp.json()["detail"] == "AI prompt unavailable"


def test_ai_prompt_defaults_anchor(test_client, monkeypatch):
    """Endpoint falls back to a 'soft' anchor when params are missing."""

    async def fake_fetch(anchor):
        fake_fetch.called_with = anchor
        return {"prompt": "hi", "anchor": anchor, "tags": [], "id": "x"}

    monkeypatch.setattr(ai_prompt_utils, "fetch_ai_prompt", fake_fetch)
    monkeypatch.setattr(main, "fetch_ai_prompt", fake_fetch)
    monkeypatch.setattr(main, "PROMPTS_FILE", PROMPTS_FILE)
    monkeypatch.setattr(main.config, "PROMPTS_FILE", PROMPTS_FILE)
    token = base64.b64encode(b"user:pass").decode()
    resp = test_client.get(
        "/api/ai_prompt", headers={"Authorization": f"Basic {token}"}
    )
    assert resp.status_code == 200
    assert resp.json()["anchor"] == "soft"
    assert fake_fetch.called_with == "soft"
