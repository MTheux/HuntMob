import socket
import unittest

from huntmob import port_allocator as pa


class ConsoleAllocationTests(unittest.TestCase):
    def test_picks_first_free_even_port(self):
        self.assertEqual(pa.allocate_console_port(probe=lambda port: False), 5558)

    def test_skips_a_listening_console(self):
        busy = {5558}
        self.assertEqual(pa.allocate_console_port(probe=lambda port: port in busy), 5560)

    def test_busy_adb_line_rules_out_its_console(self):
        # The emulator claims console+1 for adb, so a busy 5559 must rule out 5558.
        self.assertEqual(pa.allocate_console_port(probe=lambda port: port == 5559), 5560)

    def test_skips_a_port_another_lab_reserves(self):
        self.assertEqual(
            pa.allocate_console_port(reserved={5558}, probe=lambda port: False), 5560
        )

    def test_reserved_console_blocks_via_its_adb_line_too(self):
        # A lab owning console 5558 also owns adb line 5559; neither may be reused.
        self.assertEqual(
            pa.allocate_console_port(reserved={5559}, probe=lambda port: False), 5560
        )

    def test_raises_when_every_console_is_taken(self):
        with self.assertRaises(pa.NoFreePortError):
            pa.allocate_console_port(probe=lambda port: True)


class ForwardAllocationTests(unittest.TestCase):
    def test_picks_first_free_forward(self):
        self.assertEqual(pa.allocate_forward_port(probe=lambda port: False), 27060)

    def test_skips_reserved_and_listening(self):
        self.assertEqual(
            pa.allocate_forward_port(reserved={27060}, probe=lambda port: port == 27061),
            27062,
        )

    def test_raises_when_every_forward_is_taken(self):
        with self.assertRaises(pa.NoFreePortError):
            pa.allocate_forward_port(probe=lambda port: True)


class ProbeTests(unittest.TestCase):
    def test_unbound_port_is_not_listening(self):
        probe = socket.socket()
        probe.bind(("127.0.0.1", 0))
        free = probe.getsockname()[1]
        probe.close()
        self.assertFalse(pa.is_listening(free))

    def test_bound_listening_port_is_detected(self):
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        try:
            self.assertTrue(pa.is_listening(server.getsockname()[1]))
        finally:
            server.close()


if __name__ == "__main__":
    unittest.main()
