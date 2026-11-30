"""One plain line saying whether a profile is active on a mouse now, and why."""

from __future__ import annotations

from dataclasses import dataclass

from .profiles import Window


@dataclass(frozen=True)
class ActiveLine:
    text: str
    link: str | None      # 'pin', 'unpin' or None
    active: str | None    # the profile the service runs on this mouse now


def focused(status) -> Window:
    focus = (status or {}).get('focus') or {}
    return Window(**{name: str(focus.get(name) or '') for name in ('address', 'app_class', 'title', 'executable')})


def reason(config, model, state, window) -> tuple[str, str]:
    """(long, short) reason the service runs its profile on this mouse."""
    if state.get('mode') == 'pinned':
        return 'pinned to this mouse', 'pinned'
    decision = config.decision(model, window, automatic=True)
    if decision.profile_id != state.get('profile'):
        return 'chosen by the background service', 'chosen by the service'
    if decision.source == 'rule':
        rule = config.rules[decision.rule_index]
        text = (f'window title matches {rule.title}' if rule.title else
                f'app is {rule.app_class}' if rule.app_class else f'program is {rule.executable}')
        return text, text
    if not window.address:
        return 'no window is focused', 'no window focused'
    seen = window.app_class or window.title or window.executable or 'this window'
    return f'no window rule matches {seen}', f'no rule matches {seen}'


def active_line(config, model, picked, status) -> ActiveLine:
    pinned = config.pinned.get(model)
    if status is None:
        text = 'Background service isn’t reachable, so no profile is active'
        return ActiveLine(text, 'unpin' if pinned else None, None)
    state = status['devices'][model]
    if not state.get('active'):
        text = ('Not active now · waiting for this mouse' if state.get('requested') else
                'Not active now · Gillete isn’t controlling this mouse')
        return ActiveLine(text, 'unpin' if pinned else 'pin' if picked != pinned else None, None)
    active = state.get('profile')
    why, short = reason(config, model, state, focused(status))
    link = 'unpin' if state.get('mode') == 'pinned' else 'pin' if active != picked else None
    if active == picked:
        return ActiveLine('Active now · ' + why, link, active)
    name = config.profiles[active].name if active in config.profiles else active
    return ActiveLine(f'Not active now · {name} is ({short})', link, active)
