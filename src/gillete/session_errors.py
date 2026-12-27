"""How a mouse session can fail, and what each failure means for a retry."""

from contextlib import contextmanager
import errno
import logging

from evdev import ecodes

from .hid import TransportBusy
from .keyboard_map import KeyboardLost
from .protocol import (DamagedReply, JournalUnfinished, ModeNotHeld, ProtocolError, RecoveryRequired, UnexpectedInput,
                       WriteInterrupted, unanswered, unreachable_error)


logger = logging.getLogger(__name__)


def describe(error) -> str:
    return str(error) or type(error).__name__


class ChangeSaved(ValueError):
    """The change itself is on the mouse; a step after it failed."""


@contextmanager
def already_saved(step, outcome=None):
    """Say that the change itself is on the mouse when a step after it fails."""
    try:
        yield
    except (OSError, ValueError) as error:
        if outcome is not None and outcome.get('status') == 'unchanged':
            raise
        raise ChangeSaved(f'The change is saved on the mouse, but {step} failed: ' + describe(error)) from error


class SessionInterrupted(ProtocolError):
    """A known normal-mode restart or lost desktop monitor needs a new session."""


def key_name(code):
    name = ecodes.KEY.get(code) or ecodes.BTN.get(code) or str(code)
    return name[0] if isinstance(name, (list, tuple)) else name


class ButtonsHeld(SessionInterrupted):
    """A button was down when the session started; grabbing it would strand the press."""


class ModeReset(SessionInterrupted):
    """The mouse answered in normal mode after a sleep or a restart, and driver mode
    could not be resumed in place. It is awake, so reconnect at once."""


def held_buttons_error(held):
    # Lost input events can leave a key down in the kernel with nothing
    # pressed; only a fresh device node clears that.
    names = ', '.join(key_name(code) for code in sorted(held))
    return ButtonsHeld('Release all mouse buttons before enabling software remapping (held: ' + names
                       + '). If nothing is pressed, unplug and replug the mouse or its receiver.')


def ends_session(error) -> bool:
    """Whether a failed mouse command also ends the session, rather than only being reported.

    A connection failure is retried by the daemon. An unverified rollback is
    not: the mouse stays off until someone enables it again, and its journal
    keeps the original values for a restore. A damaged reply says that the
    mouse is there, so the session goes on.
    """
    return (isinstance(error, RecoveryRequired)
            or retryable_session_error(error) and not isinstance(error, DamagedReply))


def retryable_session_error(error):
    """Whether the failure that ended a session is retried. The whole policy:

    Retried after 5 s (the mouse stays requested):
      DeviceUnavailable               unplugged, asleep or out of range
      SessionInterrupted              mode lost, focus monitoring lost, the
                                      emergency stop not confirmed bound, or no
                                      room for the recovery journal
      UnexpectedInput                 a report outside the expected protocol
      JournalUnfinished               normal mode is back, but the disk did not
                                      take the journal's last line
      DeviceStatusError 1 or 4        the mouse was busy
      DamagedReply                    the replies were damaged on the way
      ModeNotHeld                     the mouse restarted while being taken over
      WriteInterrupted                it went away during a change the service
                                      made by itself or for a button
      reason 'keymap'                 KeyboardLost, a TimeoutError, or a failed
                                      hyprctl call while preparing or watching
                                      the virtual keymap, with the desktop
                                      session active (see retry_reason). The
                                      4th within 2 minutes drops the mouse.
    Permanent (the mouse is dropped):
      identity mismatch               ProtocolError: another mouse answered
      unverified recovery             any cleanup step whose outcome is not
                                      verified (cleanup_error vetoes a retry)
      configuration error             ConfigurationError from the profiles
      any other error                 other ProtocolErrors, and keymap errors
                                      outside the keymap phases
    A seat-sensitive failure while the desktop session is inactive is paused,
    not dropped (the daemon's seat check). Denied access just after the mouse
    was plugged in is retried: udev opens the nodes a moment later.

    Classify the outer failure only. A recovery/identity error must not become
    retryable merely because a transport timeout appears in its cause chain.
    """
    return (unanswered(error)
            or isinstance(error, (JournalUnfinished, ModeNotHeld, SessionInterrupted, UnexpectedInput, WriteInterrupted)))


# KeyboardMap.hyprctl's own error prefix: a compositor call that failed.
KEYMAP_HYPRCTL = 'Virtual keyboard setup: '


def keymap_failure(error):
    """A keymap failure that a new session repairs, such as one Hyprland causes itself on a config reload."""
    return (isinstance(error, (KeyboardLost, TimeoutError))
            or type(error) is RuntimeError and str(error).startswith(KEYMAP_HYPRCTL))


def retry_reason(error, *, keymap_phase=False, seat_active=False):
    """'retry', 'keymap' (retried, counted by the daemon) or '' (permanent)."""
    if retryable_session_error(error):
        return 'retry'
    if keymap_phase and seat_active and keymap_failure(error):
        return 'keymap'
    return ''


def seat_sensitive_error(error, *, keymap_phase=False):
    """A failure the desktop session going inactive can cause by itself.

    The compositor drops the virtual keyboard or stops answering, and the user
    loses access to the device nodes. Only the daemon can tell whether that
    happened, so this does not make the error retryable on its own.
    """
    return (isinstance(error, KeyboardLost) or keymap_phase and keymap_failure(error)
            or isinstance(error, OSError) and error.errno in (errno.EACCES, errno.EPERM))


def retry_pace(error) -> str:
    """How soon the daemon may retry: at once for a mouse that was just switched
    on, on release if a button was held, passively on wake input for a
    sleeping/off mouse, otherwise after the usual backoff."""
    if isinstance(error, ModeReset):
        return 'now'
    if isinstance(error, ButtonsHeld):
        return 'on-release'
    if unreachable_error(error) and not isinstance(error, TransportBusy):
        return 'on-activity'
    return 'backoff'


class SessionOutcome:
    """How a session ended: the first failure, and what cleaning up after it adds."""

    def __init__(self, seat_active=None):
        self.error = ''
        self.retryable = True
        self.retry_reason = ''
        self.retry_pace = 'backoff'
        self.seat_sensitive = False
        # The daemon's seat predicate. Without one, a keymap failure is never
        # attributed to Hyprland, so it is not retried.
        self.seat_active = seat_active
        # The error the keymap preparation or watch phase raised, if any.
        self.keymap_error = None

    def reason(self, error) -> str:
        return retry_reason(error, keymap_phase=error is self.keymap_error,
                            seat_active=self.seat_active is not None and self.seat_active())

    def failed(self, error):
        """The failure that ended the session."""
        self.error = describe(error)
        self.retry_reason = self.reason(error)
        self.retryable = bool(self.retry_reason)
        self.seat_sensitive = seat_sensitive_error(error, keymap_phase=error is self.keymap_error)
        self.retry_pace = retry_pace(error)

    def cleanup_error(self, label, error, *, allow_retry=False):
        """A further failure while cleaning up: it can only take a retry away."""
        had_error = bool(self.error)
        self.error = f'{self.error} {label}: {describe(error)}'.strip()
        reason = self.reason(error) if allow_retry else ''
        if not reason:
            self.retryable = False
            self.retry_reason = ''
        elif not self.retryable:
            self.retry_reason = ''
        elif reason == 'keymap' and not self.retry_reason:
            self.retry_reason = 'keymap'
        if allow_retry and seat_sensitive_error(error, keymap_phase=error is self.keymap_error):
            self.seat_sensitive = self.seat_sensitive or not had_error
        else:
            self.seat_sensitive = self.seat_sensitive and allow_retry and retryable_session_error(error)
