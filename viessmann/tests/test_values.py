"""Values the plugin decodes from the device's reply bytes."""

import unittest

from lib.metadata import Metadata
from plugins.viessmann import viessmann
from tests.mock.core import MockSmartHome


def _plugin(model: str) -> viessmann:
    """A plugin instance for ``model`` with its command set loaded and no connection."""
    sh = MockSmartHome()
    viessmann._parameters = {
        'model': model,
        'serialport': '/dev/null',
        'cycle': 300,
        'plugin_path': 'plugins.viessmann',
        'command_class': 'SDPCommandViessmann',
    }
    plugin = viessmann.__new__(viessmann)
    plugin._set_sh(sh)
    plugin.metadata = Metadata(sh, 'viessmann', 'plugin', classpath='plugins.viessmann')
    plugin.__init__(sh)
    return plugin


class TestDividedValues(unittest.TestCase):
    """Commands whose raw integer is divided keep the fraction."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.commands = _plugin('V200WO1C')._commands

    def decode(self, command: str, raw: int, length: int) -> float:
        """The item value for the little-endian reply ``raw`` of ``length`` bytes."""
        reply = bytearray(raw.to_bytes(length, byteorder='little', signed=True))
        return self.commands.get_shng_data(command, reply)

    def test_heating_curve_slope(self):
        self.assertEqual(self.decode('Heizkreis.Heizkennlinie.Neigung', 5, 2), 0.5)

    def test_negative_offset_keeps_fraction(self):
        self.assertEqual(self.decode('Heizkreis.Heizkennlinie.Niveau', -15, 2), -1.5)

    def test_operating_hours_keep_fraction(self):
        self.assertEqual(self.decode('Statistik.Laufzeiten.VerdichterWP', 5400, 4), 1.5)


if __name__ == '__main__':
    unittest.main(verbosity=2)
