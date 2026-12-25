"""Decoding of DPT 16 strings, which are padded with null bytes to 14 bytes on the bus."""

import unittest

from plugins.knx import dpts


class TestDpt16(unittest.TestCase):
    def test_padding_is_removed(self):
        for dpt in ('16', '16000', '16001', '16.001'):
            with self.subTest(dpt=dpt):
                self.assertEqual(dpts.decode[dpt](b'Raum 1' + bytes(8)), 'Raum 1')

    def test_trailing_zero_digits_are_kept(self):
        for dpt in ('16', '16000', '16001', '16.001'):
            with self.subTest(dpt=dpt):
                self.assertEqual(dpts.decode[dpt](b'Temperatur 100'), 'Temperatur 100')

    def test_empty_string(self):
        for dpt in ('16', '16001'):
            with self.subTest(dpt=dpt):
                self.assertEqual(dpts.decode[dpt](bytes(14)), '')

    def test_latin1_round_trip(self):
        # the first byte of an encoded telegram is not part of the string
        self.assertEqual(dpts.decode['16001'](bytes(dpts.encode['16001']('Küche 20'))[1:]), 'Küche 20')


if __name__ == '__main__':
    unittest.main()
