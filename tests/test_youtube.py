import pytest

from shelly import platform as plat
from shelly.commands import apps as app_commands
from shelly.core import appbook
from shelly.core.engine import run_chain, run_line

_WATCH_URL = "https://www.youtube.com/watch?v=Abc_123-XYZ"
_SEARCH_URL = "https://www.youtube.com/results?search_query=outdoor+boys"


def test_play_opens_first_regular_video_and_sets_system_volume(
    work, fake, youtube_search
):
    result = run_line('open youtube play "outdoor boys" volume 50')

    assert result.ok
    assert fake.urls == [_WATCH_URL]
    assert fake.volumes == [(50, False)]
    assert "Outdoor Boys sample result" in result.message
    assert "system volume to 50" in result.message
    assert youtube_search.requests == [(_SEARCH_URL, app_commands._YOUTUBE_TIMEOUT)]
    assert youtube_search.read_sizes == [app_commands._YOUTUBE_MAX_PAGE_BYTES + 1]


def test_play_in_browser_and_yt_alias_keep_working(work, fake, youtube_search):
    result = run_line('open yt play "outdoor boys" in brave')

    assert result.ok
    assert fake.urls_in == [("brave", _WATCH_URL)]
    assert fake.urls == []


@pytest.mark.parametrize("joining", ["and", "and then"])
def test_play_keeps_working_in_and_chains(work, fake, youtube_search, joining):
    results = run_chain(
        f'open youtube play "outdoor boys" {joining} say after',
        lambda result: result,
    )

    assert all(result.ok for result in results)
    assert fake.urls == [_WATCH_URL]
    assert any(result.message == "after" for result in results)


def test_search_does_not_fetch_a_play_result(work, fake, youtube_search):
    result = run_line('open youtube search "outdoor boys"')

    assert result.ok
    assert fake.urls == [_SEARCH_URL]
    assert youtube_search.requests == []


@pytest.mark.parametrize("value", ["-1", "101", "nope"])
def test_invalid_play_volume_fails_before_fetch_or_open(
    work, fake, youtube_search, value
):
    result = run_line(f'open youtube play "outdoor boys" volume {value}')

    assert not result.ok
    assert "Volume is a number from 0 to 100" in result.message
    assert youtube_search.requests == []
    assert fake.urls == []
    assert fake.volumes == []


@pytest.mark.parametrize("value", [0, 100])
def test_play_volume_accepts_both_endpoints(work, fake, youtube_search, value):
    result = run_line(f'open youtube play "outdoor boys" volume {value}')

    assert result.ok
    assert fake.urls == [_WATCH_URL]
    assert fake.volumes == [(value, False)]


@pytest.mark.parametrize(
    ("page", "reason"),
    [
        ("youtube_consent.html", "consent page"),
        ("youtube_changed_layout.html", "layout has changed"),
    ],
)
def test_unusable_results_fall_back_to_search_and_explain(
    work, fake, youtube_search, page, reason
):
    youtube_search.set_page(page)

    result = run_line('open youtube play "outdoor boys"')

    assert result.ok
    assert fake.urls == [_SEARCH_URL]
    assert reason in result.message


def test_network_failure_falls_back_to_search(work, fake, youtube_search):
    youtube_search.set_error(TimeoutError("offline"))

    result = run_line('open youtube play "outdoor boys" volume 20')

    assert result.ok
    assert fake.urls == [_SEARCH_URL]
    assert "search request failed" in result.message
    assert "offline" in result.message
    assert fake.volumes == [(20, False)]


def test_page_size_is_limited_and_failure_falls_back(
    work, fake, youtube_search, monkeypatch
):
    monkeypatch.setattr(app_commands, "_YOUTUBE_MAX_PAGE_BYTES", 20)

    result = run_line('open youtube play "outdoor boys"')

    assert result.ok
    assert fake.urls == [_SEARCH_URL]
    assert "size limit" in result.message
    assert youtube_search.read_sizes == [21]


def test_volume_failure_does_not_prevent_opening_video(
    work, fake, youtube_search, monkeypatch
):
    def unsupported(_percent, *, music_only):
        raise plat.PlatformError("volume controls aren't available")

    monkeypatch.setattr(fake, "set_volume", unsupported)

    result = run_line('open youtube play "outdoor boys" volume 50')

    assert result.ok
    assert fake.urls == [_WATCH_URL]
    assert "couldn't change system volume" in result.message


def test_custom_app_play_action_is_unchanged(work, fake, youtube_search):
    appbook.append_user_section(
        "customsite",
        {"type": "web", "home": "https://example.com"},
        {"play": "https://example.com/search?q={query}"},
    )
    appbook.set_book(None)

    result = run_line('open customsite play "outdoor boys"')

    assert result.ok
    assert fake.urls == ["https://example.com/search?q=outdoor+boys"]
    assert youtube_search.requests == []
