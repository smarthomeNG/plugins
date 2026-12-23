"""Plugin instances that share a gateway take turns when they opt in with ``shared_bus``."""

import asyncio
import contextlib
import threading

import pytest

from plugins.modbus.buslock import BusLock, shared_lock
from plugins.modbus.tests.test_async_io import Simulator, rig_for, wait_until


async def hold(lock, log, name, release):
    async with lock:
        log.append(name)
        await release.wait()


async def settle():
    await asyncio.sleep(0.05)


def run(scenario):
    asyncio.run(asyncio.wait_for(scenario(BusLock()), 5))


def test_waiters_get_the_lock_in_the_order_they_asked_for_it():
    async def scenario(lock):
        log, release = [], asyncio.Event()
        tasks = []
        for name in 'abcd':
            tasks.append(asyncio.create_task(hold(lock, log, name, release)))
            await settle()
        assert log == ['a']
        release.set()
        await asyncio.gather(*tasks)
        assert log == list('abcd')

    run(scenario)


@pytest.mark.parametrize('cancelled', ['holder', 'waiter'])
def test_a_cancelled_task_does_not_keep_the_lock(cancelled):
    async def scenario(lock):
        log, release = [], asyncio.Event()
        first = asyncio.create_task(hold(lock, log, 'holder', release))
        await settle()
        second = asyncio.create_task(hold(lock, log, 'waiter', release))
        await settle()
        third = asyncio.create_task(hold(lock, log, 'last', release))
        await settle()

        victim = first if cancelled == 'holder' else second
        victim.cancel()
        await asyncio.gather(victim, return_exceptions=True)
        release.set()
        await asyncio.gather(first, second, third, return_exceptions=True)

        assert log == (['holder', 'waiter', 'last'] if cancelled == 'holder' else ['holder', 'last'])

    run(scenario)


def test_lock_excludes_other_event_loops_without_blocking_its_own():
    lock, log = BusLock(), []
    taken, release = threading.Event(), threading.Event()

    async def other_thread():
        async with lock:
            taken.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            log.append('other thread')

    async def this_thread():
        waiting = asyncio.create_task(hold(lock, log, 'this thread', ready))
        await settle()
        assert log == []
        assert not waiting.done()
        release.set()
        await waiting

    ready = asyncio.Event()
    ready.set()
    thread = threading.Thread(target=asyncio.run, args=(other_thread(),))
    thread.start()
    assert taken.wait(2)
    asyncio.run(asyncio.wait_for(this_thread(), 5))
    thread.join(2)

    assert log == ['other thread', 'this thread']


def test_an_endpoint_has_one_lock():
    assert shared_lock('gateway:502') is shared_lock('gateway:502')
    assert shared_lock('gateway:502') is not shared_lock('gateway:503')


# registers apart from each other, so a read pass takes several requests
ITEMS = """
dev:
    value:
        type: num
        modBusAddress: 0
    second:
        type: num
        modBusAddress: 10
    third:
        type: num
        modBusAddress: 20
"""


@pytest.fixture
def simulator():
    server = Simulator()
    try:
        yield server
    finally:
        server.close()


@contextlib.contextmanager
def instances(tmp_path, simulator, *params):
    """Running plugin instances on one gateway, one per set of parameters."""
    rigs = []
    try:
        for number, extra in enumerate(params):
            directory = tmp_path / str(number)
            directory.mkdir()
            rig = rig_for(directory, simulator, items=ITEMS, **extra)
            rigs.append(rig)
            rig.plugin.run()
            wait_until(lambda: rig.plugin.connected)
        yield rigs
    finally:
        for rig in rigs:
            if rig.plugin.alive:
                rig.plugin.stop()


def finished(plugin):
    return plugin._scheduled_read_task is not None and plugin._scheduled_read_task.done()


@pytest.mark.parametrize('shared, at_once', [(True, 1), (False, 2)], ids=['shared_bus', 'default'])
def test_instances_take_turns_only_with_shared_bus(tmp_path, simulator, shared, at_once):
    simulator.delay = 0.1
    params = {'shared_bus': shared}
    with instances(tmp_path, simulator, {**params, 'slaveUnit': 1}, {**params, 'slaveUnit': 2}) as rigs:
        for rig in rigs:
            rig.plugin._trigger_async_read()
        wait_until(lambda: all(finished(rig.plugin) for rig in rigs))

        assert simulator.max_busy == at_once
        assert [rig.item('dev.value')() for rig in rigs] == [1234, 1234]


def test_stopping_the_instance_that_holds_the_bus_hands_it_on(tmp_path, simulator):
    simulator.silent_units.add(1)
    params = {'shared_bus': True, 'timeout': 30, 'retries': 0}
    with instances(tmp_path, simulator, {**params, 'slaveUnit': 1}, {**params, 'slaveUnit': 2}) as (stuck, other):
        stuck.plugin._trigger_async_read()
        wait_until(lambda: simulator.requests)
        other.plugin._trigger_async_read()
        wait_until(lambda: other.plugin._scheduled_read_task is not None)
        assert not finished(other.plugin)
        assert len(simulator.requests) == 1

        stuck.plugin.stop()

        wait_until(lambda: other.item('dev.value')() == 1234)


def test_an_instance_can_stop_while_it_waits_for_the_bus(tmp_path, simulator):
    simulator.silent_units.add(1)
    params = {'shared_bus': True, 'timeout': 1, 'retries': 0}
    with instances(tmp_path, simulator, {**params, 'slaveUnit': 1}, {**params, 'slaveUnit': 2}) as (stuck, other):
        stuck.plugin._trigger_async_read()
        wait_until(lambda: simulator.requests)
        other.plugin._trigger_async_read()
        wait_until(lambda: other.plugin._scheduled_read_task is not None)

        other.plugin.stop()

        assert not other.plugin.pluginThread.is_alive()
        wait_until(lambda: finished(stuck.plugin))
        stuck.plugin._trigger_async_read()
        wait_until(lambda: len(simulator.requests) == 2)
        assert all(unit == 1 for unit, _ in simulator.requests)
