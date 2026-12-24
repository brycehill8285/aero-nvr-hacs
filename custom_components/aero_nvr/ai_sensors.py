"""The owner's own sensors, made in Aero's camera settings and answered by its AI.

They come and go while Home Assistant runs, so each platform follows the roster
instead of adding its entities once at setup.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import AeroCoordinator
from .entity import AeroCameraEntity


def _when(epoch: float | None) -> str | None:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


class AeroAiSensor(AeroCameraEntity):
    """What both kinds share: the definition, the last look, and availability."""

    _attr_icon = "mdi:eye-check"
    # They change with every look, and nobody graphs them.
    _unrecorded_attributes = frozenset({"last_looked", "seen", "question"})

    def __init__(self, coordinator: AeroCoordinator, camera_id: str, sensor: dict[str, Any]) -> None:
        super().__init__(coordinator, camera_id, f"ai_{sensor['id']}")
        self._sensor_id = sensor["id"]
        self._attr_name = sensor["name"]

    @property
    def definition(self) -> dict[str, Any]:
        for sensor in self.camera.get("sensors") or []:
            if sensor["id"] == self._sensor_id:
                return sensor
        return {}

    @property
    def answer(self) -> dict[str, Any]:
        return (self.state_data.get("sensors") or {}).get(str(self._sensor_id)) or {}

    @property
    def available(self) -> bool:
        return super().available and bool(self.answer) and bool(self.definition.get("enabled", True))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        answer = self.answer
        return {
            "question": self.definition.get("question"),
            # What the AI wrote down before it answered.
            "seen": answer.get("seen"),
            "last_looked": _when(answer.get("looked")),
            "changed": _when(answer.get("since")),
            # The last look could not settle it; the state is from the one before.
            "could_not_tell": bool(answer.get("unclear")),
            "problem": answer.get("error"),
        }


@callback
def follow(hass: HomeAssistant, coordinator: AeroCoordinator, platform: str, kind: str,
           entity_class: type[AeroAiSensor], async_add_entities: AddEntitiesCallback) -> None:
    """Keep this platform's entities the same as the sensors in Aero of one kind."""
    if not coordinator.features.get("ai_sensors"):
        return                      # an older Aero: leave whatever is registered alone
    entry = coordinator.config_entry
    prefix = f"{entry.data['server_id']}_"
    known: set[str] = set()

    @callback
    def update() -> None:
        wanted = {f"{prefix}{camera_id}_ai_{sensor['id']}": (camera_id, sensor)
                  for camera_id, camera in coordinator.cameras.items()
                  for sensor in camera.get("sensors") or [] if sensor["kind"] == kind}
        registry = er.async_get(hass)
        for registered in er.async_entries_for_config_entry(registry, entry.entry_id):
            uid = registered.unique_id
            if registered.domain == platform and "_ai_" in uid and uid.startswith(prefix) and uid not in wanted:
                registry.async_remove(registered.entity_id)
        known.intersection_update(wanted)
        new = [uid for uid in wanted if uid not in known]
        known.update(new)
        if new:
            async_add_entities([entity_class(coordinator, *wanted[uid]) for uid in new])

    update()
    entry.async_on_unload(coordinator.async_add_roster_listener(update))
