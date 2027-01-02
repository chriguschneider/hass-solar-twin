"""The Bright Side integration."""

from __future__ import annotations

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from . import arrangement, card, history, house_energy, page
from .const import CONF_PANELS, DOMAIN, SUBENTRY_SURFACE
from .coordinator import (
    IntegrationConfigEntry,
    IntegrationCoordinator,
    IntegrationData,
    shade_storage,
    storage,
)
from .entity import create_devices
from .panels import PANEL_ENTITY, migrate_surface, panels_of, renumber_surface

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
    Platform.SENSOR,
]


CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Make the card available, once per Home Assistant run.

    Not tied to the entry: a dashboard opened while the entry reloads or waits
    for its sensors would otherwise stay without the card.
    """
    await card.async_register(hass)
    page.async_register(hass)
    history.async_register(hass)
    house_energy.async_register(hass)
    add_extra_js_url(hass, hass.data[card.CARD_URL])
    return True


async def async_setup_entry(hass: HomeAssistant, entry: IntegrationConfigEntry) -> bool:
    """Set up Bright Side from a config entry."""
    # Before the coordinator, which files the stored forecast at once.
    kept = history.PlantHistory(hass, entry)
    await kept.async_load()
    coordinator = IntegrationCoordinator(hass, entry, kept)
    await coordinator.async_config_entry_first_refresh()
    arranged = arrangement.Arrangement(hass, entry)
    await arranged.async_load()
    entry.runtime_data = IntegrationData(
        coordinator=coordinator,
        arrangement=arranged,
        history=kept,
        energy=house_energy.HouseEnergy(hass, entry),
    )

    create_devices(hass, entry)
    entry.async_on_unload(
        hass.bus.async_listen(
            er.EVENT_ENTITY_REGISTRY_UPDATED,
            callback(lambda event: _async_entity_renamed(hass, entry, event)),
        )
    )
    card.async_follow(hass, entry)
    # Changed options and added, changed or removed surfaces all end up here.
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await page.async_show(hass, entry)
    kept.async_start()
    entry.runtime_data.energy.async_start()
    return True


async def async_migrate_entry(
    hass: HomeAssistant, entry: IntegrationConfigEntry
) -> bool:
    """Bring an entry written by an older version up to date.

    Minor version 2: panels are objects with an id and a label (panels.py).
    Minor version 3: a panel is labelled with the whole number of its sensor.
    Unique IDs, entity IDs and everything learned stay as they were.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 3:
        for subentry in list(entry.subentries.values()):
            if subentry.subentry_type != SUBENTRY_SURFACE:
                continue
            data = renumber_surface(migrate_surface(subentry.data) or subentry.data)
            hass.config_entries.async_update_subentry(entry, subentry, data=data)
        hass.config_entries.async_update_entry(entry, minor_version=3)
    return True


@callback
def _async_entity_renamed(
    hass: HomeAssistant,
    entry: IntegrationConfigEntry,
    event: Event[er.EventEntityRegistryUpdatedData],
) -> None:
    """Let a panel follow its sensor to a new entity ID.

    The update listener reloads the entry with the new sensor; the panel keeps
    its id, so its entities and what it learned stay.
    """
    data = event.data
    if data["action"] != "update" or "old_entity_id" not in data:
        return
    old, new = data["old_entity_id"], data["entity_id"]
    for subentry in list(entry.subentries.values()):
        panels = panels_of(subentry.data)
        if not any(p[PANEL_ENTITY] == old for p in panels):
            continue
        for panel in panels:
            if panel[PANEL_ENTITY] == old:
                panel[PANEL_ENTITY] = new
        hass.config_entries.async_update_subentry(
            entry, subentry, data={**subentry.data, CONF_PANELS: panels}
        )


async def async_unload_entry(
    hass: HomeAssistant, entry: IntegrationConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.coordinator.async_save()
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: IntegrationConfigEntry
) -> None:
    """Delete what was learned, arranged and recorded together with the entry."""
    await storage(hass, entry.entry_id).async_remove()
    await shade_storage(hass, entry.entry_id).async_remove()
    await arrangement.async_remove(hass, entry.entry_id)
    await history.async_remove(hass, entry.entry_id)


async def _async_update_listener(
    hass: HomeAssistant, entry: IntegrationConfigEntry
) -> None:
    """Reload the entry so changed options take effect."""
    with page.kept(hass):
        await hass.config_entries.async_reload(entry.entry_id)
