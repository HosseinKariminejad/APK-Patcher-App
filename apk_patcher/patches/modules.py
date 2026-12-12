"""The six concrete patch modules.

Each module only declares its metadata. The rules come from the profile, and
the generic engine in base.py applies them. No game-specific offsets or Smali
edits are hard-coded here.
"""
from __future__ import annotations

from .base import PatchModule, TargetType

_SMALI = TargetType.SMALI
_BINARY = TargetType.BINARY_OFFSET_PROFILE
_FRIDA = TargetType.FRIDA_SCRIPT


class InfiniteMoneyModule(PatchModule):
    key = "infinite_money"
    label = "Infinite Money / Currency"
    description = "Currency add/subtract/clamp logic. Rules are game-specific."
    supported_targets = frozenset({_SMALI, _BINARY, _FRIDA})
    hint_keywords = ("currency", "coin", "gold", "gem", "wallet", "money")
    limitations = ("Only effective when the balance is tracked on the device. "
                   "Server-side balances are authoritative and will not change.")


class InfiniteJumpModule(PatchModule):
    key = "infinite_jump"
    label = "Infinite Jump"
    description = "Jump count / air-jump gating. Rules are game-specific."
    supported_targets = frozenset({_SMALI, _BINARY})
    hint_keywords = ("jump", "airjump", "jumpcount")
    limitations = ("Movement is often simulated in native code (IL2CPP/C++), so "
                   "expect binary offset rules. Multiplayer physics may be server-validated.")


class InfiniteAmmoModule(PatchModule):
    key = "infinite_ammo"
    label = "Infinite Ammo / Shooting"
    description = "Ammo, clip and reload counters. Rules are game-specific."
    supported_targets = frozenset({_SMALI, _BINARY})
    hint_keywords = ("ammo", "clip", "magazine", "reload", "bullet")
    limitations = "Only effective if ammo is decremented client-side."


class InfiniteSpeedModule(PatchModule):
    key = "infinite_speed"
    label = "Infinite Speed"
    description = "Movement speed and time-scale values. Rules are game-specific."
    supported_targets = frozenset({_SMALI, _BINARY, _FRIDA})
    hint_keywords = ("speed", "velocity", "movement", "timescale")
    limitations = ("Changing speed or time scale can break physics, animations, "
                   "timers and anti-cheat checks.")


class InfiniteShotPowerModule(PatchModule):
    key = "infinite_shot_power"
    label = "Infinite Shot Power"
    description = "Charge, force and power multipliers. Rules are game-specific."
    supported_targets = frozenset({_SMALI, _BINARY})
    hint_keywords = ("shot", "power", "force", "charge", "throw")
    limitations = "Only effective if the force is computed on the client."


class BypassLocalAuthModule(PatchModule):
    key = "bypass_local_auth"
    label = "Bypass Registration / Login (local checks only)"
    description = ("Client-side registration, licence or login gating only. "
                   "Requires rules you author for the specific build.")
    supported_targets = frozenset({_SMALI, _BINARY, _FRIDA})
    hint_keywords = ("login", "register", "license", "licence", "auth", "trial", "subscription")
    limitations = ("Cannot bypass server-issued tokens, server session validation, or "
                   "authenticated online entitlements. Those checks still apply on the server.")


ALL_MODULES: tuple[PatchModule, ...] = (
    InfiniteMoneyModule(),
    InfiniteJumpModule(),
    InfiniteAmmoModule(),
    InfiniteSpeedModule(),
    InfiniteShotPowerModule(),
    BypassLocalAuthModule(),
)
MODULES_BY_KEY: dict[str, PatchModule] = {m.key: m for m in ALL_MODULES}