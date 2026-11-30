"""Open-Meteo current conditions, fetched independently of hardware sampling."""
from __future__ import annotations

import copy
from http.client import HTTPException
import json
import math
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen

MAX_AGE = 2 * 3600
REFRESH_SECONDS = 15 * 60
RETRY_SECONDS = 60
CONDITIONS = {
    0: '晴', 1: '晴间多云', 2: '多云', 3: '阴', 45: '雾', 48: '冻雾',
    51: '小毛毛雨', 53: '毛毛雨', 55: '强毛毛雨', 56: '冻毛毛雨', 57: '冻毛毛雨',
    61: '小雨', 63: '中雨', 65: '大雨', 66: '冻雨', 67: '强冻雨',
    71: '小雪', 73: '中雪', 75: '大雪', 77: '雪粒',
    80: '小阵雨', 81: '阵雨', 82: '强阵雨', 85: '阵雪', 86: '强阵雪',
    95: '雷雨', 96: '雷暴冰雹', 99: '雷暴冰雹',
}


def read_json(url):
    request = Request(url, headers={'User-Agent': 'LightTools-Taskbar/0.10.0', 'Accept': 'application/json'})
    try:
        with urlopen(request, timeout=8) as response:
            payload = response.read(65537)
    except HTTPException as error:
        raise ValueError('天气服务连接中断。') from error
    if len(payload) > 65536:
        raise ValueError('天气服务返回的数据过大。')
    result = json.loads(payload)
    if not isinstance(result, dict) or result.get('error'):
        raise ValueError('天气服务返回了无效数据。')
    return result


def location_key(settings):
    return settings['weather_city'], settings['weather_latitude'], settings['weather_longitude']


def number(value, minimum, maximum):
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(value) and minimum <= value <= maximum)


def parse_weather(data, settings, now=None):
    now = time.time() if now is None else now
    current = data.get('current') or {}
    units = data.get('current_units') or {}
    if not isinstance(current, dict) or not isinstance(units, dict):
        raise ValueError('天气数据格式无效。')
    temperature, code, observed = (current.get(key) for key in ('temperature_2m', 'weather_code', 'time'))
    if not number(temperature, -100, 65) or not number(code, 0, 99) or int(code) != code:
        raise ValueError('天气温度或天气代码无效。')
    if units.get('temperature_2m') != '°C' or units.get('time') != 'unixtime':
        raise ValueError('天气数据单位无效。')
    if not number(observed, now - MAX_AGE, now + 15 * 60):
        raise ValueError('天气数据已过期或时间无效。')
    return {'location': location_key(settings), 'temperature': temperature, 'code': int(code),
            'observed': observed, 'state': 'ready'}


def fetch_weather(settings):
    parameters = {'latitude': settings['weather_latitude'], 'longitude': settings['weather_longitude'],
                  'current': 'temperature_2m,weather_code', 'temperature_unit': 'celsius',
                  'timeformat': 'unixtime', 'timezone': 'GMT'}
    return parse_weather(read_json('https://api.open-meteo.com/v1/forecast?' + urlencode(parameters)), settings)


def search_cities(name):
    name = name.strip()
    if not 2 <= len(name) <= 60:
        raise ValueError('请输入 2 到 60 个字符的城市名称。')
    data = read_json('https://geocoding-api.open-meteo.com/v1/search?' + urlencode(
        {'name': name, 'count': 10, 'language': 'zh', 'format': 'json'}))
    results = []
    candidates = data.get('results') or []
    if not isinstance(candidates, list):
        raise ValueError('城市搜索数据格式无效。')
    for item in candidates:
        if not isinstance(item, dict):
            continue
        latitude, longitude = item.get('latitude'), item.get('longitude')
        city = str(item.get('name') or '').strip()
        if not city or any(ord(c) < 32 for c in city) or not number(latitude, -90, 90) or not number(longitude, -180, 180):
            continue
        label = ' · '.join(str(item[key]) for key in ('name', 'admin1', 'country') if item.get(key))
        results.append({'city': city[:24], 'latitude': latitude, 'longitude': longitude,
                        'label': label + f' ({latitude:.2f}, {longitude:.2f})'})
    return results


def weather_text(snapshot, settings, now=None):
    city = settings['weather_city']
    if not snapshot or tuple(snapshot.get('location', ())) != location_key(settings):
        return city + ' 天气加载中'
    state = snapshot.get('state')
    now = time.time() if now is None else now
    if state == 'ready' and now - MAX_AGE <= snapshot.get('observed', 0) <= now + 900:
        return f"{city} {CONDITIONS.get(snapshot['code'], '天气未知')} {snapshot['temperature']:.1f}°C"
    if state == 'loading':
        return city + ' 天气加载中'
    return city + (' 天气--（过期）' if state == 'ready' else ' 天气--')


class WeatherService:
    def __init__(self, settings, fetcher=fetch_weather):
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.stopped = threading.Event()
        self.thread = None
        self.fetcher = fetcher
        self.settings = copy.deepcopy(settings)
        self.generation = 0
        self.value = {'location': location_key(settings), 'state': 'loading'}

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, daemon=True, name='TaskbarWeather')
            self.thread.start()

    def configure(self, settings):
        with self.lock:
            changed = (location_key(settings) != location_key(self.settings)
                       or settings['weather_enabled'] != self.settings['weather_enabled'])
            self.settings = copy.deepcopy(settings)
            if changed:
                self.generation += 1
                self.value = {'location': location_key(settings), 'state': 'loading'}
                self.wake.set()

    def snapshot(self):
        with self.lock:
            return copy.deepcopy(self.value)

    def run(self):
        while not self.stopped.is_set():
            with self.lock:
                self.wake.clear()
                settings, generation = copy.deepcopy(self.settings), self.generation
            delay = REFRESH_SECONDS
            if settings['weather_enabled']:
                try:
                    result = self.fetcher(settings)
                except (OSError, ValueError, TypeError, KeyError):
                    delay = RETRY_SECONDS
                    with self.lock:
                        if generation == self.generation and self.value.get('state') != 'ready':
                            self.value = {'location': location_key(settings), 'state': 'unavailable'}
                else:
                    with self.lock:
                        if generation == self.generation:
                            self.value = result
            self.wake.wait(delay)

    def close(self):
        self.stopped.set()
        self.wake.set()
