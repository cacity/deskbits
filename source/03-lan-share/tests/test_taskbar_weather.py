"""Weather freshness, city changes, nonblocking sampling and migration."""
import copy
import io
import threading
import time
import unittest
from unittest.mock import patch

from taskbar_preferences import validate_preferences
from taskbar_weather import (MAX_AGE, REFRESH_SECONDS, RETRY_SECONDS, WeatherService,
                             parse_weather, search_cities, weather_text, read_json)
from system_status import taskbar_lines


def payload(now=100000, temperature=-12.3, code=71):
    return {'current_units': {'temperature_2m': '°C', 'time': 'unixtime'},
            'current': {'temperature_2m': temperature, 'weather_code': code, 'time': now}}


class TaskbarWeatherTests(unittest.TestCase):
    def setUp(self):
        self.settings = validate_preferences({})

    def test_old_preferences_keep_appearance_and_gain_harbin_weather(self):
        value = validate_preferences({'font_family': 'Consolas', 'font_size': 9.5, 'left_offsets': {'A': 180}})
        self.assertTrue(value['weather_enabled'])
        self.assertEqual(value['weather_city'], '哈尔滨')
        self.assertEqual(value['left_offsets'], {'A': 180})
        self.assertEqual(value['font_size'], 9.5)

    def test_weather_temperature_codes_and_utc_timestamp(self):
        value = parse_weather(payload(), self.settings, now=100000)
        self.assertEqual(weather_text(value, self.settings, now=100000), '哈尔滨 小雪 -12.3°C')
        self.assertEqual(parse_weather(payload(temperature=0, code=0), self.settings, now=100000)['temperature'], 0)
        self.assertIn('晴', weather_text(parse_weather(payload(code=0), self.settings, now=100000), self.settings, now=100000))

    def test_wrong_units_stale_future_or_invalid_values_are_rejected(self):
        variants = []
        for temperature in (None, True, float('nan'), 99):
            variants.append(payload(temperature=temperature))
        for code in (None, True, -1, 0.5, 100):
            variants.append(payload(code=code))
        variants += [payload(100000-MAX_AGE-1), payload(101000), {'current': 'bad'}]
        wrong = payload()
        wrong['current_units']['temperature_2m'] = '°F'
        variants.append(wrong)
        for value in variants:
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_weather(value, self.settings, now=100000)

    def test_old_city_value_is_never_shown_for_new_city(self):
        value = parse_weather(payload(), self.settings, now=100000)
        settings = validate_preferences({'weather_city': '北京', 'weather_latitude': 39.9})
        result = weather_text(value, settings, now=100000)
        self.assertIn('北京', result)
        self.assertNotIn('-12.3', result)

    def test_age_out_hides_old_temperature_and_unknown_codes_are_explicit(self):
        value = parse_weather(payload(code=10), self.settings, now=100000)
        self.assertIn('天气未知', weather_text(value, self.settings, now=100000))
        self.assertNotIn('-12.3', weather_text(value, self.settings, now=100000 + MAX_AGE + 1))
        self.assertIn('过期', weather_text(value, self.settings, now=100000 + MAX_AGE + 1))

    def test_weather_toggle_does_not_remove_hardware_or_affect_row_count(self):
        snapshot = {'weather': parse_weather(payload(time.time()), self.settings)}
        enabled = taskbar_lines(snapshot, self.settings)
        self.assertEqual(len(enabled), 2)
        self.assertIn('哈尔滨', ' '.join(enabled))
        self.settings['weather_enabled'] = False
        disabled = taskbar_lines(snapshot, self.settings)
        self.assertNotIn('哈尔滨', ' '.join(disabled))
        self.assertIn('CPU', ' '.join(disabled))

    def test_city_search_filters_invalid_coordinates_and_returns_unambiguous_labels(self):
        data = {'results': [{'name': '哈尔滨', 'latitude': 45.75, 'longitude': 126.65, 'country': '中国'},
                            {'name': '坏数据', 'latitude': None, 'longitude': 10}, 'not a location']}
        with patch('taskbar_weather.read_json', return_value=data):
            result = search_cities('哈尔滨')
        self.assertEqual(len(result), 1)
        self.assertIn('中国', result[0]['label'])
        self.assertEqual(result[0]['latitude'], 45.75)
        with self.assertRaises(ValueError):
            search_cities('a')

    def test_weather_settings_reject_invalid_city_or_coordinates(self):
        for setting in ({'weather_city': ''}, {'weather_city': 'a\nb'}, {'weather_latitude': 91},
                        {'weather_longitude': float('nan')}, {'weather_latitude': True}, {'weather_enabled': 1}):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                validate_preferences(setting)

    def test_response_body_limit_and_invalid_json_object(self):
        for body in (b'x' * 65537, b'[]', b'{"error":true}'):
            with patch('taskbar_weather.urlopen', return_value=io.BytesIO(body)), self.assertRaises(ValueError):
                read_json('https://api.open-meteo.com/v1/forecast')

    def test_disabled_weather_never_starts_network_request(self):
        called = threading.Event()
        settings = validate_preferences({'weather_enabled': False})
        service = WeatherService(settings, lambda _: called.set())
        service.start()
        try:
            self.assertFalse(called.wait(.08))
        finally:
            service.close()
            service.thread.join(timeout=1)
        self.assertFalse(service.thread.is_alive())

    def test_city_switch_discards_slow_old_response_and_fetches_new_location(self):
        entered, release = threading.Event(), threading.Event()
        def fetch(settings):
            if settings['weather_city'] == '哈尔滨':
                entered.set()
                release.wait(1)
            return parse_weather(payload(time.time()), settings)
        service = WeatherService(self.settings, fetch)
        service.start()
        try:
            self.assertTrue(entered.wait(1))
            changed = validate_preferences({'weather_city': '北京', 'weather_latitude': 39.9})
            service.configure(changed)
            self.assertNotIn('哈尔滨', weather_text(service.snapshot(), changed))
            release.set()
            deadline = time.monotonic() + 1
            while service.snapshot()['state'] != 'ready' and time.monotonic() < deadline:
                time.sleep(.01)
            self.assertEqual(service.snapshot()['location'][0], '北京')
            self.assertEqual(service.snapshot()['state'], 'ready')
        finally:
            release.set()
            service.close()
            service.thread.join(timeout=1)

    def test_refresh_uses_fifteen_minutes_and_failure_retains_good_value(self):
        self.assertEqual(REFRESH_SECONDS, 900)
        self.assertEqual(RETRY_SECONDS, 60)
        called = threading.Event()
        def fail(_):
            called.set()
            raise OSError('offline')
        service = WeatherService(self.settings, fail)
        service.value = parse_weather(payload(time.time()), self.settings)
        service.start()
        try:
            self.assertTrue(called.wait(1))
            self.assertIn('-12.3', weather_text(service.snapshot(), self.settings))
        finally:
            service.close()
            service.thread.join(timeout=1)


if __name__ == '__main__':
    unittest.main()
