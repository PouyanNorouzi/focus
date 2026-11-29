"""Combine calendar locks, manual locks, and the YouTube override."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from .calendar import Event, State, evaluate, event_locks


class RequestError(ValueError):
    """A command the daemon cannot accept."""


@dataclass(frozen=True)
class Override:
    start: datetime
    end: datetime
    event: Event | None


class FocusPolicy:
    def __init__(self, keywords: tuple[str, ...], *, wait: int, duration: int):
        self.keywords = keywords
        self.wait = wait
        self.duration = duration
        self.events: list[Event] = []
        self.manual_until: datetime | None = None
        self.override: Override | None = None

    def status(self, now: datetime) -> State:
        calendar = evaluate(self.events, self.keywords, now)
        manual = self.manual_until
        if manual is None or manual <= now:
            self.manual_until = None
            return calendar
        if calendar.locked and calendar.until >= manual:
            return calendar

        # If the calendar is locked at the manual deadline, the two runs
        # touch or overlap. The calendar evaluator already joins its blocks.
        after_manual = evaluate(self.events, self.keywords, manual)
        until = after_manual.until if after_manual.locked else manual
        return State(True, calendar.title if calendar.locked else "Manual focus", until)

    def manual_on(self, minutes: int | None, now: datetime) -> None:
        if minutes is None:
            minutes = 60
        if type(minutes) is not int or minutes <= 0:
            raise RequestError("minutes must be a positive whole number")
        try:
            end = now + timedelta(minutes=minutes)
        except OverflowError:
            raise RequestError("manual lock duration is too large") from None
        self.manual_until = max(end, self.manual_until or end)

    def current_override(self, now: datetime) -> Override | None:
        override = self.override
        if override is not None and (
            now >= override.end
            or (override.event is not None and override.event not in self.events)
        ):
            self.override = None
        return self.override

    def youtube_open(self, now: datetime) -> bool:
        override = self.current_override(now)
        return override is not None and override.start <= now

    def request_override(
        self, reason: str, now: datetime, log_reason: Callable[[str], None]
    ) -> None:
        if self.current_override(now) is not None:
            raise RequestError("a YouTube override is already pending or active")
        source = max(
            (
                event
                for event in self.events
                if event.start <= now < event.end
                and event_locks(event.summary, self.keywords)
            ),
            key=lambda event: event.end,
            default=None,
        )
        deadline = source.end if source is not None else self.manual_until
        if deadline is None or deadline <= now:
            raise RequestError("a YouTube override requires an active lock")
        if self.wait >= (deadline - now).total_seconds():
            raise RequestError("the lock ends before the override can open")
        start = now + timedelta(seconds=self.wait)
        if self.duration < (deadline - start).total_seconds():
            deadline = start + timedelta(seconds=self.duration)

        log_reason(reason)
        self.override = Override(start, deadline, source)
