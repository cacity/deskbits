"""Low-frequency, read-only hardware sampling for the Windows taskbar."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import queue
import threading
import time

import psutil


class CounterNumber(ctypes.Union):
    _fields_ = [('integer', ctypes.c_longlong), ('decimal', ctypes.c_double)]


class CounterValue(ctypes.Structure):
    _fields_ = [('status', wintypes.DWORD), ('number', CounterNumber)]


class WindowsCpuClock:
    """Estimate effective clock using Windows' frequency and performance counters."""
    def __init__(self):
        self.query = wintypes.HANDLE()
        self.counters = []
        self.library = ctypes.WinDLL('pdh.dll')
        signatures = {
            'PdhOpenQueryW': [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)],
            'PdhAddEnglishCounterW': [wintypes.HANDLE, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(wintypes.HANDLE)],
            'PdhCollectQueryData': [wintypes.HANDLE],
            'PdhGetFormattedCounterValue': [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(CounterValue)],
            'PdhCloseQuery': [wintypes.HANDLE],
        }
        for name, arguments in signatures.items():
            function = getattr(self.library, name)
            function.argtypes = arguments
            function.restype = wintypes.LONG
        try:
            if self.library.PdhOpenQueryW(None, 0, ctypes.byref(self.query)):
                raise OSError('CPU performance query unavailable')
            for name in ('% Processor Performance', 'Processor Frequency'):
                counter = wintypes.HANDLE()
                path = '\\Processor Information(_Total)\\' + name
                if self.library.PdhAddEnglishCounterW(self.query, path, 0, ctypes.byref(counter)):
                    raise OSError('CPU frequency counter unavailable')
                self.counters.append(counter)
            self.library.PdhCollectQueryData(self.query)
        except OSError:
            self.close()
            raise

    def sample(self):
        if self.library.PdhCollectQueryData(self.query):
            return None
        values = []
        for counter in self.counters:
            value = CounterValue()
            # NOCAP100 preserves turbo performance above the nominal clock.
            result = self.library.PdhGetFormattedCounterValue(counter, 0x200 | 0x8000, None, ctypes.byref(value))
            if result or value.status not in (0, 1):
                return None
            values.append(value.number.decimal)
        frequency = values[0] / 100 * values[1]
        return frequency if 0 < frequency < 15000 else None

    def close(self):
        if self.query:
            self.library.PdhCloseQuery(self.query)
            self.query = wintypes.HANDLE()


class GpuUtilization(ctypes.Structure):
    _fields_ = [('gpu', ctypes.c_uint), ('memory', ctypes.c_uint)]


class GpuMemory(ctypes.Structure):
    _fields_ = [('total', ctypes.c_ulonglong), ('free', ctypes.c_ulonglong), ('used', ctypes.c_ulonglong)]


class NvidiaGpu:
    """Use the installed driver's NVML library without running shell commands."""
    def __init__(self):
        self.library = None
        self.devices = []
        candidates = [
            Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/nvml.dll',
            Path(os.environ.get('ProgramFiles', 'C:/Program Files')) / 'NVIDIA Corporation/NVSMI/nvml.dll',
        ]
        for path in candidates:
            if not path.is_file():
                continue
            try:
                library = ctypes.CDLL(str(path))
                signatures = {
                    'nvmlInit_v2': [], 'nvmlShutdown': [],
                    'nvmlDeviceGetCount_v2': [ctypes.POINTER(ctypes.c_uint)],
                    'nvmlDeviceGetHandleByIndex_v2': [ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)],
                    'nvmlDeviceGetName': [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char), ctypes.c_uint],
                    'nvmlDeviceGetUtilizationRates': [ctypes.c_void_p, ctypes.POINTER(GpuUtilization)],
                    'nvmlDeviceGetTemperature': [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_uint)],
                    'nvmlDeviceGetMemoryInfo': [ctypes.c_void_p, ctypes.POINTER(GpuMemory)],
                }
                for name, arguments in signatures.items():
                    function = getattr(library, name)
                    function.argtypes = arguments
                    function.restype = ctypes.c_int
                if library.nvmlInit_v2():
                    continue
                self.library = library
                count = ctypes.c_uint()
                if not library.nvmlDeviceGetCount_v2(ctypes.byref(count)):
                    for index in range(count.value):
                        handle = ctypes.c_void_p()
                        if library.nvmlDeviceGetHandleByIndex_v2(index, ctypes.byref(handle)):
                            continue
                        name = ctypes.create_string_buffer(96)
                        library.nvmlDeviceGetName(handle, name, len(name))
                        self.devices.append((handle, name.value.decode('utf-8', errors='replace')))
                break
            except (OSError, AttributeError):
                continue

    def sample(self):
        samples = []
        for handle, name in self.devices:
            utilization = GpuUtilization()
            temperature = ctypes.c_uint()
            memory = GpuMemory()
            load_result = self.library.nvmlDeviceGetUtilizationRates(handle, ctypes.byref(utilization))
            temp_result = self.library.nvmlDeviceGetTemperature(handle, 0, ctypes.byref(temperature))
            memory_result = self.library.nvmlDeviceGetMemoryInfo(handle, ctypes.byref(memory))
            samples.append({
                'name': name,
                'load': None if load_result else utilization.gpu,
                'temperature': None if temp_result else temperature.value,
                'memory_used': None if memory_result else memory.used,
                'memory_total': None if memory_result else memory.total,
            })
        return max(samples, key=lambda sample: sample['load'] if sample['load'] is not None else -1, default={})

    def close(self):
        if self.library:
            self.library.nvmlShutdown()
            self.library = None
            self.devices = []


def cpu_temperature(sensors):
    """Accept CPU sensors only, preferring the package/control temperature."""
    values = []
    for sensor in sensors:
        identifier = (sensor.get('identifier', '') + ' ' + sensor.get('parent', '')).casefold()
        value = sensor.get('value')
        if not any(part in identifier for part in ('/intelcpu/', '/amdcpu/', '/cpu/')):
            continue
        if not isinstance(value, (int, float)) or not -20 <= value <= 150:
            continue
        name = sensor.get('name', '').casefold()
        package = any(part in name for part in ('package', 'tctl', 'tdie'))
        values.append((package, value))
    return max(values)[1] if values else None


class CpuTemperatureSource:
    """Read an existing Libre/OpenHardwareMonitor WMI provider when available."""
    def __init__(self):
        import pythoncom
        import win32com.client
        self.com = pythoncom
        self.client = win32com.client
        self.com.CoInitialize()
        self.services = None
        self.next_probe = 0

    def sample(self):
        if self.services is None and time.monotonic() >= self.next_probe:
            self.next_probe = time.monotonic() + 30
            for namespace in ('LibreHardwareMonitor', 'OpenHardwareMonitor'):
                try:
                    self.services = self.client.GetObject('winmgmts:!\\\\.\\root\\' + namespace)
                    break
                except self.com.com_error:
                    pass
        if self.services is None:
            return None
        try:
            sensors = self.services.ExecQuery(
                "SELECT Name,Identifier,Parent,Value FROM Sensor WHERE SensorType='Temperature'", 'WQL', 48
            )
            records = [{name.casefold(): sensor.Properties_(name).Value for name in ('Name', 'Identifier', 'Parent', 'Value')}
                       for sensor in sensors]
            return cpu_temperature(records)
        except self.com.com_error:
            self.services = None
            return None

    def close(self):
        self.services = None
        self.com.CoUninitialize()


class HardwareSampler:
    def __init__(self):
        self.clock = None
        self.temperature = None
        if os.name == 'nt':
            try:
                self.clock = WindowsCpuClock()
            except OSError:
                pass
            try:
                self.temperature = CpuTemperatureSource()
            except (ImportError, OSError):
                pass
        self.gpu = NvidiaGpu()
        psutil.cpu_percent(interval=None)

    def sample(self):
        memory = psutil.virtual_memory()
        clock = self.clock.sample() if self.clock else None
        estimated = clock is not None
        if clock is None:
            nominal = psutil.cpu_freq()
            clock = nominal.current if nominal else None
        return {
            'cpu_load': psutil.cpu_percent(interval=None),
            'cpu_mhz': clock,
            'cpu_clock_estimated': estimated,
            'cpu_temperature': self.temperature.sample() if self.temperature else None,
            'memory_used': memory.used,
            'memory_total': memory.total,
            'gpu': self.gpu.sample(),
        }

    def close(self):
        self.gpu.close()
        if self.clock:
            self.clock.close()
        if self.temperature:
            self.temperature.close()


def metric(value, unit, digits=1):
    return '--' if value is None else f'{value:.{digits}f}{unit}'


def memory_text(used, total):
    if used is None or total is None:
        return '--'
    return f'{used / 1024 ** 3:.1f} / {total / 1024 ** 3:.1f} GB'


def status_lines(snapshot):
    gpu = snapshot.get('gpu', {})
    clock_label = '频率 ≈' if snapshot.get('cpu_clock_estimated') else '基频'
    clock = snapshot.get('cpu_mhz')
    cpu_line = (
        f"CPU {metric(snapshot.get('cpu_load'), '%')}    "
        f"{clock_label} {metric(clock / 1000 if clock is not None else None, ' GHz', 2)}    "
        f"内存 {memory_text(snapshot.get('memory_used'), snapshot.get('memory_total'))}"
    )
    gpu_line = (
        f"CPU温度 {metric(snapshot.get('cpu_temperature'), '°C')}    "
        f"GPU {metric(gpu.get('load'), '%', 0)}    "
        f"GPU温度 {metric(gpu.get('temperature'), '°C', 0)}    "
        f"显存 {memory_text(gpu.get('memory_used'), gpu.get('memory_total'))}"
    )
    return cpu_line, gpu_line


def taskbar_lines(snapshot, preferences=None):
    from taskbar_preferences import DEFAULTS
    settings = preferences or DEFAULTS
    selected = settings['metrics']
    gpu = snapshot.get('gpu', {})
    clock = snapshot.get('cpu_mhz')
    clock_label = 'CLK≈' if snapshot.get('cpu_clock_estimated') else '基频'
    memory = snapshot.get('memory_used')
    vram = gpu.get('memory_used')
    values = {
        'cpu_load': f"CPU {metric(snapshot.get('cpu_load'), '%')}",
        'cpu_frequency': f"{clock_label}{metric(clock / 1000 if clock is not None else None, 'GHz', 2)}",
        'memory': f"内存 {metric(memory / 1024 ** 3 if memory is not None else None, 'GB')}",
        'cpu_temperature': f"CPU {metric(snapshot.get('cpu_temperature'), '°C')}",
        'gpu_load': f"GPU {metric(gpu.get('load'), '%', 0)}",
        'gpu_temperature': f"GPU {metric(gpu.get('temperature'), '°C', 0)}",
        'vram': f"显存 {metric(vram / 1024 ** 3 if vram is not None else None, 'GB')}",
    }
    if 'gpu_load' in selected and 'gpu_temperature' in selected:
        values['gpu_load'] += ' / ' + metric(gpu.get('temperature'), '°C', 0)
    parts = [values[key] for key in selected
             if key != 'gpu_temperature' or 'gpu_load' not in selected]
    # Explicit preferences enable weather; legacy pure hardware formatting stays
    # unchanged for callers that do not provide monitor preferences.
    if preferences is not None and settings['weather_enabled']:
        from taskbar_weather import weather_text
        parts.append(weather_text(snapshot.get('weather'), settings))
    if settings['layout'] == 'one_row' or len(parts) < 2:
        return ('   '.join(parts),)
    middle = (len(parts) + 1) // 2
    return '   '.join(parts[:middle]), '   '.join(parts[middle:])


def taskbar_measurement_lines(preferences):
    return taskbar_lines({
        'cpu_load': 100.0, 'cpu_mhz': 9999, 'cpu_clock_estimated': True,
        'cpu_temperature': 150.0, 'memory_used': 99.9 * 1024 ** 3,
        'gpu': {'load': 100, 'temperature': 150, 'memory_used': 99.9 * 1024 ** 3},
        'weather': {'location': (preferences['weather_city'], preferences['weather_latitude'], preferences['weather_longitude']),
                    'state': 'ready', 'temperature': -99.9, 'code': 96, 'observed': time.time()},
    }, preferences)


class HardwareStatus:
    def __init__(self, root, on_open=None, on_exit=None, settings_path=None):
        self.root = root
        self.stopped = threading.Event()
        self.events = queue.Queue(maxsize=1)
        from taskbar_status import TaskbarStatusView
        from taskbar_preferences import load_preferences, preferences_path
        self.settings_path = settings_path or preferences_path()
        self.preferences = load_preferences(self.settings_path)
        from taskbar_weather import WeatherService
        self.weather = WeatherService(self.preferences)
        self.settings_window = None
        self.current_snapshot = {}
        self.on_open = on_open
        self.on_exit = on_exit
        self.view = TaskbarStatusView(root, on_open, on_exit, preferences=self.preferences, on_settings=self.open_settings)
        self.extra_views = {}
        self.next_views_probe = 0
        self.current_lines = taskbar_lines({}, self.preferences)
        self.thread = None
        self.after_id = None
        self.next_owner_probe = time.monotonic() + 2
        self.start_sampling()
        self.refresh_views()
        self.after_id = root.after(250, self.poll)

    def views(self):
        return [self.view, *self.extra_views.values()]

    def refresh_views(self):
        if not self.view.is_owner or time.monotonic() < self.next_views_probe:
            return
        from taskbar_status import TaskbarStatusView, secondary_taskbars
        self.next_views_probe = time.monotonic() + 1
        taskbars = set(secondary_taskbars())
        for handle in set(self.extra_views) - taskbars:
            self.extra_views.pop(handle).close()
        for handle in taskbars - set(self.extra_views):
            view = TaskbarStatusView(self.root, self.on_open, self.on_exit, taskbar=handle, claim_mutex=False,
                                     preferences=self.preferences, on_settings=self.open_settings)
            view.update(self.current_lines)
            self.extra_views[handle] = view

    def start_sampling(self):
        if self.view.is_owner and self.thread is None:
            self.weather.start()
            self.thread = threading.Thread(target=self.collect, daemon=True)
            self.thread.start()

    def collect(self):
        sampler = None
        try:
            sampler = HardwareSampler()
            self.stopped.wait(.4)
            while not self.stopped.is_set():
                try:
                    snapshot = sampler.sample()
                except (OSError, RuntimeError, psutil.Error):
                    snapshot = {}
                snapshot['weather'] = self.weather.snapshot()
                try:
                    self.events.get_nowait()
                except queue.Empty:
                    pass
                self.events.put_nowait(snapshot)
                self.stopped.wait(2)
        finally:
            if sampler:
                sampler.close()

    def poll(self):
        if not self.view.is_owner and time.monotonic() >= self.next_owner_probe:
            from taskbar_status import TaskbarStatusView
            self.view.close()
            self.view = TaskbarStatusView(self.root, self.on_open, self.on_exit,
                                          preferences=self.preferences, on_settings=self.open_settings)
            self.next_owner_probe = time.monotonic() + 2
            self.start_sampling()
        try:
            snapshot = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.current_snapshot = snapshot
            self.current_lines = taskbar_lines(snapshot, self.preferences)
            if self.settings_window and not self.settings_window.closed:
                self.settings_window.snapshot = snapshot
                self.settings_window.refresh_preview()
            for view in self.views():
                view.update(self.current_lines)
        self.refresh_views()
        for view in self.views():
            view.dispatch_actions()
            view.refresh_layout()
        self.after_id = self.root.after(250, self.poll)

    def close(self):
        self.stopped.set()
        self.weather.close()
        if self.after_id:
            self.root.after_cancel(self.after_id)
        for view in self.views():
            view.close()
        if self.settings_window and not self.settings_window.closed:
            self.settings_window.close()

    def display_options(self):
        from taskbar_status import display_info
        return [display_info(view.host) for view in self.views() if view.host]

    def apply_preferences(self, value):
        from taskbar_preferences import left_offset, save_preferences, validate_preferences
        from taskbar_status import display_info
        preferences = validate_preferences(value)
        if not preferences['auto_avoid']:
            for view in self.views():
                if not view.host or not view.hwnd:
                    continue
                display = display_info(view.host)
                width = view.preferred_width(preferences)
                offset = left_offset(preferences, display['device'], display['dpi'])
                if offset + width + 8 > display['width']:
                    raise ValueError(display['label'] + '的内容超出屏幕宽度，请减小预留宽度、字号或显示项目。')
        saved = save_preferences(preferences, self.settings_path)
        self.preferences = saved
        self.weather.configure(saved)
        self.current_lines = taskbar_lines(self.current_snapshot, saved)
        for view in self.views():
            view.set_preferences(saved)
            view.update(self.current_lines)
        return saved

    def open_settings(self, taskbar=None):
        from taskbar_settings import TaskbarSettingsWindow
        if self.settings_window and not self.settings_window.closed:
            self.settings_window.window.lift()
            return
        self.settings_window = TaskbarSettingsWindow(
            self.root, self.preferences, self.display_options(), self.apply_preferences,
            self.current_snapshot, taskbar,
        )
