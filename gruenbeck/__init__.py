"""Read Grünbeck cloud device data into SmartHomeNG items."""

import asyncio
import logging
import threading
from datetime import date, datetime, time

import aiohttp
from pygruenbeck_cloud import PyGruenbeckCloud
from pygruenbeck_cloud.exceptions import (
    PyGruenbeckCloudConnectionClosedError,
    PyGruenbeckCloudConnectionError,
    PyGruenbeckCloudError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
)
from pygruenbeck_cloud.models import Device

from lib.model.smartplugin import SmartPlugin

from .webif import WebInterface


DEVICE_VALUES = {
    'name',
    'series',
    'serial_number',
    'has_error',
    'mode',
    'nominal_flow',
    'raw_water',
    'soft_water',
    'next_regeneration',
    'hardware_version',
    'software_version',
}
PARAMETER_VALUES = {
    'raw_water': 'raw_water_hardness',
    'soft_water': 'soft_water_hardness',
    'nominal_flow': 'nominal_flow_rate',
}
REALTIME_VALUES = {
    'soft_water_quantity',
    'soft_water_quantity_2',
    'regeneration_counter',
    'current_flow_rate',
    'current_flow_rate_2',
    'remaining_capacity_volume',
    'remaining_capacity_volume_2',
    'remaining_capacity_percentage',
    'remaining_capacity_percentage_2',
    'salt_range',
    'salt_consumption',
    'next_service',
    'regeneration_remaining_time',
    'regeneration_step',
    'make_up_water_volume',
    'actual_value_soft_water_hardness',
}
CLIENT_ERRORS = (
    PyGruenbeckCloudError,
    PyGruenbeckCloudConnectionError,
    PyGruenbeckCloudConnectionClosedError,
    PyGruenbeckCloudMissingAuthTokenError,
    PyGruenbeckCloudResponseError,
    PyGruenbeckCloudResponseStatusError,
    aiohttp.ClientError,
    asyncio.TimeoutError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
)


class DeviceSelectionError(Exception):
    """The configured cloud device cannot be selected."""


class Gruenbeck(SmartPlugin):
    """Connect a Grünbeck cloud device to read-only items."""

    PLUGIN_VERSION = '1.0.0'
    ALLOW_MULTIINSTANCE = True

    def __init__(self, sh=None, **kwargs):
        """Read configuration without contacting the cloud."""
        super().__init__()
        self._username = self.get_parameter_value('username')
        self._password = self.get_parameter_value('password')
        self._device_id = self.get_parameter_value('device_id')
        self._cycle = self.get_parameter_value('cycle')
        self._timeout = self.get_parameter_value('timeout')
        self._online = None
        self._parameters_online = None
        self._started = threading.Event()
        self.init_webinterface(WebInterface)

    def run(self):
        """Start the cloud connection in the core-managed event loop."""
        self._started.clear()
        self.start_asyncio(self._run_async())
        if not self._started.wait(self._timeout):
            self.logger.error('Grünbeck cloud worker did not start')

    def stop(self):
        """Stop the cloud connection and its event loop."""
        self.stop_asyncio()

    def parse_item(self, item):
        """Register a read-only item and return no update callback."""
        if self.has_iattr(item.conf, 'gruenbeck_value'):
            name = self.get_iattr_value(item.conf, 'gruenbeck_value')
            if name not in DEVICE_VALUES | REALTIME_VALUES:
                self.logger.warning(f'Unknown Grünbeck value {name!r} for {item.property.path}')
                return None
            self.add_item(item, mapping=name)
        return None

    async def _run_async(self) -> None:
        self._online = None
        self._parameters_online = None
        self.alive = True
        worker = asyncio.create_task(self._worker())
        worker.add_done_callback(self._worker_finished)
        self._started.set()
        try:
            await self.wait_for_asyncio_termination()
        finally:
            self.alive = False
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    def _worker_finished(self, worker: asyncio.Task) -> None:
        if not worker.cancelled() and (error := worker.exception()) is not None:
            self.alive = False
            self.logger.error(f'Grünbeck cloud worker stopped unexpectedly: {type(error).__name__}')

    async def _worker(self) -> None:
        while self.alive:
            try:
                await self._cloud_session()
                raise PyGruenbeckCloudConnectionClosedError()
            except DeviceSelectionError as error:
                self._set_online(False, str(error))
            except CLIENT_ERRORS as error:
                self._set_online(False, type(error).__name__)
            await asyncio.sleep(self._cycle)

    async def _cloud_session(self) -> None:
        client = PyGruenbeckCloud(self._username, self._password)
        # The library logs complete authentication responses at debug level.
        client.logger = logging.getLogger('plugins.gruenbeck.cloud')
        client.logger.disabled = True
        timeout = aiohttp.ClientTimeout(total=self._timeout)
        async with aiohttp.ClientSession(timeout=timeout, cookie_jar=aiohttp.CookieJar(quote_cookie=False)) as session:
            client.session = session
            try:
                if not await client.login():
                    raise DeviceSelectionError('Cloud login failed')
                devices = await client.get_devices()
                if self._device_id:
                    devices = [device for device in devices if device.id == self._device_id]
                elif len(devices) > 1:
                    ids = ', '.join(device.id for device in devices)
                    raise DeviceSelectionError(f'Multiple devices found; configure device_id using one of: {ids}')
                if len(devices) != 1:
                    raise DeviceSelectionError(
                        f'Expected one matching cloud device, found {len(devices)}; configure device_id'
                    )
                await client.set_device(devices[0])
                if self.alive and client.device is not None:
                    self._publish(client.device, DEVICE_VALUES)
                    await self._refresh_parameters(client)
                if not self.alive:
                    return
                await asyncio.wait_for(client.connect(), timeout=self._timeout)
                self._set_online(True)
                if self.alive and client.device is not None:
                    self._publish(client.device, REALTIME_VALUES)
                await self._stream(client)
            finally:
                try:
                    await asyncio.wait_for(client.close(), timeout=self._timeout)
                except CLIENT_ERRORS as error:
                    self.logger.warning(f'Cloud connection cleanup failed: {type(error).__name__}')
                finally:
                    # The client does not close its WebSocket session after a failed or closed connection.
                    if client._ws_session is not None:
                        await client._ws_session.close()

    async def _stream(self, client: PyGruenbeckCloud) -> None:
        listener = asyncio.create_task(client.listen(self._receive))
        refresher = asyncio.create_task(self._refresh(client))
        try:
            done, _ = await asyncio.wait((listener, refresher), return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        finally:
            listener.cancel()
            refresher.cancel()
            await asyncio.gather(listener, refresher, return_exceptions=True)

    async def _refresh(self, client: PyGruenbeckCloud) -> None:
        while self.alive:
            await asyncio.sleep(self._cycle)
            if not self.alive:
                return
            await client.get_device_infos()
            if self.alive and client.device is not None:
                self._publish(client.device, DEVICE_VALUES)
                await self._refresh_parameters(client)
            if not self.alive:
                return
            await client.refresh_sd()
            if self.alive and client.device is not None:
                self._publish(client.device, REALTIME_VALUES)

    def _receive(self, device: Device) -> None:
        if self.alive:
            self._publish(device, REALTIME_VALUES)

    async def _refresh_parameters(self, client: PyGruenbeckCloud) -> None:
        device = client.device
        if device is None or not any(
            self.get_items_for_mapping(name) and getattr(device, name) is None
            for name in PARAMETER_VALUES
        ):
            return
        try:
            device = await asyncio.wait_for(client.get_device_infos_parameters(), timeout=self._timeout)
        except CLIENT_ERRORS as error:
            if self.alive and self._parameters_online is not False:
                self.logger.warning(f'Grünbeck device parameters unavailable: {type(error).__name__}')
            self._parameters_online = False
            return

        if not self.alive:
            return
        if self._parameters_online is False:
            self.logger.info('Grünbeck device parameters available again')
        self._parameters_online = True
        for name, parameter in PARAMETER_VALUES.items():
            if getattr(device, name) is None:
                self._publish_value(name, getattr(device.parameters, parameter))

    def _publish(self, device: Device, names: set[str]) -> None:
        for name in names:
            value = getattr(device if name in DEVICE_VALUES else device.realtime, name)
            self._publish_value(name, value)

    def _publish_value(self, name: str, value: object) -> None:
        if value is None:
            return
        if isinstance(value, (date, datetime, time)):
            value = value.isoformat()
        for item in self.get_items_for_mapping(name):
            if not self.alive:
                return
            if item() != value:
                item(value, self.get_fullname())

    def _set_online(self, online: bool, reason: str = '') -> None:
        if self._online != online or (not online and getattr(self, '_offline_reason', None) != reason):
            if online:
                self.logger.info('Connected to Grünbeck cloud')
            else:
                self.logger.warning(f'Grünbeck cloud unavailable: {reason}')
        self._online = online
        self._offline_reason = None if online else reason
