"""Durable, reversible binding transactions, independent of device I/O.

Readback is evidence of the immediate stored value, not proof of power-cycle
persistence. A completed transaction never claims that physical test occurred.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from .bindings import MACRO_PRODUCTS, Location, macro_references
from .durable import durable_json, journal_lock, read_journal
from .journals import CHANGED_SINCE, INTERRUPTED
from .native_macro_library import capture_references, validate_references, verify_references
from .protocol import ProtocolError


class BindingIO(Protocol):
    product: int
    def device_serial(self) -> str: ...
    def require_normal_mode(self) -> None: ...
    def read_binding(self, bank: int, control: int, layer: int) -> bytes: ...
    def write_binding(self, bank: int, control: int, layer: int, function: bytes): ...


class Programmer:
    def __init__(self, io: BindingIO, journal: Path, serial: str, control_ids: set[int]):
        self.io, self.path, self.serial, self.controls = io, journal, serial, frozenset(control_ids)

    def _identity(self):
        if not self.serial or self.io.device_serial() != self.serial:
            raise ProtocolError("The connected mouse does not match the programming identity")
        self.io.require_normal_mode()

    def _validate(self, targets: dict[Location, bytes]):
        banks = (1,) if self.io.product == 0xB4 else (1, 2, 3, 4, 5) if self.io.product in (0xE7, 0xE8) else ()
        if not targets or len(targets) > 790:
            raise ProtocolError("Empty or oversized binding plan")
        for where, function in targets.items():
            if where.bank not in banks or where.layer not in (0, 1) or where.control not in self.controls:
                raise ProtocolError("Binding plan is outside the observed bank/control inventory")
            if not isinstance(function, bytes) or len(function) != 7:
                raise ProtocolError("Malformed binding function")

    def _write_verified(self, where: Location, function: bytes):
        self.io.write_binding(where.bank, where.control, where.layer, function)
        if self.io.read_binding(where.bank, where.control, where.layer) != function:
            raise ProtocolError(f"Stored readback mismatch: {where}")

    def _read(self, where: Location):
        reader = getattr(self.io, "read_binding_record", None)
        if reader is None:
            return self.io.read_binding(where.bank, where.control, where.layer), None
        raw = reader(where.bank, where.control, where.layer)
        if len(raw) != 10 or raw[:2] != bytes((where.bank, where.control)) or raw[2] not in (0, 1):
            raise ProtocolError("Unknown binding metadata; no programming is permitted")
        return raw[3:], raw[2]

    def _macro_dependencies(self, values) -> list | None:
        """Fingerprint every macro the journaled originals point at, before any write."""
        identifiers = macro_references(values) if self.io.product in MACRO_PRODUCTS else set()
        if not identifiers:
            return None
        return capture_references(self.io, identifiers)

    def _verify_macros(self, values, document, dependencies):
        """Refuse a restore that would point a button at a different macro."""
        identifiers = macro_references(values) if self.io.product in MACRO_PRODUCTS else set()
        if not identifiers:
            return
        own = document.get("macro_dependencies", [])
        extra = [] if dependencies is None else list(dependencies)
        validate_references(own)
        validate_references(extra)
        # The journal's own fingerprints win; a parent's list covers older children.
        records = {entry["id"]: entry for entry in extra} | {entry["id"]: entry for entry in own}
        verify_references(self.io, identifiers, records)

    def _record_best_effort(self, document):
        try:
            durable_json(self.path, document)
        except OSError as error:
            # The original prepared journal is already durable. Losing the
            # ability to update its status must not prevent restoring hardware.
            document["journal_update_error"] = str(error)

    def _restore_values(self, before, flags):
        for where in self._order(before):
            self._write_verified(where, before[where])
        groups = {(w.bank, w.control) for w, flag in flags.items() if flag == 1}
        for bank, control in sorted(groups):
            shifted = Location(bank, control, 1)
            if shifted not in before:
                raise ProtocolError("Missing shifted function for original reply metadata")
            # A final same-value shifted write restores the original reply flag
            # to 1 without changing either action. Observed on the user's V2.
            self._write_verified(shifted, before[shifted])
        for where, expected in flags.items():
            if expected is not None and self._read(where)[1] != expected:
                raise ProtocolError("Original binding reply metadata was not restored")

    @staticmethod
    def _order(locations):
        # Shifted writes precede normal writes, including during restoration.
        return sorted(locations, key=lambda w: (w.bank, -w.layer, w.control))

    def _observe(self, targets):
        """Read every planned location, adding companions whose reply metadata a write changes."""
        targets = dict(targets)
        observations = {}
        # A normal write clears reply metadata changed by a shifted write.
        # Preserve its original function if this plan only edits the layer.
        for where in list(targets):
            if where.layer == 1:
                normal = Location(where.bank, where.control, 0)
                if normal not in targets:
                    observations[normal] = self._read(normal)
                    targets[normal] = observations[normal][0]
        for where in targets:
            if where not in observations:
                observations[where] = self._read(where)
        for where, (_, flag) in list(observations.items()):
            if flag == 1:
                companion = Location(where.bank, where.control, 1 - where.layer)
                if companion not in targets:
                    observations[companion] = self._read(companion)
                    targets[companion] = observations[companion][0]
                if observations[companion][1] != flag:
                    raise ProtocolError("Inconsistent reply flags; restore behavior is not established")
        return targets, observations

    def apply(self, targets: dict[Location, bytes]) -> dict:
        self._validate(targets)
        with journal_lock(self.path):
            self._identity()
            if self.path.exists():
                raise ProtocolError("This journal already exists; restore it or choose a new transaction path")
            targets, observations = self._observe(targets)
            before = {w: value for w, (value, _) in observations.items()}
            flags = {w: flag for w, (_, flag) in observations.items()}
            if any(len(value) != 7 for value in before.values()):
                raise ProtocolError("Incomplete pre-write readback")
            changed_shift = {w for w in targets if w.layer == 1 and targets[w] != before[w]}
            changed = {w for w in targets if targets[w] != before[w]}
            changed |= {Location(w.bank, w.control, 0) for w in changed_shift}
            recovery = set(changed)
            for where in list(changed):
                if flags[where] == 1:
                    recovery.add(Location(where.bank, where.control, 1 - where.layer))
            dependencies = self._macro_dependencies(before[w] for w in recovery)
            document = {"version": 1, "product": self.io.product, "serial": self.serial,
                        "status": "prepared", "power_cycle_verified": False,
                        "entries": [{**w.json(), "before": before[w].hex(), "after": targets[w].hex(),
                                     "reply_flag_before": flags[w]}
                                    for w in self._order(recovery)]}
            if dependencies is not None:
                document["macro_dependencies"] = dependencies
            durable_json(self.path, document)  # Must reach disk before the first SET.
            try:
                for where in self._order(changed):
                    self._write_verified(where, targets[where])
                document["status"] = "applied-readback-verified"
                durable_json(self.path, document)
                return document
            except BaseException as failure:
                document["status"] = "restore-required"
                document["failure"] = str(failure)
                self._record_best_effort(document)
                try:
                    self._identity()
                    # Include every planned write: timeout may follow a completed SET.
                    self._restore_values({w: before[w] for w in recovery}, {w: flags[w] for w in recovery})
                except BaseException as restore_failure:
                    document["restore_failure"] = str(restore_failure)
                    self._record_best_effort(document)
                    raise ProtocolError("Programming interrupted; restore is required. Journal retained.") from restore_failure
                document["status"] = "rolled-back-readback-verified"
                self._record_best_effort(document)
                raise failure

    def _originals(self, document):
        """The journaled functions and reply flags, checked to be a complete restore, and what the save wrote."""
        entries = document.get("entries", [])
        if not isinstance(entries, list):
            raise ProtocolError("Malformed recovery journal entries")
        before = {}
        after = {}
        flags = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ProtocolError("Malformed recovery journal entry")
            try:
                bank, control, layer = entry["bank"], entry["control"], entry["layer"]
                if any(type(v) is not int for v in (bank, control, layer)):
                    raise ProtocolError("Invalid recovery location")
                where = Location(bank, control, layer)
                if where in before:
                    raise ProtocolError("Duplicate recovery location")
                before[where] = bytes.fromhex(entry["before"])
                after[where] = bytes.fromhex(entry["after"]) if "after" in entry else None
            except (KeyError, TypeError, ValueError) as error:
                raise ProtocolError(f"Malformed recovery journal entry: {error}") from error
            flag = entry.get("reply_flag_before")
            if flag is not None and (type(flag) is not int or flag not in (0, 1)):
                raise ProtocolError("Invalid recovery metadata")
            flags[where] = flag
        if before:
            self._validate(before)
        # Journals must contain the companion normal binding, even if its
        # function was unchanged, so restores clear shifted reply metadata.
        if any(w.layer == 1 and Location(w.bank, w.control, 0) not in before for w in before):
            raise ProtocolError("Recovery journal is missing a normal-layer companion")
        if any(flag == 1 and (Location(w.bank, w.control, 1 - w.layer) not in before
                              or flags.get(Location(w.bank, w.control, 1 - w.layer)) != 1)
               for w, flag in flags.items()):
            raise ProtocolError("Recovery journal is missing a reply-metadata companion")
        return before, after, flags

    def _changed_since(self, before, after):
        """The buttons of an interrupted save with an assignment that it neither found nor wrote."""
        # A backup says the same twice: nothing was written then.
        saved = {(w.bank, w.control) for w in before if after[w] not in (None, before[w])}
        return {(w.bank, w.control) for w in before
                if (w.bank, w.control) in saved and self._read(w)[0] not in (before[w], after[w])}

    def restore(self, dependencies=None) -> dict:
        """Write back journaled originals. After an interrupted save, a button that was assigned
        something else since keeps that; restoring any other journal is an undo somebody chose.

        `dependencies` are a parent transaction's validated macro fingerprints,
        for journals that reference native macros but carry none of their own.
        """
        with journal_lock(self.path):
            self._identity()
            document = read_journal(self.path)
            if (document.get("kind") is not None or document.get("product") != self.io.product or document.get("serial") != self.serial):
                raise ProtocolError("Recovery journal belongs to another device or format")
            before, after, flags = self._originals(document)
            newer = self._changed_since(before, after) if document.get("status") in INTERRUPTED else set()
            before, flags = ({w: value for w, value in values.items() if (w.bank, w.control) not in newer}
                             for values in (before, flags))
            self._verify_macros(before.values(), document, dependencies)
            document["status"] = "restore-required"
            document["changed_since"] = [f"button {control:#04x}" for _bank, control in sorted(newer)]
            self._record_best_effort(document)
            self._restore_values(before, flags)
            document["status"] = "restored-readback-verified" if before or not newer else CHANGED_SINCE
            self._record_best_effort(document)
            return document
