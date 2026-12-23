"""Repeating errors are logged a few times, then summed up."""

import logging

import pytest

from plugins.modbus.logthrottle import RepeatLimiter
from plugins.modbus.tests.test_async_io import Simulator, rig_for, wait_until


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def limiter(**options):
    logged, clock = [], Clock()
    return RepeatLimiter(logged.append, first=3, window=3600, clock=clock, **options), logged, clock


def test_occurrences_beyond_the_first_are_counted_and_summed_up_after_the_window():
    errors, logged, clock = limiter()

    for number in range(8):
        errors.report('read', f'read error {number}')
    assert logged[:2] == ['read error 0', 'read error 1']
    assert logged[2].startswith('read error 2 [')
    assert len(logged) == 3

    errors.flush()
    assert len(logged) == 3
    clock.now = 3600
    errors.flush()

    assert len(logged) == 4
    assert logged[3].startswith('read error 7 [5 more')
    assert '60 min' in logged[3]


def test_different_errors_are_counted_apart():
    errors, logged, _ = limiter()

    for _number in range(5):
        errors.report('read', 'read error')
    errors.report('write', 'write error')

    assert logged[-1] == 'write error'


def test_an_error_is_logged_again_in_the_next_window():
    errors, logged, clock = limiter()
    for _number in range(4):
        errors.report('read', 'read error')

    clock.now = 4000
    errors.report('read', 'read error')

    assert '[1 more' in logged[-2]
    assert logged[-1] == 'read error'


def test_no_summary_if_nothing_was_left_out():
    errors, logged, clock = limiter()
    errors.report('read', 'read error')

    clock.now = 3600
    errors.flush()

    assert logged == ['read error']


def test_everything_is_logged_when_verbose():
    errors, logged, _ = limiter(verbose=lambda: True)

    for _number in range(8):
        errors.report('read', 'read error')

    assert logged == ['read error'] * 8


ITEMS = """
dev:
    value:
        type: num
        modBusAddress: 0
        modBusDirection: write
"""


@pytest.fixture
def failing(tmp_path):
    """A running plugin above log level DEBUG whose first 12 writes are rejected."""
    simulator = Simulator()
    simulator.write_errors = [2] * 12
    rig = rig_for(tmp_path, simulator, cycle=0, items=ITEMS)
    logger = rig.plugin.logger.logger
    level = logger.level
    logger.setLevel(logging.INFO)
    try:
        rig.plugin.run()
        wait_until(lambda: rig.plugin.connected)
        yield rig, simulator
    finally:
        if rig.plugin.alive:
            rig.plugin.stop()
        logger.setLevel(level)
        simulator.close()


def write_twelve(rig, simulator):
    for value in range(12):
        rig.item('dev.value')(value + 1, 'test')
    wait_until(lambda: len(simulator.requests) == 12 and not rig.plugin._write_tasks)


def messages(rig, text):
    return [x for x in rig.logs.messages() if text in x]


def test_plugin_sums_up_repeated_write_errors_when_stopped(failing):
    rig, simulator = failing
    write_twelve(rig, simulator)
    assert len(messages(rig, 'write error')) == 10

    rig.plugin.stop()

    assert '2 more' in messages(rig, 'write error')[-1]


def test_plugin_sums_up_when_the_window_is_over(failing):
    rig, simulator = failing
    write_twelve(rig, simulator)

    rig.plugin._errors.window = 0.1

    wait_until(lambda: messages(rig, '2 more'))
