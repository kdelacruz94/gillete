"""Physical-control lifecycle, independent of Linux event routing."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from evdev import ecodes

from .macros import KeyLedger, MacroRunner, ReleaseFailed
from .hypershift import resolve_action
from .model import Action, Profile, key_code


@dataclass
class Press:
    action: Action
    owner: str
    preserve_pointer: bool = False


class Engine:
    def __init__(self, model: str, profile: Profile, ledger: KeyLedger,
                 launch: Callable[[Action], Awaitable[None]] | None = None,
                 select_profile: Callable[[str], Awaitable[None]] | None = None,
                 dpi: Callable[[str], Awaitable[None]] | None = None,
                 stored: dict[tuple[str, bool], Action] | None = None,
                 device_action: Callable[[str], Awaitable[None]] | None = None,
                 input_boundary: Callable[[], None] | None = None,
                 profile_sensitivity: Callable[[str], int] | None = None,
                 external_shifted: Callable[[], bool] | None = None):
        self.model, self.profile, self.ledger = model, profile, ledger
        self.macros = MacroRunner(ledger)
        self.launch, self.select_profile = launch, select_profile
        self.dpi = dpi
        self.stored = stored
        self.device_action = device_action
        self.input_boundary = input_boundary
        self.profile_sensitivity = profile_sensitivity
        self.external_shifted = external_shifted
        self.pressed: dict[str, Press] = {}
        self.disarmed: set[str] = set()
        self.shift_holders: set[str] = set()
        self.clutch_holders: dict[str, int] = {}
        self.otf_holders: set[str] = set()
        self.on_hold_changed: Callable[[], None] | None = None
        self.on_profile_changed: Callable[[str], None] | None = None
        self.on_shift_toggled: Callable[[bool], None] | None = None
        self.on_held_activity: Callable[[], None] | None = None
        self.shift_latched = False
        self.generation = 0
        self.instance = f"device:{id(self)}"

    @property
    def generating(self) -> bool:
        """A button is held or a macro runs, so output may be held down."""
        return bool(self.pressed or self.macros.jobs)

    @property
    def shifted(self) -> bool:
        return (self.shift_latched or bool(self.shift_holders)
                or (self.external_shifted is not None and self.external_shifted()))

    @property
    def otf_active(self) -> bool:
        return bool(self.otf_holders)

    @property
    def sensitivity_scale(self) -> int:
        base = self.profile_sensitivity(self.profile.id) if self.profile_sensitivity is not None else 100
        clutch = next(reversed(self.clutch_holders.values())) if self.clutch_holders else 100
        if base == 100 and clutch == 100:
            return 100
        return max(5, min(300, round(base * clutch / 100)))

    def owner(self, control: str, *, shifted: bool | None = None, kind: str = 'press') -> str:
        layer = 's' if (self.shifted if shifted is None else shifted) else 'n'
        return f"{self.instance}:{self.generation}:{layer}:{kind}:{control}"

    def resolve(self, control: str, shifted: bool | None = None) -> Action:
        shifted = self.shifted if shifted is None else shifted
        action = resolve_action(self.profile, self.model, control, shifted, self.stored)
        if action is None:
            raise RuntimeError(f'Stored assignment needs an explicit software mapping: {control}')
        return action

    async def press(self, control: str) -> bool:
        """Return True to suppress the original input; repeats never retrigger."""
        if control in self.disarmed:
            return True
        if control in self.pressed:
            return self.pressed[control].action.kind != "passthrough"
        shifted = self.shifted
        if self.otf_active and control in ('wheel_up', 'wheel_down'):
            action = Action('dpi', target=control.removeprefix('wheel_'))
            self.pressed[control] = Press(action, self.owner(control, shifted=shifted), False)
            await self.change_dpi(action.target)
            return True
        action = self.resolve(control, shifted)
        # A button without a HyperShift action of its own plays the same macro on both layers.
        shifted = shifted and resolve_action(self.profile, self.model, control, False, self.stored) != action
        repeats = action.kind in {'macro', 'turbo'} or action.kind == 'scroll' and action.playback != 'once'
        owner = self.owner(control, shifted=shifted, kind='macro' if repeats else 'press')
        self.pressed[control] = Press(action, owner, self.keeps_pointer(control, action, shifted))
        if self.on_held_activity is not None:
            self.on_held_activity()
        play = PLAY.get(action.kind)
        if play is not None:
            await play(self, control, action, owner)
        return action.kind != "passthrough"

    def keeps_pointer(self, control: str, action: Action, shifted: bool) -> bool:
        """A click the profile leaves alone survives a profile change, so a drag is not dropped."""
        native = {'left_click': 'BTN_LEFT', 'right_click': 'BTN_RIGHT', 'wheel_click': 'BTN_MIDDLE'}
        return (self.profile.resolve(self.model, control, shifted).kind == 'passthrough'
                and action.kind == 'keys' and action.keys == (native.get(control),))

    async def change_dpi(self, target: str):
        if self.dpi is None:
            raise RuntimeError("No DPI control adapter attached")
        await self.dpi(target)

    # ---- What a press does, one method per action kind (see PLAY below) ----

    async def play_keys(self, control: str, action: Action, owner: str):
        for key in action.keys:
            self.ledger.down(owner, key_code(key))

    async def play_macro(self, control: str, action: Action, owner: str):
        if action.playback == "toggle" and self.macros.running(owner):
            await self.macros.cancel(owner)
        else:
            await self.macros.start(owner, action)

    async def play_scroll(self, control: str, action: Action, owner: str):
        if action.playback == "once":
            self.ledger.output.relative(ecodes.ecodes[action.axis], action.value)
        else:
            await self.play_macro(control, action, owner)

    async def play_dpi(self, control: str, action: Action, owner: str):
        if action.target == "clutch":
            self.clutch_holders.pop(control, None)
            self.clutch_holders[control] = action.value
        elif action.target == "on_the_fly":
            self.otf_holders.add(control)
        else:
            await self.change_dpi(action.target)

    async def play_device(self, control: str, action: Action, owner: str):
        if self.device_action is None:
            raise RuntimeError('No native device action adapter attached')
        await self.device_action(action.target)

    async def play_hypershift(self, control: str, action: Action, owner: str):
        if action.playback == "toggle":
            self.shift_latched = not self.shift_latched
            if self.on_shift_toggled is not None:
                self.on_shift_toggled(self.shift_latched)
        else:
            self.shift_holders.add(control)
            if len(self.shift_holders) == 1 and self.on_hold_changed:
                self.on_hold_changed()

    async def play_profile(self, control: str, action: Action, owner: str):
        if self.select_profile is None:
            raise RuntimeError("No profile-switch adapter attached")
        await self.select_profile(action.target)

    async def play_launch(self, control: str, action: Action, owner: str):
        if self.launch is None:
            raise RuntimeError("No program-launch adapter attached")
        await self.launch(action)

    async def release(self, control: str) -> bool:
        if control in self.disarmed:
            self.disarmed.remove(control)
            return True
        press = self.pressed.pop(control, None)
        if press is None:
            return False
        if control in self.shift_holders:
            self.shift_holders.remove(control)
            if not self.shift_holders and self.on_hold_changed:
                self.on_hold_changed()
        self.clutch_holders.pop(control, None)
        self.otf_holders.discard(control)
        if press.action.kind == "keys":
            self.ledger.release(press.owner)
        elif (press.action.kind in {"macro", "turbo", "scroll"}) and press.action.playback == "held":
            await self.macros.cancel(press.owner)
        return press.action.kind != "passthrough"

    def block_until_release(self, control: str):
        """Observe an old held input without treating it as a fresh press."""
        self.disarmed.add(control)

    def forget_held(self, controls):
        """The mouse no longer reports these held, so no release will come: the next press is a new one."""
        self.disarmed.difference_update(controls)

    async def cancel(self, *, preserve_pointer=True):
        """Cancel generated actions; a held trigger must be released before reuse.

        preserve_pointer=False (Stop all, suspend, disconnect) also sweeps
        every owner left in the ledger. Otherwise only the window or the profile
        changed, and a held HyperShift stays: it sends nothing by itself, and one
        hold can then switch several windows. A key-up that cannot be written is
        kept owned and reported after the cancellation boundary is published.
        """
        failed, cause = [], None
        try:
            await self.macros.cancel_all()
        except ReleaseFailed as error:
            failed.extend(error.codes)
            cause = error.cause
        for control, press in list(self.pressed.items()):
            stays = preserve_pointer and (press.preserve_pointer or control in self.shift_holders)
            if press.action.kind != "passthrough" and not stays:
                self.disarmed.add(control)
                self.pressed.pop(control)
                try:
                    self.ledger.release(press.owner)
                except ReleaseFailed as error:
                    failed.extend(error.codes)
                    cause = cause or error.cause
        if not preserve_pointer:
            try:
                self.ledger.release_all()
            except ReleaseFailed as error:
                failed.extend(error.codes)
                cause = cause or error.cause
        if self.shift_holders and not preserve_pointer:
            self.shift_holders.clear()
            if self.on_hold_changed:
                self.on_hold_changed()
        self.clutch_holders.clear()
        self.otf_holders.clear()
        latched, self.shift_latched = self.shift_latched, False
        # Capture already-buffered physical reports using the old generation.
        # There is no await between this boundary and publishing the new one.
        if self.input_boundary is not None:
            self.input_boundary()
        self.generation += 1
        if latched and self.on_shift_toggled is not None:
            self.on_shift_toggled(False)
        if failed:
            assert cause is not None
            raise ReleaseFailed(sorted(set(failed)), cause)

    async def change_profile(self, profile: Profile):
        await self.cancel()
        self.profile = profile
        for control in list(self.shift_holders):
            if resolve_action(profile, self.model, control, False, self.stored) != self.pressed[control].action:
                await self.release(control)  # Not HyperShift in this profile.
                self.disarmed.add(control)
        if self.on_profile_changed is not None:
            self.on_profile_changed(profile.id)

    async def disconnect(self):
        await self.cancel(preserve_pointer=False)
        self.pressed.clear()
        self.disarmed.clear()


# passthrough and disabled play nothing.
PLAY = {
    'keys': Engine.play_keys, 'macro': Engine.play_macro, 'turbo': Engine.play_macro,
    'scroll': Engine.play_scroll, 'dpi': Engine.play_dpi, 'device': Engine.play_device,
    'hypershift': Engine.play_hypershift, 'profile': Engine.play_profile, 'launch': Engine.play_launch,
}
