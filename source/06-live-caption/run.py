import sys,json
from pathlib import Path
if '--self-test' in sys.argv:
    import os
    os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
    from PySide6.QtWidgets import QApplication, QWidget, QLabel
    app=QApplication([])
    window=QWidget();label=QLabel('离线字幕界面检查',window)
    window.resize(400,100);window.show();app.processEvents()
    assert window.isVisible() and label.text()
    window.close();app.quit()
    import numpy as np
    from engine import OfflineEngine
    engine=OfflineEngine()
    engine.load_local_translator()
    translated=engine.translate('Hello, this is an offline translation test.')
    assert any('\u4e00'<=c<='\u9fff' for c in translated),translated
    engine.recognize(np.zeros(16000,dtype=np.float32))
    Path(sys.argv[sys.argv.index('--self-test')+1]).write_text(json.dumps({'status':'passed','gui_runtime_loaded':True,'models_loaded':True,'offline_translation':True,'recognizer_silence_processed':True}),encoding='utf-8')
else:
    from caption import main
    sys.exit(main())
