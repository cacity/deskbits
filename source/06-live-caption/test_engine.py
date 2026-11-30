import threading
import time
import unittest
from unittest.mock import patch
import numpy as np
from engine import AudioChunk, Segmenter, resample, trim_overlap
from caption import Pipeline


class AudioChecks(unittest.TestCase):
    def test_silence_is_not_sent_to_asr(self):
        segmenter = Segmenter(16000)
        for _ in range(200):
            chunk, _ = segmenter.feed(np.zeros(1600, dtype=np.float32))
            self.assertIsNone(chunk)

    def test_continuous_speech_has_bounded_chunks_and_overlap(self):
        segmenter = Segmenter(16000)
        chunks = []
        for _ in range(130):
            chunk, _ = segmenter.feed(np.full(1600, 0.1, dtype=np.float32))
            if chunk:
                chunks.append(chunk)
        self.assertGreaterEqual(len(chunks), 2)
        self.assertTrue(all(len(c.audio) <= 16000 * 6.2 for c in chunks))
        self.assertEqual(chunks[0].overlap, 0)
        self.assertAlmostEqual(chunks[1].overlap, 0.4)

    def test_pause_flushes_a_short_phrase(self):
        segmenter = Segmenter(16000)
        chunks = []
        for _ in range(12):
            chunk, _ = segmenter.feed(np.full(1600, 0.1, dtype=np.float32))
            if chunk: chunks.append(chunk)
        for _ in range(8):
            chunk, _ = segmenter.feed(np.zeros(1600, dtype=np.float32))
            if chunk: chunks.append(chunk)
        self.assertEqual(len(chunks), 1)
        self.assertLess(len(chunks[0].audio), 16000 * 2)

    def test_resampling_does_not_change_duration(self):
        audio = np.sin(np.arange(48000) * 2 * np.pi * 440 / 48000).astype(np.float32)
        result = resample(AudioChunk(audio, 48000, time.monotonic()))
        self.assertEqual(len(result), 16000)
        self.assertTrue(np.isfinite(result).all())

    def test_overlap_keeps_new_words(self):
        self.assertEqual(trim_overlap('This is a scientific model.', 'scientific model. It predicts earthquakes.'), 'It predicts earthquakes.')
        self.assertEqual(trim_overlap('the data', 'the data'), '')
        self.assertEqual(trim_overlap('results are clear', 'We need more data.'), 'We need more data.')

    def test_pause_invalidates_and_discards_pending_audio(self):
        class Bridge:
            pass
        with patch.object(threading.Thread, 'start'):
            pipeline = Pipeline(Bridge())
        pipeline.active = True
        pipeline.session = 10
        chunk = AudioChunk(np.zeros(100), 16000, time.monotonic())
        pipeline.submit(10, chunk)
        pipeline.stop()
        self.assertFalse(pipeline.active)
        self.assertTrue(pipeline.capture_stop.is_set())
        self.assertTrue(pipeline.pending.empty())
        pipeline.submit(10, chunk)
        self.assertTrue(pipeline.pending.empty())

    def test_slow_inference_drops_oldest_instead_of_growing_queue(self):
        class Emitter:
            def emit(self, *args): pass
        class Bridge:
            behind = Emitter()
        with patch.object(threading.Thread, 'start'):
            pipeline = Pipeline(Bridge())
        pipeline.active = True
        for n in range(20):
            pipeline.submit(0, AudioChunk(np.zeros(100), 16000, n))
        self.assertEqual(pipeline.pending.qsize(), 2)
        self.assertEqual(pipeline.dropped, 18)
        self.assertEqual(pipeline.pending.get_nowait()[1].captured_at, 18)


    def test_pause_before_translation_does_not_send_text_to_backend(self):
        class Emitter:
            def __init__(self, callback=None): self.callback = callback
            def emit(self, *args):
                if self.callback: self.callback()
        class Bridge:
            ready, error = Emitter(), Emitter()
            recognized, translated = Emitter(), Emitter()
        with patch.object(threading.Thread, 'start'):
            pipeline = Pipeline(Bridge())
        pipeline.active, pipeline.session = True, 1
        pipeline.pending.put((1, AudioChunk(np.zeros(100), 16000, time.monotonic())))
        def pause():
            pipeline.stop()
            pipeline.shutdown.set()
        pipeline.bridge.recognized = Emitter(pause)
        with patch('caption.OfflineEngine') as engine, patch('caption.TranslationRouter') as router:
            engine.return_value.recognize.return_value = 'fixture text'
            pipeline.run()
            router.return_value.translate.assert_not_called()

    def test_pause_discards_inflight_remote_result(self):
        class Emitter:
            def emit(self, *args): pass
        class Bridge:
            ready, error, recognized, translated = Emitter(), Emitter(), Emitter(), Emitter()
        with patch.object(threading.Thread, 'start'):
            pipeline = Pipeline(Bridge())
        pipeline.active, pipeline.session = True, 1
        pipeline.pending.put((1, AudioChunk(np.zeros(100), 16000, time.monotonic())))
        delivered = []
        pipeline.bridge.translated = type('Sink', (), {'emit': lambda self, *args: delivered.append(args)})()
        def in_flight(text):
            pipeline.stop()
            pipeline.shutdown.set()
            return '过期结果'
        with patch('caption.OfflineEngine') as engine, patch('caption.TranslationRouter') as router:
            engine.return_value.recognize.return_value = 'fixture text'
            router.return_value.translate.side_effect = in_flight
            pipeline.run()
        self.assertEqual(delivered, [])

    def test_study_worker_updates_and_limits_context_and_resets_after_toggle(self):
        from unittest.mock import Mock
        bridge = Mock()
        with patch.object(threading.Thread, 'start'):
            pipeline = Pipeline(bridge)
        pipeline.active, pipeline.session, pipeline.study_state = True, 1, (True, 1)
        contexts = []
        count = 0

        def enqueue():
            pipeline.pending.put_nowait((1, AudioChunk(np.zeros(100), 16000, time.monotonic())))

        def translate(text, context):
            contexts.append(context)
            return f'译文 {text}', {1: '修订译文'} if len(contexts) == 2 else {}

        def delivered(*args):
            nonlocal count
            count += 1
            if count == 6:
                pipeline.study_state = (True, 3)
            if count == 7:
                pipeline.shutdown.set()
            else:
                enqueue()

        bridge.study_translated.emit.side_effect = delivered
        enqueue()
        with patch('caption.OfflineEngine') as engine, patch('caption.TranslationRouter') as router:
            engine.return_value.recognize.side_effect = [str(i) for i in range(1, 8)]
            router.return_value.translate_study.side_effect = translate
            pipeline.run()
        self.assertEqual([len(context) for context in contexts], [0, 1, 2, 3, 4, 4, 0])
        self.assertEqual(contexts[2][0], (1, '1', '修订译文'))
        self.assertEqual([entry[0] for entry in contexts[5]], [2, 3, 4, 5])


if __name__ == '__main__':
    unittest.main(verbosity=2)
