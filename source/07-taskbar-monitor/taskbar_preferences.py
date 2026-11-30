"""Persist user-selected taskbar position, typography and visible metrics."""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import re
import tempfile


METRICS = {
    'cpu_load': 'CPU 占用', 'cpu_frequency': 'CPU 频率', 'memory': '内存用量',
    'cpu_temperature': 'CPU 温度', 'gpu_load': 'GPU 占用',
    'gpu_temperature': 'GPU 温度', 'vram': '显存用量',
}
DEFAULTS = {
    'font_family': 'Microsoft YaHei UI', 'font_size': 11.0, 'bold': False,
    'system_colors': True, 'foreground': '#1C2A2B', 'background': '#F3F3F3',
    'layout': 'two_rows', 'metrics': list(METRICS), 'left_offsets': {}, 'auto_avoid': False,
    'weather_enabled': True, 'weather_city': '哈尔滨',
    'weather_latitude': 45.75, 'weather_longitude': 126.65,
}


def preferences_path():
    return Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'DeskBits/taskbar-monitor.json'


def validate_preferences(value):
    if not isinstance(value, dict):
        raise ValueError('设置格式无效。')
    result = copy.deepcopy(DEFAULTS)
    result.update({key: copy.deepcopy(value[key]) for key in DEFAULTS if key in value})
    family = result['font_family']
    if not isinstance(family, str) or not family.strip() or len(family) > 31 or any(ord(c) < 32 for c in family):
        raise ValueError('请选择有效的字体。')
    result['font_family'] = family.strip()
    size = result['font_size']
    if isinstance(size, bool) or not isinstance(size, (int, float)) or not math.isfinite(size) or not 6 <= size <= 36:
        raise ValueError('字号请输入 6 到 36 之间的数值。')
    for key in ('bold', 'system_colors', 'auto_avoid', 'weather_enabled'):
        if not isinstance(result[key], bool):
            raise ValueError('开关设置无效。')
    city = result['weather_city']
    if not isinstance(city, str) or not 1 <= len(city.strip()) <= 24 or any(ord(c) < 32 for c in city):
        raise ValueError('请选择有效的天气城市。')
    result['weather_city'] = city.strip()
    for key, bound in (('weather_latitude', 90), ('weather_longitude', 180)):
        coordinate = result[key]
        if isinstance(coordinate, bool) or not isinstance(coordinate, (int, float)) or not math.isfinite(coordinate) or not -bound <= coordinate <= bound:
            raise ValueError('天气城市坐标无效，请重新查找并选择城市。')
    for key in ('foreground', 'background'):
        if not isinstance(result[key], str) or not re.fullmatch(r'#[0-9a-fA-F]{6}', result[key]):
            raise ValueError('颜色请输入 #RRGGBB 格式，例如 #FFFFFF。')
        result[key] = result[key].upper()
    if result['layout'] not in ('one_row', 'two_rows'):
        raise ValueError('请选择单行或双行显示。')
    selected = result['metrics']
    if not isinstance(selected, list) or not selected or any(not isinstance(item, str) or item not in METRICS for item in selected):
        raise ValueError('请至少勾选一个显示项目。')
    result['metrics'] = [key for key in METRICS if key in selected]
    offsets = result['left_offsets']
    if not isinstance(offsets, dict) or any(
        not isinstance(key, str) or isinstance(offset, bool) or not isinstance(offset, int) or not 0 <= offset <= 20000
        for key, offset in offsets.items()
    ):
        raise ValueError('预留宽度请输入 0 到 20000 之间的整数像素。')
    return result


def load_preferences(path=None):
    path = Path(path) if path is not None else preferences_path()
    try:
        return validate_preferences(json.loads(path.read_text(encoding='utf-8')))
    except (OSError, ValueError, TypeError):
        return copy.deepcopy(DEFAULTS)


def save_preferences(value, path=None):
    result = validate_preferences(value)
    path = Path(path) if path is not None else preferences_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         prefix=path.name + '-', suffix='.tmp', delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return result


def effective_colors(settings, light):
    if settings['system_colors']:
        return ('#1C2A2B', '#F3F3F3') if light else ('#F0F3F3', '#1F1F1F')
    return settings['foreground'], settings['background']


def left_offset(settings, device, dpi):
    return settings['left_offsets'].get(device, round(160 * dpi / 96))


def fixed_taskbar_position(bounds, width, offset):
    total = bounds[2] - bounds[0]
    x = min(offset, max(0, total - 8))
    width = min(width, max(1, total - x - 8))
    return x, 2, width, bounds[3] - bounds[1] - 4
