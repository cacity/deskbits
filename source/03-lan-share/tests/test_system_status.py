"""Check missing sensors, partial GPU support and CPU-frequency scaling."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from system_status import HardwareSampler, NvidiaGpu, WindowsCpuClock, cpu_temperature, status_lines


class SystemStatusTests(unittest.TestCase):
    def test_unavailable_metrics_show_dashes_and_zero_load_remains_zero(self):
        cpu, gpu = status_lines({})
        self.assertIn('CPU --', cpu)
        self.assertIn('CPU温度 --', gpu)
        cpu, gpu = status_lines({'cpu_load': 0, 'gpu': {'load': 0, 'temperature': 0}})
        self.assertIn('CPU 0.0%', cpu)
        self.assertIn('GPU 0%', gpu)
        self.assertIn('GPU温度 0°C', gpu)

    def test_cpu_package_temperature_takes_priority_over_other_devices(self):
        sensors = [
            {'identifier': '/nvidiagpu/0/temperature/0', 'name': 'GPU Core', 'value': 90},
            {'identifier': '/intelcpu/0/temperature/0', 'name': 'CPU Core #1', 'value': 70},
            {'identifier': '/intelcpu/0/temperature/1', 'name': 'CPU Package', 'value': 55},
        ]
        self.assertEqual(cpu_temperature(sensors), 55)

    def test_core_temperature_fallback_excludes_invalid_and_non_cpu_sensors(self):
        sensors = [
            {'parent': '/amdcpu/0', 'name': 'Core #1', 'value': 50},
            {'parent': '/amdcpu/0', 'name': 'Core #2', 'value': 57},
            {'parent': '/amdcpu/0', 'name': 'Unknown', 'value': 255},
            {'parent': '/mainboard/0', 'name': 'CPU', 'value': 95},
        ]
        self.assertEqual(cpu_temperature(sensors), 57)
        self.assertIsNone(cpu_temperature(sensors[2:]))

    def test_missing_gpu_and_clock_counter_keep_cpu_and_memory_available(self):
        sampler = HardwareSampler.__new__(HardwareSampler)
        sampler.clock = None
        sampler.temperature = None
        sampler.gpu = Mock(sample=Mock(return_value={}))
        with patch('system_status.psutil.cpu_percent', return_value=12), \
             patch('system_status.psutil.cpu_freq', return_value=SimpleNamespace(current=3700)), \
             patch('system_status.psutil.virtual_memory', return_value=SimpleNamespace(used=8 * 1024**3, total=32 * 1024**3)):
            snapshot = sampler.sample()
        cpu, gpu = status_lines(snapshot)
        self.assertIn('CPU 12.0%', cpu)
        self.assertIn('基频 3.70 GHz', cpu)
        self.assertIn('内存 8.0 / 32.0 GB', cpu)
        self.assertIn('GPU --', gpu)

    def test_partial_nvml_support_preserves_supported_fields(self):
        gpu = NvidiaGpu.__new__(NvidiaGpu)
        gpu.devices = [(object(), 'Synthetic GPU')]
        def utilization(_handle, pointer):
            pointer._obj.gpu = 25
            return 0
        gpu.library = Mock()
        gpu.library.nvmlDeviceGetUtilizationRates.side_effect = utilization
        gpu.library.nvmlDeviceGetTemperature.return_value = 3
        gpu.library.nvmlDeviceGetMemoryInfo.return_value = 3
        result = gpu.sample()
        self.assertEqual(result['load'], 25)
        self.assertIsNone(result['temperature'])
        self.assertIsNone(result['memory_used'])

    def test_cpu_frequency_estimate_preserves_turbo_above_one_hundred_percent(self):
        clock = WindowsCpuClock.__new__(WindowsCpuClock)
        clock.query = object()
        clock.counters = ['performance', 'frequency']
        clock.library = Mock()
        clock.library.PdhCollectQueryData.return_value = 0
        def formatted(counter, flags, _type, pointer):
            self.assertTrue(flags & 0x8000)
            pointer._obj.status = 0
            pointer._obj.number.decimal = 125 if counter == 'performance' else 3600
            return 0
        clock.library.PdhGetFormattedCounterValue.side_effect = formatted
        self.assertEqual(clock.sample(), 4500)
