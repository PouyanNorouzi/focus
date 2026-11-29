from datetime import UTC, datetime, timedelta

import pytest

from focus.calendar import Event
from focus.policy import FocusPolicy, RequestError

NOW = datetime(2026, 11, 28, 18, tzinfo=UTC)


def at(minutes):
    return NOW + timedelta(minutes=minutes)


def policy():
    return FocusPolicy(("project", "workout"), wait=300, duration=1800)


def test_unspecified_manual_duration_and_shorter_repeats():
    state = policy()
    state.manual_on(None, NOW)
    state.manual_on(2, at(10))
    assert state.status(at(10)).until == at(60)
    state.manual_on(65, at(10))
    assert state.status(at(60)).until == at(75)
    assert not state.status(at(75)).locked


def test_manual_lock_bridges_a_future_calendar_lock():
    state = policy()
    state.events = [
        Event(at(20), at(45), "Project"),
        Event(at(40), at(80), "Workout"),
    ]
    state.manual_on(30, NOW)
    assert state.status(NOW).until == at(80)
    assert state.status(at(20)).title == "Project"
    assert state.status(at(35)).until == at(80)
    assert not state.status(at(80)).locked


def test_override_stops_at_original_block_end_during_overlap():
    state = policy()
    state.events = [
        Event(at(-5), at(20), "Project"),
        Event(at(10), at(60), "Workout"),
    ]
    reasons = []
    state.request_override("watch a tutorial", NOW, reasons.append, elapsed=0)
    assert reasons == ["watch a tutorial"]
    assert not state.youtube_open(at(4), 240)
    assert state.youtube_open(at(5), 300)
    assert state.youtube_open(at(19), 1140)
    assert not state.youtube_open(at(20), 1200)
    assert state.status(at(20)).locked
    assert state.status(at(20)).until == at(60)


def test_override_duration_and_manual_extension():
    state = policy()
    state.manual_on(70, NOW)
    state.request_override("reference a video", NOW, lambda _: None, elapsed=0)
    assert state.youtube_open(at(34), 2040)
    assert not state.youtube_open(at(35), 2100)

    state.manual_on(10, at(70))
    state.request_override("reference a video", at(70), lambda _: None, elapsed=4200)
    state.manual_on(50, at(71))
    assert state.youtube_open(at(79), 4740)
    assert not state.youtube_open(at(80), 4800)
    assert state.status(at(80)).locked


def test_override_cannot_outlive_a_changed_event():
    state = policy()
    state.events = [Event(at(-5), at(25), "Project")]
    state.request_override("watch a tutorial", NOW, lambda _: None, elapsed=0)
    assert state.youtube_open(at(7), 420)
    state.events = [Event(at(-5), at(35), "Project")]
    assert not state.youtube_open(at(8), 480)
    assert state.override is None
    assert state.status(at(8)).locked


def test_override_does_not_transfer_to_an_identical_event_with_another_uid():
    state = policy()
    state.events = [Event(at(-5), at(25), "Project", uid="original")]
    state.request_override("watch a tutorial", NOW, lambda _: None, elapsed=0)
    state.events = [Event(at(-5), at(25), "Project", uid="replacement")]
    assert not state.youtube_open(at(8), 480)
    assert state.status(at(8)).locked


def test_failed_and_duplicate_requests_leave_the_original_schedule():
    state = policy()
    reasons = []
    with pytest.raises(RequestError):
        state.request_override("reason", NOW, reasons.append, elapsed=0)
    state.manual_on(5, NOW)
    with pytest.raises(RequestError):
        state.request_override("reason", NOW, reasons.append, elapsed=0)
    assert reasons == []

    def fail(_):
        raise OSError("read-only state directory")

    state.manual_on(20, NOW)
    with pytest.raises(OSError):
        state.request_override("reason", NOW, fail, elapsed=0)
    assert state.override is None

    state.request_override("first reason", NOW, reasons.append, elapsed=0)
    with pytest.raises(RequestError):
        state.request_override("second reason", at(1), reasons.append, elapsed=60)
    with pytest.raises(RequestError):
        state.request_override("third reason", at(6), reasons.append, elapsed=360)
    assert reasons == ["first reason"]
    assert state.youtube_open(at(5), 300)


def test_youtube_wait_and_duration_use_elapsed_time_across_clock_jumps():
    state = policy()
    state.events = [Event(at(-30), at(60), "Project")]
    state.request_override("tutorial", NOW, lambda _: None, elapsed=0)
    assert not state.youtube_open(at(15), elapsed=1)
    assert state.youtube_open(at(5), elapsed=300)
    assert state.youtube_open(at(2), elapsed=2099)
    assert not state.youtube_open(at(2), elapsed=2100)


def test_youtube_still_closes_at_calendar_end_after_forward_jump():
    state = policy()
    state.events = [Event(at(-5), at(20), "Project"), Event(at(10), at(60), "Workout")]
    state.request_override("tutorial", NOW, lambda _: None, elapsed=0)
    assert state.youtube_open(at(5), elapsed=300)
    assert not state.youtube_open(at(20), elapsed=301)
    assert state.status(at(20)).locked


def test_backward_clock_correction_uses_original_calendar_end():
    state = policy()
    state.events = [Event(at(-5), at(10), "Project")]
    state.request_override("tutorial", NOW, lambda _: None, elapsed=0)
    assert state.youtube_open(at(5), elapsed=300)
    assert state.youtube_open(at(5), elapsed=600)
    assert state.override_window(at(5), 600)[1] == at(10)
    assert not state.youtube_open(at(10), elapsed=900)
