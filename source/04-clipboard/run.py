from pathlib import Path
import sys, json, os
MODE = "clipboard"
NAMES = {'局域网共享':'share','剪贴板历史':'clipboard','PDF转换与翻译':'pdf','任务栏监控与天气':'monitor','tool-runtime':'share'}
def main():
    mode = NAMES.get(Path(sys.executable).stem, MODE) if getattr(sys,'frozen',False) else MODE
    if '--inspect' in sys.argv:
        output=Path(sys.argv[sys.argv.index('--inspect')+1])
        import share_server, clipboard_history, pdf_tool, taskbar_status
        output.write_text(json.dumps({'status':'passed','tool':mode,'frozen':bool(getattr(sys,'frozen',False))}),encoding='utf-8')
        return
    if mode=='monitor':
        from taskbar_status import run_background_monitor
        run_background_monitor(show_settings='--taskbar-only' not in sys.argv)
        return
    import tkinter as tk
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    from app import ShareApp
    root=tk.Tk()
    ShareApp(root,enable_clipboard=mode=='clipboard',enable_metrics=False,mode=mode)
    root.title({'share':'局域网共享','clipboard':'剪贴板历史','pdf':'PDF转换与翻译'}[mode]+' · DeskBits')
    root.mainloop()
if __name__=='__main__':main()
