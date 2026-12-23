"""Test cleanup of transient earthquake entities."""

import ast
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


ROOT = Path(__file__).resolve().parents[1]
GEO_LOCATION = ROOT / "custom_components/usgs_earthquakes_feed/geo_location.py"


def _manager_method(method_name):
    """Load a real manager method without importing Home Assistant."""
    tree = ast.parse(GEO_LOCATION.read_text())
    manager_class = next(
        node
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        and node.name == "UsgsQuakesFeedEntityManager"
    )
    method = next(
        node
        for node in manager_class.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name == method_name
    )
    return method


class EntityLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_setup_schedules_one_initial_refresh_and_an_unloadable_timer(self):
        setup = next(
            node
            for node in ast.parse(GEO_LOCATION.read_text()).body
            if isinstance(node, ast.AsyncFunctionDef) and node.name == "async_setup_entry"
        )
        started = asyncio.Event()
        release = asyncio.Event()

        async def refresh():
            started.set()
            await release.wait()

        manager = SimpleNamespace(async_update=refresh)
        cancel_interval = Mock()
        track_interval = Mock(return_value=cancel_interval)
        namespace = {
            "HomeAssistant": object,
            "ConfigEntry": object,
            "AddEntitiesCallback": object,
            "datetime": datetime,
            "callback": lambda func: func,
            "UsgsQuakesFeedEntityManager": Mock(return_value=manager),
            "DOMAIN": "usgs_earthquakes_feed",
            "SCAN_INTERVAL": timedelta(minutes=5),
            "async_track_time_interval": track_interval,
        }
        exec(
            compile(ast.Module(body=[setup], type_ignores=[]), "geo_location.py", "exec"),
            namespace,
        )
        hass = SimpleNamespace(data={})
        tasks = []

        def create_background_task(_hass, coro, _name, *, eager_start):
            self.assertFalse(eager_start)
            tasks.append(asyncio.create_task(coro))

        entry = SimpleNamespace(
            data={}, options={}, entry_id="entry",
            async_on_unload=Mock(),
            async_create_background_task=Mock(side_effect=create_background_task),
        )
        try:
            await asyncio.wait_for(namespace["async_setup_entry"](hass, entry, Mock()), 1)
            entry.async_create_background_task.assert_called_once()
            await asyncio.wait_for(started.wait(), 1)
            self.assertFalse(tasks[0].done())
            _, scheduled_refresh, interval = track_interval.call_args.args
            self.assertEqual(interval, timedelta(minutes=5))
            entry.async_on_unload.assert_called_once_with(cancel_interval)

            release.set()
            await asyncio.wait_for(tasks[0], 1)
            scheduled_refresh(datetime.now())
            self.assertEqual(entry.async_create_background_task.call_count, 2)
        finally:
            release.set()
            await asyncio.gather(*tasks)

    async def test_expired_registered_entity_is_removed_from_registry(self):
        registry = Mock()
        registry.async_get_entity_id.return_value = "geo_location.old_quake"
        dispatcher_send = Mock()
        namespace = {
            "er": SimpleNamespace(async_get=lambda hass: registry),
            "Platform": SimpleNamespace(GEO_LOCATION="geo_location"),
            "DOMAIN": "usgs_earthquakes_feed",
            "SIGNAL_DELETE_ENTITY": "delete_{}",
            "async_dispatcher_send": dispatcher_send,
        }
        exec(
            compile(
                ast.Module(body=[_manager_method("_remove_entity")], type_ignores=[]),
                "geo_location.py",
                "exec",
            ),
            namespace,
        )
        update_time = object()
        manager = SimpleNamespace(
            _hass=object(),
            _entry_id="entry",
            _feed_manager=SimpleNamespace(
                last_update=update_time, last_update_successful=update_time
            ),
        )

        await namespace["_remove_entity"](manager, "quake-id")

        registry.async_get_entity_id.assert_called_once_with(
            "geo_location", "usgs_earthquakes_feed", "entry_quake-id"
        )
        registry.async_remove.assert_called_once_with("geo_location.old_quake")
        dispatcher_send.assert_not_called()

    async def test_unregistered_legacy_entity_uses_delete_signal(self):
        registry = Mock()
        registry.async_get_entity_id.return_value = None
        dispatcher_send = Mock()
        hass = object()
        namespace = {
            "er": SimpleNamespace(async_get=lambda current_hass: registry),
            "Platform": SimpleNamespace(GEO_LOCATION="geo_location"),
            "DOMAIN": "usgs_earthquakes_feed",
            "SIGNAL_DELETE_ENTITY": "delete_{}",
            "async_dispatcher_send": dispatcher_send,
        }
        exec(
            compile(
                ast.Module(body=[_manager_method("_remove_entity")], type_ignores=[]),
                "geo_location.py",
                "exec",
            ),
            namespace,
        )
        update_time = object()
        manager = SimpleNamespace(
            _hass=hass,
            _entry_id="entry",
            _feed_manager=SimpleNamespace(
                last_update=update_time, last_update_successful=update_time
            ),
        )

        await namespace["_remove_entity"](manager, "quake-id")

        registry.async_remove.assert_not_called()
        dispatcher_send.assert_called_once_with(hass, "delete_quake-id")

    def test_stale_restored_entities_are_reconciled_after_update(self):
        registry = Mock()
        current = SimpleNamespace(
            domain="geo_location",
            platform="usgs_earthquakes_feed",
            unique_id="entry_current",
            entity_id="geo_location.current",
        )
        stale = SimpleNamespace(
            domain="geo_location",
            platform="usgs_earthquakes_feed",
            unique_id="entry_stale",
            entity_id="geo_location.stale",
        )
        sensor = SimpleNamespace(
            domain="sensor",
            platform="usgs_earthquakes_feed",
            unique_id="usgs_earthquakes_feed_latest",
            entity_id="sensor.usgs_earthquakes_feed_latest",
        )
        entries_for_config_entry = Mock(return_value=[current, stale, sensor])
        namespace = {
            "er": SimpleNamespace(
                async_get=lambda hass: registry,
                async_entries_for_config_entry=entries_for_config_entry,
            ),
            "Platform": SimpleNamespace(GEO_LOCATION="geo_location"),
            "DOMAIN": "usgs_earthquakes_feed",
        }
        exec(
            compile(
                ast.Module(
                    body=[_manager_method("_remove_stale_registry_entries")],
                    type_ignores=[],
                ),
                "geo_location.py",
                "exec",
            ),
            namespace,
        )
        update_time = object()
        manager = SimpleNamespace(
            _hass=object(),
            _entry_id="entry",
            _feed_manager=SimpleNamespace(
                feed_entries={"current": object()},
                last_update=update_time,
                last_update_successful=update_time,
            ),
        )

        namespace["_remove_stale_registry_entries"](manager)

        registry.async_remove.assert_called_once_with("geo_location.stale")

    async def test_failed_update_does_not_remove_registry_entry(self):
        registry = Mock()
        registry.async_get_entity_id.return_value = "geo_location.current"
        dispatcher_send = Mock()
        namespace = {
            "er": SimpleNamespace(async_get=lambda hass: registry),
            "Platform": SimpleNamespace(GEO_LOCATION="geo_location"),
            "DOMAIN": "usgs_earthquakes_feed",
            "SIGNAL_DELETE_ENTITY": "delete_{}",
            "async_dispatcher_send": dispatcher_send,
        }
        exec(
            compile(
                ast.Module(body=[_manager_method("_remove_entity")], type_ignores=[]),
                "geo_location.py",
                "exec",
            ),
            namespace,
        )
        hass = object()
        manager = SimpleNamespace(
            _hass=hass,
            _entry_id="entry",
            _feed_manager=SimpleNamespace(
                last_update=object(), last_update_successful=object()
            ),
        )

        await namespace["_remove_entity"](manager, "quake-id")

        registry.async_remove.assert_not_called()
        dispatcher_send.assert_called_once_with(hass, "delete_quake-id")


if __name__ == "__main__":
    unittest.main()
