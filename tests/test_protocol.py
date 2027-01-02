"""Protocol tests: the bytes a command sends and how the connection is used.

They load the device module on its own, so they need neither Home Assistant nor a light.
The RGB1 cases come from the hardware checks in pull request #11.
"""

import asyncio
import importlib
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from bleak.backends.device import BLEDevice

# Load the protocol module without running the Home Assistant integration setup.
package = ModuleType("neewer_protocol_tests")
package.__path__ = [str(Path(__file__).resolve().parents[1] / "custom_components" / "neewer_ble")]
sys.modules[package.__name__] = package
protocol = importlib.import_module(f"{package.__name__}.neewer_device")
NeewerLightDevice = protocol.NeewerLightDevice

ADDRESS = "12:34:56:78:9A:BC"
RGB1 = "NW-20200015&FFFFFFFF"
POWER_ON = bytes.fromhex("78 8d 08 12 34 56 78 9a bc 81 01 f9")
POWER_OFF = bytes.fromhex("78 8d 08 12 34 56 78 9a bc 81 02 fa")


class ProtocolTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        # On macOS the Infinity commands look the light's MAC up with system_profiler;
        # everywhere else, and here, the Bluetooth address is the MAC.
        system = patch.object(protocol.platform, "system", return_value="Linux")
        system.start()
        self.addCleanup(system.stop)

    def make_device(self, name=RGB1, connected=True):
        device = NeewerLightDevice(BLEDevice(ADDRESS, name, {}))
        client = SimpleNamespace(
            is_connected=True,
            disconnect=AsyncMock(),
            write_gatt_char=AsyncMock(),
        )
        if connected:
            device._client = client
        # Closes the connection and stops the idle timer a command leaves behind.
        self.addAsyncCleanup(device.disconnect)
        return device, client

    @staticmethod
    def written(client):
        return [call.args[1] for call in client.write_gatt_char.call_args_list]

    def test_rgb1_is_recognised_by_its_code_as_an_infinity_rgb_light(self):
        device, _ = self.make_device()
        self.assertEqual(device.model_name, "RGB1")
        self.assertTrue(device.supports_rgb)
        self.assertTrue(device.uses_infinity_protocol)
        self.assertTrue(device.uses_real_power)

    def test_a_bluetooth_name_that_says_nothing_gives_way_to_a_name_that_matches_a_model(self):
        pick = protocol.pick_light_name
        # A TL21C once came up over Bluetooth as "XT-" and its address (pull request #24).
        self.assertEqual(pick("XT-123456789ABC", "NEEWER-TL21C", "Neewer Light"), "NEEWER-TL21C")
        # The same when the "XT-" name was already saved: the entry name still tells the model.
        self.assertEqual(pick("XT-123456789ABC", "XT-123456789ABC", "NEEWER-TL21C"), "NEEWER-TL21C")
        for stored in ("NW-20200015&FFFFFFFF", "MS150B-9A785C", "Neewer CB60B"):
            self.assertEqual(pick("XT-123456789ABC", stored, "Neewer Light"), stored)

    def test_a_bluetooth_name_that_tells_the_model_is_kept(self):
        pick = protocol.pick_light_name
        # The MS150B in issue #2 has no "NEEWER" or "NW-" in its name; the default name must not win.
        self.assertEqual(pick("MS150B-9A785C", "Neewer Light", "Neewer Light"), "MS150B-9A785C")
        self.assertEqual(pick("NEEWER-RGB480", "NEEWER-RGB660", "Neewer GL1"), "NEEWER-RGB480")
        # Also a cut-off name that the detection already resolves, as before.
        self.assertEqual(pick("NEEWER-TL21", None, "RGB 1"), "NEEWER-TL21")
        self.assertEqual(pick("TL", "NEEWER-TL21C", "Neewer Light"), "TL")

    def test_a_neewer_name_of_a_model_that_is_not_supported_is_kept(self):
        pick = protocol.pick_light_name
        # Otherwise an entry called "Neewer RGB 1" would turn an unknown light into an RGB1.
        self.assertEqual(pick("NEEWER-XYZ99", None, "Neewer RGB 1"), "NEEWER-XYZ99")
        self.assertEqual(pick("NW-20299999&123456", None, "Neewer RGB 1"), "NW-20299999&123456")

    def test_a_later_name_must_begin_with_a_whole_model_code_or_name(self):
        pick = protocol.pick_light_name
        # "Neewer 2" cleans to "2", which is inside several model codes.
        self.assertEqual(pick("XT-123456789ABC", None, "Neewer 2"), "XT-123456789ABC")
        self.assertIsNone(protocol.match_model(pick(None, None, "Neewer 2"), partial=False))
        # A model code somewhere inside a longer name does not count either.
        self.assertEqual(pick("XT-123456789ABC", None, "Studio RGB 10"), "XT-123456789ABC")
        # Nor does a model name that runs on into another digit; a suffix after a separator is fine.
        for entry in ("RGB 10", "Neewer RGB 10", "NEEWER-GL1C", "RGB Neewer 1"):
            self.assertEqual(pick("XT-123456789ABC", None, entry), "XT-123456789ABC")
        self.assertEqual(pick("XT-123456789ABC", "NEEWER-RGB660 PRO", "Desk"), "NEEWER-RGB660 PRO")
        # A name in which the usual detection reads another model is skipped, so the model cannot
        # change when the light is not heard.
        self.assertIsNone(protocol.match_model("NEEWER-RGB1-TL21C", partial=False))
        self.assertEqual(pick("XT-123456789ABC", "NEEWER-TL21C-20220035", "NEEWER-TL21C"), "NEEWER-TL21C")
        self.assertEqual(pick("XT-123456789ABC", "NEEWER-GL1 PRO2", "Neewer Light"), "XT-123456789ABC")
        self.assertEqual(protocol.match_model("NEEWER-RGB660 PRO", partial=False)["name"], "RGB660 PRO")
        self.assertEqual(pick("12:34:CB:60:B7:89", "XT-1234CB60B789", "Desk"), "12:34:CB:60:B7:89")
        self.assertIsNone(pick(None, ""))

    def test_the_chosen_name_sets_the_model_and_the_bluetooth_name_stays(self):
        chosen = protocol.pick_light_name("XT-123456789ABC", "NEEWER-TL21C", "Neewer Light")
        device = NeewerLightDevice(
            BLEDevice(ADDRESS, "XT-123456789ABC", {}),
            model_info=protocol.match_model(chosen, partial=False),
        )
        self.assertEqual(device.model_name, "TL21C")
        self.assertTrue(device.supports_rgb)
        self.assertEqual(device.name, "XT-123456789ABC")

    async def test_rgb1_off_is_the_power_command_and_keeps_the_brightness(self):
        device, client = self.make_device()
        self.assertTrue(await device.turn_off())
        self.assertEqual(self.written(client), [POWER_OFF])
        self.assertEqual(device.brightness, 100)
        self.assertFalse(device.is_on)
        client.disconnect.assert_not_awaited()

    async def test_rgb1_is_woken_before_its_first_colour_or_white_command(self):
        for colour in [False, True]:
            with self.subTest(colour=colour):
                device, client = self.make_device()
                if colour:
                    self.assertTrue(await device.set_rgb(240, 100, 30))
                else:
                    self.assertTrue(await device.turn_on(brightness=30, color_temp_kelvin=4500))
                first, second = self.written(client)
                self.assertEqual(first, POWER_ON)
                self.assertEqual(second[1], 0x8F if colour else 0x90)
                self.assertEqual(second[3:9], bytes.fromhex("12 34 56 78 9a bc"))
                self.assertTrue(device.is_on)

    async def test_power_is_sent_once_then_again_after_off_or_a_lost_connection(self):
        device, client = self.make_device()
        await device.set_rgb(240, 100, 30)
        await device.set_rgb(120, 100, 40)
        self.assertEqual(self.written(client).count(POWER_ON), 1)
        await device.turn_off()
        await device.turn_on(brightness=30)
        self.assertEqual(self.written(client).count(POWER_ON), 2)
        # The light lost power and came back: it may be in standby again.
        device._handle_disconnect(client)
        with patch.object(protocol, "establish_connection", AsyncMock(return_value=client)):
            await device.turn_on(brightness=50)
        self.assertEqual(self.written(client).count(POWER_ON), 3)

    async def test_brightness_alone_keeps_an_rgb_light_in_colour(self):
        device, client = self.make_device("NEEWER-RGB660")
        await device.set_rgb(240, 100, 30)
        await device.turn_on(brightness=60)
        last = self.written(client)[-1]
        self.assertEqual(last[1], 0x86, "still the HSI command, not CCT")
        self.assertEqual(last[3] | (last[4] << 8), 240)
        self.assertEqual(last[6], 60)

    def test_colour_temperature_is_sent_as_kelvin_over_a_hundred(self):
        device, _ = self.make_device("NW-20220014&0A1B2C")
        self.assertEqual(device.model_name, "CB60B")
        for kelvin, byte in [(2700, 27), (4400, 44), (6500, 65), (9000, 65), (1000, 27)]:
            device._kelvin = device._snap_kelvin(kelvin)
            self.assertEqual(device._build_cct_command(50, device._temp_byte())[4], byte, kelvin)

    async def test_the_connection_is_reused_until_it_is_closed(self):
        device, client = self.make_device(connected=False)
        with patch.object(protocol, "establish_connection", AsyncMock(return_value=client)) as connect:
            self.assertTrue(await device.set_rgb(120, 100, 30))
            self.assertTrue(await device.set_rgb(240, 100, 40))
            self.assertTrue(await device.turn_off())
            self.assertTrue(await device.turn_on(brightness=30))
            connect.assert_awaited_once()
            client.disconnect.assert_not_awaited()
            await device.disconnect()
            client.disconnect.assert_awaited_once()
            self.assertTrue(await device.turn_on(brightness=30))
            self.assertEqual(connect.await_count, 2)

    async def test_with_no_time_to_keep_it_the_connection_closes_after_each_command(self):
        device, client = self.make_device(connected=False)
        device.set_defaults(100, 3200, disconnect_after=0)
        with patch.object(protocol, "establish_connection", AsyncMock(return_value=client)) as connect:
            await device.turn_on(brightness=30)
            await device.turn_on(brightness=40)
        self.assertEqual(connect.await_count, 2)
        self.assertEqual(client.disconnect.await_count, 2)

    async def test_a_connection_set_to_stay_open_is_not_closed_on_a_timer(self):
        device, client = self.make_device(connected=False)
        # Even with no seconds to keep it: "never close" wins.
        device.set_defaults(100, 3200, disconnect_after=0, keep_connected=True)
        with patch.object(protocol, "establish_connection", AsyncMock(return_value=client)) as connect:
            await device.turn_on(brightness=30)
            await device.turn_on(brightness=40)
        connect.assert_awaited_once()
        client.disconnect.assert_not_awaited()
        self.assertIsNone(device._disconnect_timer)
        # Turned off again, the open connection gets its timer back at once.
        device.set_defaults(100, 3200, disconnect_after=600, keep_connected=False)
        self.assertIsNotNone(device._disconnect_timer)
        # And turned on, the timer of a connection that is already open stops.
        device.set_defaults(100, 3200, disconnect_after=600, keep_connected=True)
        self.assertIsNone(device._disconnect_timer)

    async def test_simultaneous_connects_share_one_connection(self):
        device, client = self.make_device(connected=False)

        async def establish(*args, **kwargs):
            await asyncio.sleep(0)
            return client

        with patch.object(protocol, "establish_connection", AsyncMock(side_effect=establish)) as connect:
            self.assertEqual(await asyncio.gather(device.connect(), device.connect()), [True, True])
            connect.assert_awaited_once()

    async def test_a_light_that_stops_answering_fails_and_keeps_its_old_state(self):
        device, client = self.make_device()
        client.write_gatt_char.side_effect = protocol.BleakError("Connection lost")
        unreachable = AsyncMock(side_effect=protocol.BleakError("not found"))
        with patch.object(protocol, "establish_connection", unreachable):
            self.assertFalse(await device.set_rgb(120, 100, 30))
        self.assertFalse(device.is_connected)
        self.assertFalse(device.is_on)
        self.assertEqual(device.brightness, 100)

    async def test_a_stale_connection_is_opened_again_once(self):
        device, stale = self.make_device()
        stale.write_gatt_char.side_effect = protocol.BleakError("Connection lost")
        fresh = SimpleNamespace(is_connected=True, disconnect=AsyncMock(), write_gatt_char=AsyncMock())
        with patch.object(protocol, "establish_connection", AsyncMock(return_value=fresh)) as connect:
            self.assertTrue(await device.turn_on(brightness=30))
        connect.assert_awaited_once()
        self.assertEqual(self.written(fresh)[0], POWER_ON)

    def test_tl97c_is_recognised_by_its_name_as_a_standard_rgb_light(self):
        device, _ = self.make_device("NEEWER-TL97C")
        self.assertEqual(device.model_name, "TL97C")
        self.assertTrue(device.supports_rgb)
        self.assertEqual(device.light_type, 0)

    def test_lights_named_rgb1_and_more_digits_are_not_taken_for_the_rgb1_wand(self):
        # "RGB1" is inside all of these names; the longer model must win (RGB168: issue #8).
        for name, light_type in [("NEEWER-RGB168", 2), ("NEEWER-RGB18", 0), ("NEEWER-RGB190", 0),
                                 ("NEEWER-RGB140", 1), ("NEEWER-RGB1000", 1), ("NEEWER-RGB1200", 1)]:
            device, _ = self.make_device(name)
            self.assertEqual(device.model_name, name.removeprefix("NEEWER-"))
            self.assertEqual(device.light_type, light_type, name)
            self.assertFalse(device.uses_real_power, name)
        device, _ = self.make_device("NEEWER-RGB168")
        self.assertEqual(bytes(device._build_cct_command(50, 44)), bytes.fromhex("78 87 03 32 2c 32 92"))
        self.assertEqual(self.make_device("NEEWER-RGB1")[0].model_name, "RGB1")

    def test_rgb450_and_snl1320_are_recognised_by_their_names(self):
        device, _ = self.make_device("NEEWER-RGB450")
        self.assertEqual(device.model_name, "RGB450")
        self.assertTrue(device.supports_rgb)
        self.assertEqual(device.light_type, 0)
        self.assertEqual(bytes(device._build_hsi_command(300, 100, 50)), bytes.fromhex("78 86 04 2c 01 64 32 c5"))
        device, _ = self.make_device("NEEWER-SNL1320")
        self.assertEqual(device.model_name, "SNL-1320")
        self.assertTrue(device.is_cct_only)
        self.assertEqual(device.color_temp_range, (3200, 5600))

    def test_tl120c_takes_the_standard_commands_with_a_longer_cct_command(self):
        device, _ = self.make_device("NW-20240047&34980400")
        self.assertEqual(device.model_name, "TL120C")
        self.assertTrue(device.supports_rgb)
        self.assertEqual(device.color_temp_range, (2500, 10000))
        # Brightness 50, 4400 K, neutral green-magenta, then the two zero bytes.
        self.assertEqual(bytes(device._build_cct_command(50, 44)), bytes.fromhex("78 87 05 32 2c 32 00 00 94"))
        self.assertEqual(bytes(device._build_hsi_command(300, 100, 50)), bytes.fromhex("78 86 04 2c 01 64 32 c5"))

    def test_sl90_pro_is_recognised_by_its_code_and_takes_the_infinity_commands(self):
        device, _ = self.make_device("NW-20240073&34980400")
        self.assertEqual(device.model_name, "SL90 Pro")
        self.assertTrue(device.supports_rgb)
        self.assertTrue(device.uses_infinity_protocol)
        self.assertEqual(device.color_temp_range, (2500, 10000))
        self.assertEqual(
            bytes(device._build_cct_command(50, 44)),
            bytes.fromhex("78 90 0b 12 34 56 78 9a bc 87 32 2c 32 04 98"),
        )

    def test_ms150c_is_recognised_by_its_code_and_takes_the_infinity_commands(self):
        device, _ = self.make_device("NW-20250031&A6770600")
        self.assertEqual(device.model_name, "MS150C")
        self.assertTrue(device.supports_rgb)
        self.assertTrue(device.uses_infinity_protocol)
        self.assertEqual(device.color_temp_range, (2700, 6500))

    async def test_an_older_rgb_panel_plays_its_scenes_with_the_scene_command(self):
        device, client = self.make_device("NEEWER-RGB530 PRO")
        self.assertEqual(device.model_name, "RGB530 PRO")
        self.assertEqual(device.effect_list[:3], ["off", "Cop car", "Ambulance"])
        self.assertEqual(len(device.effect_list), 10)
        await device.set_rgb(240, 100, 30)
        # Party is scene 5, at brightness 60.
        self.assertTrue(await device.turn_on(brightness=60, effect="Party"))
        self.assertEqual(self.written(client)[-1], bytes.fromhex("78 88 02 3c 05 43"))
        self.assertEqual(device.effect, "Party")
        # A brightness change keeps the scene; "off" goes back to the color from before.
        await device.turn_on(brightness=40)
        self.assertEqual(self.written(client)[-1], bytes.fromhex("78 88 02 28 05 2f"))
        await device.turn_on(effect="off")
        self.assertEqual(self.written(client)[-1][1], 0x86)
        self.assertIsNone(device.effect)
        # Choosing a white or a color ends a scene as well.
        await device.turn_on(effect="Candlelight")
        await device.turn_on(color_temp_kelvin=4400)
        self.assertEqual(self.written(client)[-1][1], 0x87)
        self.assertIsNone(device.effect)

    async def test_lights_without_scenes_or_effects_refuse_them(self):
        device, client = self.make_device("NEEWER-TL97C")
        self.assertIsNone(device.effect_list)
        await device.turn_on(effect="Party")
        self.assertIsNone(device.effect)
        # The CB60B keeps its own effects and their command.
        device, client = self.make_device("NW-20220014&0A1B2C")
        self.assertNotIn("Party", device.effect_list)
        await device.turn_on(effect="Lightning")
        self.assertEqual(self.written(client)[-1][1], 0x8B)
        await device.turn_on(effect="Party")
        self.assertEqual(device.effect, "Lightning")

    async def test_other_lights_are_turned_off_with_brightness_zero(self):
        device, client = self.make_device("NEEWER-RGB660")
        self.assertTrue(await device.turn_off())
        (data,) = self.written(client)
        self.assertEqual(data[1:4], bytes([0x87, 2, 0]))


if __name__ == "__main__":
    unittest.main()
