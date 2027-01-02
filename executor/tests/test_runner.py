"""Code runs like a logic, with its own output and with errors that name the line."""

import io
import random
import sys
import threading
import time

import tests.common as common
from plugins.executor import runner
from plugins.executor.runner import BackgroundRun, capture_output, run_code

common.register_shng_log_levels()


def test_functions_see_imports_and_each_other():
    code = 'import json\ndef a():\n    return json.dumps([1])\ndef b():\n    return a()\nprint(b())'

    result = run_code(code, {})

    assert result['error'] == ''
    assert result['output'] == '[1]\n'


def test_names_of_the_namespace_are_available():
    assert run_code('print(value + 1)', {'value': 41})['output'] == '42\n'


def test_error_names_the_line_and_keeps_the_output():
    result = run_code('print("before")\ndef f():\n    return 1 / 0\nf()\n', {})

    assert result['output'] == 'before\n'
    assert result['line'] == 3
    assert 'ZeroDivisionError' in result['error']
    assert 'return 1 / 0' in result['error']
    assert 'runner.py' not in result['error']


def test_error_in_a_library_names_the_line_of_the_code():
    result = run_code('import json\n\njson.loads("x")\n', {})

    assert result['line'] == 3
    assert 'JSONDecodeError' in result['error']


def test_syntax_error_names_the_line():
    result = run_code('a = 1\nb = = 2\n', {})

    assert result['line'] == 2
    assert 'SyntaxError' in result['error']


def test_exit_ends_the_code_only():
    for call in ('exit()', 'quit()', 'import sys; sys.exit()'):
        result = run_code(f'print(1)\n{call}\nprint(2)', {})

        assert result['output'] == '1\n', call
        assert result['error'] == ''
    assert run_code('exit("reason")', {})['output'] == 'reason\n'


def test_logger_formats_all_levels():
    levels = ['debug', 'info', 'warning', 'error', 'critical', 'notice', 'dbghigh', 'dbgmed', 'dbglow']

    result = run_code('\n'.join(f"logger.{level}('%s %d', '{level}', 1)" for level in levels), {})

    assert result['error'] == ''
    assert result['output'].splitlines() == [f'{level.upper()}: {level} 1' for level in levels]


def test_output_of_other_threads_is_not_captured(monkeypatch):
    process_output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', process_output)
    inside, printed = threading.Event(), threading.Event()

    def other():
        inside.wait(10)
        print('other')
        printed.set()

    thread = threading.Thread(target=other)
    thread.start()
    result = run_code('inside.set()\nprinted.wait(10)\nprint("own")', {'inside': inside, 'printed': printed})
    thread.join(10)

    assert result['output'] == 'own\n'
    assert process_output.getvalue() == 'other\n'
    assert sys.stdout is process_output


def test_overlapping_runs_keep_their_output_and_restore_stdout(monkeypatch):
    process_output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', process_output)
    first_inside, first_may_end = threading.Event(), threading.Event()
    buffers = [io.StringIO(), io.StringIO()]

    def first():
        with capture_output(buffers[0]):
            first_inside.set()
            first_may_end.wait(10)
            print('first')

    thread = threading.Thread(target=first)
    thread.start()
    first_inside.wait(10)
    with capture_output(buffers[1]):
        first_may_end.set()
        thread.join(10)
        print('second')
    print('after')

    assert [buffer.getvalue() for buffer in buffers] == ['first\n', 'second\n']
    assert process_output.getvalue() == 'after\n'
    assert sys.stdout is process_output


def wait_for(condition):
    """Wait until the condition is true, at most 10 seconds."""
    end = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < end, 'condition not reached'
        time.sleep(0.005)


def test_output_can_be_read_while_the_code_is_running():
    may_end = threading.Event()
    run = BackgroundRun(
        'print("ä1")\nlogger.info("two")\nmay_end.wait(10)\nprint("three")\n1 / 0', {'may_end': may_end}, 'test'
    )
    wait_for(lambda: 'two' in run.read()['output'])

    first = run.read()
    may_end.set()
    wait_for(lambda: run.finished)
    rest = run.read(first['offset'])

    assert (first['output'], first['finished']) == ('ä1\nINFO: two\n', False)
    assert (rest['output'], rest['finished'], rest['line']) == ('three\n', True, 5)
    assert 'ZeroDivisionError' in rest['error']


def test_every_exception_ends_the_run():
    for error in ('KeyboardInterrupt', 'GeneratorExit', 'BaseException'):
        run = BackgroundRun(f'raise {error}()', {}, 'test')
        wait_for(lambda: run.finished)

        assert error in run.read()['error']


def test_endless_code_is_cancelled():
    code = """
try:
    while True:
        try:
            print('step')
            sleep(0.001)
        except Exception:
            pass
finally:
    print('cleaned up')
"""
    run = BackgroundRun(code, {'sleep': time.sleep}, 'test')
    wait_for(lambda: run.read()['output'])

    assert run.cancel()
    wait_for(lambda: run.finished)

    result = run.read()
    assert (result['cancelled'], result['error']) == (True, '')
    assert result['output'].endswith('cleaned up\n')
    assert not run.cancel()


def test_cancelling_twice_does_not_interrupt_the_cleanup():
    started, cleaning, may_end = (threading.Event() for _ in range(3))
    code = """
try:
    started.set()
    while True:
        pass
finally:
    cleaning.set()
    while not may_end.is_set():
        pass
    print('cleaned up')
"""
    run = BackgroundRun(code, {'started': started, 'cleaning': cleaning, 'may_end': may_end}, 'test')
    assert started.wait(10)

    assert run.cancel()
    assert cleaning.wait(10)

    assert run.cancel()
    time.sleep(0.1)
    may_end.set()
    wait_for(lambda: run.finished)

    assert run.read()['cancelled']
    assert run.read()['output'] == 'cleaned up\n'


def test_code_which_catches_the_cancellation_can_be_cancelled_again(monkeypatch):
    monkeypatch.setattr(runner, 'CANCEL_PAUSE', 0)
    started, caught = threading.Event(), threading.Event()
    code = """
try:
    started.set()
    while True:
        pass
except BaseException:
    caught.set()
while True:
    pass
"""
    run = BackgroundRun(code, {'started': started, 'caught': caught}, 'test')
    assert started.wait(10)

    assert run.cancel()
    assert caught.wait(10)

    wait_for(lambda: not run.cancel())
    wait_for(lambda: run.finished)

    assert run.read()['cancelled']


def test_cancelling_at_the_end_does_not_break_the_cleanup(monkeypatch):
    process_output = io.StringIO()
    monkeypatch.setattr(sys, 'stdout', process_output)
    for _ in range(500):
        run = BackgroundRun('for i in range(300): pass\nprint(1)', {}, 'test')
        time.sleep(random.random() / 5000)
        run.cancel()
        wait_for(lambda: run.finished)

        result = run.read()
        assert result['error'] == ''
        assert result['cancelled'] or result['output'] == '1\n'
    assert sys.stdout is process_output
