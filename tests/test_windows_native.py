import os
import struct
import unittest
from unittest.mock import Mock, patch

import autologin_v4 as m

if os.name == 'nt':
    import bjtu_windows as win


class WindowsBackendTests(unittest.TestCase):
    def setUp(self):
        self.native = Mock()
        mocks = patch.multiple(m, IS_WINDOWS=True, windows_native=self.native,
                               run_command=Mock(), log=Mock(), WLAN_IFACE_ENV='')
        mocks.start()
        self.addCleanup(mocks.stop)
        self.app = m.AutoLogin()

    def test_native_snapshot_refreshes_index_without_powershell(self):
        self.native.adapters.side_effect = [
            [dict(iface='WLAN', ifindex=i, media='802.11')] for i in (13, 27)]
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            self.assertEqual(self.app.windows_adapters()[0]['ifindex'], 13)
            self.assertEqual(self.app.wireless_iface()['ifindex'], 13)
            clock.return_value += 5
            self.assertEqual(self.app.wireless_iface()['ifindex'], 27)
        self.assertEqual(self.native.adapters.call_count, 2)
        m.run_command.assert_not_called()

    def test_empty_snapshot_does_not_trigger_shell(self):
        self.native.adapters.return_value = []
        self.assertEqual(self.app.windows_adapters(), [])
        m.run_command.assert_not_called()

    def test_powershell_fallback_and_recovery(self):
        self.native.adapters.side_effect = [OSError(), []]
        m.run_command.return_value = '{"ifIndex":12,"Name":"LAN","Status":"Up","Gateway":true}'
        with patch.object(m.time, 'monotonic', return_value=10) as clock:
            self.assertTrue(self.app.windows_adapters()[0]['gateway'])
            clock.return_value += 5
            self.assertEqual(self.app.windows_adapters()[0]['ifindex'], 12)
            clock.return_value += 11
            self.assertEqual(self.app.windows_adapters(), [])
        m.run_command.assert_called_once()
        self.assertEqual(m.run_command.call_args[0][0][0], 'powershell')

    def test_radio_off_or_unknown_never_requests_connection(self):
        self.native.current_ssid.return_value = None
        self.app.wireless_iface = lambda: dict(iface='WLAN', ifindex=13)
        self.assertIsNone(self.app.wifi_path(connect=True))
        m.run_command.assert_not_called()

    def test_netsh_fallback_recovers(self):
        self.native.current_ssid.side_effect = [OSError(), m.TARGET_SSID]
        m.run_command.return_value = 'Name : WLAN\nState : connected\nSSID : hotspot'
        with patch.object(m.time, 'monotonic', return_value=100) as clock:
            self.assertEqual(self.app.current_ssid('WLAN'), 'hotspot')
            clock.return_value += 31
            self.assertEqual(self.app.current_ssid('WLAN'), m.TARGET_SSID)
        m.run_command.assert_called_once()


@unittest.skipUnless(os.name == 'nt', 'Windows SDK layouts')
class WindowsAPITests(unittest.TestCase):
    def test_hardware_and_interface_types(self):
        def make(index, flags, kind):
            return win._Interface(index=index, flags=flags, if_type=kind,
                                  alias='nic' + str(index), status=1)
        rows = [make(4, 1, 6), make(5, 1, 71), make(6, 0, 6), make(7, 3, 6)]
        addr = win._Address(index=4, origin=1)
        addr.address[1] = int.from_bytes(bytes([172, 19, 2, 5]), 'little')
        routes = [win._Route(index=4, prefix=0), win._Route(index=5, prefix=24)]
        with patch.object(win, '_rows', side_effect=[routes, [addr], rows]):
            wired, wifi = win.adapters()
        self.assertTrue(wired['gateway'])
        self.assertEqual(wired['manual'], ['172.19.2.5'])
        self.assertFalse(wifi['gateway'])
        self.assertTrue(m.AutoLogin.is_wireless_adapter(wifi))

    def test_radio_states(self):
        for sw, hw, expected in [(1, 1, ''), (1, 2, None), (2, 1, None), (0, 0, None)]:
            values = {6: struct.pack('<I', 4), 4: struct.pack('<4I', 1, 0, sw, hw)}
            self.assertEqual(win._ssid(values.__getitem__), expected)
        for state in (0, 2, 3, 5, 6, 7):
            self.assertIsNone(win._ssid(lambda op: struct.pack('<I', state)))
        self.assertIsNone(win._ssid(lambda op: struct.pack('<I', 4)))

    def test_connection_uses_ssid_length_not_profile(self):
        for name in ['web.wlan.bjtu', '手机热点', 'x' * 32]:
            raw = name.encode()
            # WLAN_CONNECTION_ATTRIBUTES: two DWORDs, WCHAR[256], DOT11_SSID.
            data = struct.pack('<II512sI32s', 1, 0, b'different', len(raw), raw)
            values = {6: struct.pack('<I', 1), 7: data}
            self.assertEqual(win._ssid(values.__getitem__), name)
        values[7] = struct.pack('<II512sI32s', 1, 0, b'', 33, b'')
        self.assertIsNone(win._ssid(values.__getitem__))

    def test_close_handle_on_failed_query(self):
        api = win._Wifi()
        api.open = Mock(return_value=0)
        api.close = Mock()
        api.query = Mock(return_value=5)
        with self.assertRaises(OSError), api.session() as handle:
            api.read(handle, win.GUID(), 6)
        api.close.assert_called_once()

    def test_live_tables_without_network_changes(self):
        rows = win.adapters()
        self.assertTrue(all(r['ifindex'] > 0 and r['iface'] for r in rows))
