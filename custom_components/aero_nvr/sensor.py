"""Counts, last event, and per-camera diagnostics."""
from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import (
    SensorDeviceClass, SensorEntity, SensorStateClass)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import AeroConfigEntry
from .ai_sensors import AeroAiSensor, follow
from .const import CURRENT_PLATE_SECONDS, OBJECT_CLASSES
from .entity import AeroCameraEntity


async def async_setup_entry(hass: HomeAssistant, entry: AeroConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for camera_id in coordinator.cameras:
        for label in OBJECT_CLASSES:
            entities.append(AeroObjectCount(coordinator, camera_id, label))
        entities.append(AeroLastEvent(coordinator, camera_id))
        entities.append(AeroLastEventTime(coordinator, camera_id))
        entities.append(AeroLastRecognizedFace(coordinator, camera_id))
        entities.append(AeroLastPlateRead(coordinator, camera_id))
        entities.append(AeroCurrentPlate(coordinator, camera_id))
        entities.append(AeroCurrentPlateTag(coordinator, camera_id))
        entities.append(AeroDecoder(coordinator, camera_id))
    async_add_entities(entities)
    follow(hass, coordinator, "sensor", "choice", AeroAiChoice, async_add_entities)


class AeroAiChoice(AeroAiSensor, SensorEntity):
    """One of the owner's questions with a list of possible answers."""

    _attr_device_class = SensorDeviceClass.ENUM

    @property
    def options(self) -> list[str]:
        return self.definition.get("options") or []

    @property
    def native_value(self) -> str | None:
        state = self.answer.get("state")
        return state if state in self.options else None


class AeroObjectCount(AeroCameraEntity, SensorEntity):
    """How many of this class are on camera now.

    A count rather than a boolean because "two people" and "someone" are
    different automations, and a binary sensor can be derived from this while
    the reverse throws the information away.
    """

    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, camera_id, label: str):
        super().__init__(coordinator, camera_id, f"{label}_count")
        self._label = label
        self._attr_name = f"{label.capitalize()} count"

    @property
    def native_value(self) -> int:
        return self.state_data.get("objects", {}).get(self._label, 0)


class AeroLastEvent(AeroCameraEntity, SensorEntity):
    """What Aero last recorded on this camera."""

    _attr_name = "Last event"

    def __init__(self, coordinator, camera_id):
        super().__init__(coordinator, camera_id, "last_event")

    @property
    def native_value(self) -> str | None:
        event = self.state_data.get("last_event")
        return event.get("label") if event else None

    @property
    def extra_state_attributes(self) -> dict:
        event = self.state_data.get("last_event") or {}
        return {
            "event_id": event.get("id"),
            "confidence": event.get("confidence"),
            "in_progress": event.get("in_progress"),
            "plate": event.get("plate"),
            "started": event.get("started"),
            "ended": event.get("ended"),
        }


class AeroLastEventTime(AeroCameraEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _attr_name = "Last event time"

    def __init__(self, coordinator, camera_id):
        super().__init__(coordinator, camera_id, "last_event_time")

    @property
    def native_value(self) -> datetime | None:
        event = self.state_data.get("last_event")
        if not event or not event.get("started"):
            return None
        return datetime.fromtimestamp(event["started"], tz=timezone.utc)


class AeroLastRecognizedFace(AeroCameraEntity, SensorEntity):
    """Who Aero last put a name to on this camera.

    Independent of "Last event": the most recent event can be a stranger or
    a car, which would otherwise bury the last time someone was actually
    identified. Unavailable when face recognition is switched off for this
    camera, same as the presence sensors.
    """

    _attr_name = "Last recognized person"
    _attr_icon = "mdi:account-check"

    def __init__(self, coordinator, camera_id):
        super().__init__(coordinator, camera_id, "last_recognized_face")

    @property
    def _face(self) -> dict:
        return self.state_data.get("last_recognized_face") or {}

    @property
    def native_value(self) -> str | None:
        return self._face.get("name")

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return bool(self.camera.get("detection", {}).get("faces"))

    @property
    def extra_state_attributes(self) -> dict:
        face = self._face
        return {"event_id": face.get("event_id"), "at": face.get("at"),
                "has_image": face.get("has_image")}


class AeroLastPlateRead(AeroCameraEntity, SensorEntity):
    """The most recent licence plate Aero read on this camera.

    Independent of "Last event" the same way as the recognized-person sensor
    above: the most recent event can easily be a car with no legible plate.
    Unavailable when plate reading is switched off for this camera.
    """

    _attr_name = "Last plate read"
    _attr_icon = "mdi:car-search"

    def __init__(self, coordinator, camera_id):
        super().__init__(coordinator, camera_id, "last_plate_read")

    @property
    def _plate(self) -> dict:
        return self.state_data.get("last_plate_read") or {}

    @property
    def native_value(self) -> str | None:
        return self._plate.get("plate")

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return bool(self.camera.get("detection", {}).get("plates"))

    @property
    def extra_state_attributes(self) -> dict:
        plate = self._plate
        return {"event_id": plate.get("event_id"), "confidence": plate.get("confidence"),
                "at": plate.get("at"), "has_image": plate.get("has_image")}


class AeroCurrentPlate(AeroLastPlateRead):
    """The plate on camera right now: "Last plate read" that lets go.

    Shows the plate until CURRENT_PLATE_SECONDS pass without Aero reading it
    again, then "None". Age is measured on the NVR's clock (server_time from the same
    poll), so HA and Aero disagreeing about the time cannot hold a plate up
    or drop it early. It re-evaluates on every poll, so the reset needs no
    timer of its own.
    """

    _attr_name = "Current license plate"
    _attr_icon = "mdi:car-clock"

    def __init__(self, coordinator, camera_id):
        AeroCameraEntity.__init__(self, coordinator, camera_id, "current_license_plate")

    @property
    def _latest(self) -> dict:
        # "current_plate" is refreshed on every read of the plate, so a car
        # sitting in view keeps it alive. An Aero that predates it only has the
        # event row, which dates from the first sighting.
        live = self.state_data.get("current_plate")
        return live if live is not None else self._plate

    @property
    def _current(self) -> dict | None:
        """The latest plate if it was read within CURRENT_PLATE_SECONDS, else None."""
        plate = self._latest
        read_at = plate.get("seen_at", plate.get("at"))
        now = self.coordinator.server_time
        if not plate.get("plate") or read_at is None or now is None:
            return None
        return plate if now - read_at <= CURRENT_PLATE_SECONDS else None

    @property
    def native_value(self) -> str:
        plate = self._current
        return plate["plate"] if plate else "None"


class AeroCurrentPlateTag(AeroCurrentPlate):
    """The tag of the plate on camera right now ("family", "guest", ...).

    Tags are set per known plate in Aero (Settings -> License Plates). Follows
    "Current license plate" exactly: the tag while that plate keeps being read,
    then "None" once CURRENT_PLATE_SECONDS pass without a read. "None" also
    while the plate in view has no tag or is not a registered plate -- the
    attributes say which. Unavailable against an Aero too old to send tags,
    rather than claiming "None" when it simply cannot know.
    """

    _attr_name = "Current plate tag"
    _attr_icon = "mdi:tag"

    def __init__(self, coordinator, camera_id):
        AeroCameraEntity.__init__(self, coordinator, camera_id, "current_plate_tag")

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        # The feature flag is read once at setup; the field itself also counts,
        # so an Aero updated while HA keeps running starts working without a reload.
        return bool(self.coordinator.features.get("plate_tags")) or "tag" in self._latest

    @property
    def native_value(self) -> str:
        plate = self._current
        return (plate.get("tag") or "None") if plate else "None"

    @property
    def extra_state_attributes(self) -> dict:
        plate = self._current or {}
        return {
            "plate": plate.get("plate"),
            # The registered vehicle's name; null for a plate nobody registered.
            "vehicle": plate.get("name"),
            # False when the read was one OCR slip from the registered plate.
            "exact_match": plate.get("exact_match"),
            "confidence": plate.get("confidence"),
            "seen_at": plate.get("seen_at", plate.get("at")),
            "camera": self.camera.get("name"),
            "camera_id": self._camera_id,
        }


class AeroDecoder(AeroCameraEntity, SensorEntity):
    """Which decoder this camera's main stream actually got.

    Diagnostic and off by default: it matters when a box silently falls back to
    software decode and the CPU climbs, and not at all otherwise.
    """

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_name = "Decoder"

    def __init__(self, coordinator, camera_id):
        super().__init__(coordinator, camera_id, "decoder")

    @property
    def native_value(self) -> str | None:
        decode = self.camera.get("decode") or {}
        main = decode.get("main") or {}
        return main.get("decoder")

    @property
    def extra_state_attributes(self) -> dict:
        decode = self.camera.get("decode") or {}
        return {"on_gpu": (decode.get("main") or {}).get("on_gpu")}
