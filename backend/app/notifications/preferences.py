"""Notification preferences: category × channel switches stored on `users.notification_preferences`.

Stored shape: `{"PAYMENTS": {"email": true, "push": false, "in_app": true}, …}`. Missing
entries fall back to the defaults below. Mandatory (security) events ignore them.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict

from app.notifications.events import Category, Channel, EventSpec

DEFAULTS: dict[Category, dict[Channel, bool]] = {
    Category.PAYMENTS: {Channel.IN_APP: True, Channel.EMAIL: True, Channel.PUSH: True},
    Category.JOBS: {Channel.IN_APP: True, Channel.EMAIL: True, Channel.PUSH: True},
    Category.ACCOUNT: {Channel.IN_APP: True, Channel.EMAIL: True, Channel.PUSH: False},
    Category.MARKETING: {Channel.IN_APP: True, Channel.EMAIL: False, Channel.PUSH: False},
}


class ChannelSwitches(BaseModel):
    """Which channels are on for one category."""

    model_config = ConfigDict(extra="forbid")

    in_app: bool | None = None
    email: bool | None = None
    push: bool | None = None


Preferences = dict[Category, dict[Channel, bool]]


def resolve(stored: dict[str, Any] | None) -> Preferences:
    """Defaults overlaid with the user's stored switches; unknown keys are ignored."""
    resolved = {category: dict(channels) for category, channels in DEFAULTS.items()}
    for raw_category, raw_switches in (stored or {}).items():
        if raw_category not in Category.__members__ or not isinstance(raw_switches, dict):
            continue
        for raw_channel, enabled in raw_switches.items():
            if raw_channel in {c.value for c in Channel} and isinstance(enabled, bool):
                resolved[Category(raw_category)][Channel(raw_channel)] = enabled
    return resolved


def merge(
    stored: dict[str, Any] | None, changes: dict[Category, ChannelSwitches]
) -> dict[str, Any]:
    """Stored preferences with `changes` applied (None leaves a switch unchanged)."""
    result: dict[str, Any] = {k: dict(v) for k, v in (stored or {}).items() if isinstance(v, dict)}
    for category, switches in changes.items():
        entry = result.setdefault(category.value, {})
        for channel, enabled in switches.model_dump(exclude_none=True).items():
            entry[channel] = enabled
    return result


def allows(preferences: Preferences, spec: EventSpec, channel: Channel) -> bool:
    """Whether `spec` may use `channel` for a user with these preferences."""
    if channel not in spec.channels:
        return False
    if spec.mandatory:
        return True
    return preferences[spec.category][channel]
