"""Small settings window for the independently running taskbar monitor."""
from __future__ import annotations

import copy
import queue
import threading
import tkinter as tk
from tkinter import colorchooser, font as tkfont, messagebox, ttk

from taskbar_preferences import METRICS, effective_colors, left_offset, validate_preferences


class TaskbarSettingsWindow:
    def __init__(self, root, preferences, displays, apply_callback, snapshot, taskbar=None):
        self.closed = False
        self.preferences = copy.deepcopy(preferences)
        self.displays = displays
        self.apply_callback = apply_callback
        self.snapshot = snapshot
        self.target = next((item for item in displays if item['host'] == taskbar), displays[0] if displays else None)
        self.window = tk.Toplevel(root)
        self.window.title('任务栏监控设置')
        self.window.attributes('-topmost', True)
        self.window.protocol('WM_DELETE_WINDOW', self.close)
        frame = ttk.Frame(self.window, padding=14)
        frame.pack(fill='both', expand=True)
        frame.columnconfigure(0, weight=1)
        notebook = ttk.Notebook(frame)
        self.notebook = notebook
        notebook.grid(row=0, column=0, sticky='nsew')
        appearance = ttk.Frame(notebook, padding=14)
        items = ttk.Frame(notebook, padding=18)
        notebook.add(appearance, text='位置与外观')
        notebook.add(items, text='显示项目')
        self.weather_tab = ttk.Frame(notebook, padding=18)
        notebook.add(self.weather_tab, text='天气')
        appearance.columnconfigure(1, weight=1)

        ttk.Label(appearance, text='左侧预留宽度（像素）').grid(row=0, column=0, columnspan=4, sticky='w', pady=(0, 8))
        self.offset_vars = {}
        row = 1
        for display in displays:
            value = left_offset(preferences, display['device'], display['dpi'])
            variable = tk.StringVar(value=str(value))
            self.offset_vars[display['device']] = variable
            ttk.Label(appearance, text=display['label']).grid(row=row, column=0, columnspan=2, sticky='w', padx=(0, 18))
            ttk.Spinbox(appearance, from_=0, to=display['width'] - 1, increment=10,
                        textvariable=variable, width=8).grid(row=row, column=2, sticky='w', pady=3)
            ttk.Label(appearance, text='px').grid(row=row, column=3, sticky='w', padx=(5, 0))
            row += 1
        self.auto_avoid = tk.BooleanVar(value=preferences['auto_avoid'])
        ttk.Checkbutton(appearance, text='自动避让（位置可能变化）', variable=self.auto_avoid).grid(
            row=row, column=0, columnspan=4, sticky='w', pady=(6, 10)
        )
        row += 1
        ttk.Separator(appearance).grid(row=row, column=0, columnspan=4, sticky='ew', pady=(0, 12))
        row += 1

        families = sorted({name for name in tkfont.families(root) if not name.startswith('@') and len(name) <= 31}, key=str.casefold)
        if preferences['font_family'] not in families:
            families.insert(0, preferences['font_family'])
        self.family = tk.StringVar(value=preferences['font_family'])
        self.size = tk.StringVar(value=f"{preferences['font_size']:g}")
        self.bold = tk.BooleanVar(value=preferences['bold'])
        font_row = ttk.Frame(appearance)
        font_row.grid(row=row, column=0, columnspan=4, sticky='ew')
        ttk.Label(font_row, text='字体').pack(side='left')
        ttk.Combobox(font_row, textvariable=self.family, values=families, width=24, state='readonly').pack(side='left', padx=(8, 14))
        ttk.Label(font_row, text='字号').pack(side='left')
        ttk.Spinbox(font_row, from_=6, to=36, increment=.5, textvariable=self.size, width=5).pack(side='left', padx=(6, 10))
        ttk.Checkbutton(font_row, text='加粗', variable=self.bold).pack(side='left')
        row += 1
        ttk.Label(appearance, text='字号较大时按任务栏高度缩小；单行可使用更大的字号。').grid(
            row=row, column=0, columnspan=4, sticky='w', pady=(6, 8)
        )
        row += 1

        self.system_colors = tk.BooleanVar(value=preferences['system_colors'])
        self.foreground = tk.StringVar(value=preferences['foreground'])
        self.background = tk.StringVar(value=preferences['background'])
        ttk.Checkbutton(appearance, text='跟随系统配色', variable=self.system_colors).grid(
            row=row, column=0, columnspan=4, sticky='w', pady=(0, 6)
        )
        row += 1
        self.color_controls = []
        for label, variable in (('文字颜色', self.foreground), ('背景颜色', self.background)):
            ttk.Label(appearance, text=label).grid(row=row, column=0, sticky='w')
            entry = ttk.Entry(appearance, textvariable=variable, width=12)
            entry.grid(row=row, column=1, sticky='w', pady=3)
            button = ttk.Button(appearance, text='选择颜色', command=lambda value=variable: self.pick_color(value))
            button.grid(row=row, column=2, columnspan=2, sticky='w')
            self.color_controls.extend((entry, button))
            row += 1
        self.layout = tk.StringVar(value='双行' if preferences['layout'] == 'two_rows' else '单行')
        ttk.Label(appearance, text='排列').grid(row=row, column=0, sticky='w', pady=(8, 0))
        ttk.Combobox(appearance, textvariable=self.layout, values=['双行', '单行'], state='readonly', width=10).grid(
            row=row, column=1, sticky='w', pady=(8, 0)
        )

        self.metric_vars = {}
        for index, (key, label) in enumerate(METRICS.items()):
            variable = tk.BooleanVar(value=key in preferences['metrics'])
            self.metric_vars[key] = variable
            ttk.Checkbutton(items, text=label, variable=variable).grid(
                row=index // 2, column=index % 2, sticky='w', padx=(0, 45), pady=10
            )

        weather = self.weather_tab
        weather.columnconfigure(0, weight=1)
        self.weather_enabled = tk.BooleanVar(value=preferences['weather_enabled'])
        ttk.Checkbutton(weather, text='在任务栏显示天气', variable=self.weather_enabled).grid(row=0, column=0, sticky='w', pady=(0, 16))
        self.weather_location = {key: preferences[key] for key in ('weather_city', 'weather_latitude', 'weather_longitude')}
        self.city_query = tk.StringVar(value=preferences['weather_city'])
        search_row = ttk.Frame(weather)
        search_row.grid(row=1, column=0, sticky='ew')
        search_row.columnconfigure(0, weight=1)
        ttk.Entry(search_row, textvariable=self.city_query, width=25).grid(row=0, column=0, sticky='ew', padx=(0, 10))
        self.city_search_button = ttk.Button(search_row, text='查找城市', command=self.search_city)
        self.city_search_button.grid(row=0, column=1)
        self.city_choice = ttk.Combobox(weather, state='readonly', width=40,
                                        values=[preferences['weather_city'] + '（当前城市）'])
        self.city_choice.current(0)
        self.city_choice.grid(row=2, column=0, sticky='ew', pady=(12, 8))
        self.city_choice.bind('<<ComboboxSelected>>', lambda _: self.choose_city())
        self.city_results = []
        self.city_events = queue.Queue()
        self.city_after = None
        self.city_note = tk.StringVar(value='当前城市：' + preferences['weather_city'])
        ttk.Label(weather, textvariable=self.city_note, wraplength=460).grid(row=3, column=0, sticky='w', pady=(0, 18))
        ttk.Label(weather, text='显示城市、天气状况和气温；每15分钟自动更新。\n网络暂不可用时保留最近有效值，超过2小时显示“--”。',
                  wraplength=460).grid(row=4, column=0, sticky='w', pady=(0, 14))
        ttk.Label(weather, text='天气：Open-Meteo（模型估算）\n城市检索：GeoNames / Open-Meteo\n按所选城市查询，不自动定位。',
                  wraplength=460).grid(row=5, column=0, sticky='w')

        ttk.Label(frame, text='预览').grid(row=1, column=0, sticky='w', pady=(12, 5))
        preview_height = max(24, self.target['taskbar_height'] - 4) if self.target else 80
        self.preview = tk.Canvas(frame, height=preview_height, highlightthickness=1, highlightbackground='#B8BFC0')
        self.preview.grid(row=2, column=0, sticky='ew')
        scroll = ttk.Scrollbar(frame, orient='horizontal', command=self.preview.xview)
        scroll.grid(row=3, column=0, sticky='ew')
        self.preview.configure(xscrollcommand=scroll.set)
        self.feedback = tk.StringVar()
        self.feedback_label = ttk.Label(frame, textvariable=self.feedback, foreground='#A33B2C')
        self.feedback_label.grid(row=4, column=0, sticky='w', pady=(6, 0))
        buttons = ttk.Frame(frame)
        buttons.grid(row=5, column=0, sticky='e', pady=(10, 0))
        self.apply_button = ttk.Button(buttons, text='应用', command=self.apply)
        self.apply_button.pack(side='left', padx=5)
        self.save_button = ttk.Button(buttons, text='确定', command=self.accept)
        self.save_button.pack(side='left', padx=5)
        ttk.Button(buttons, text='取消', command=self.close).pack(side='left', padx=5)

        variables = [self.family, self.size, self.bold, self.system_colors, self.foreground,
                     self.background, self.layout, self.auto_avoid, self.weather_enabled,
                     *self.offset_vars.values(), *self.metric_vars.values()]
        for variable in variables:
            variable.trace_add('write', lambda *_: self.refresh_preview())
        self.preview.bind('<Configure>', lambda _: self.refresh_preview())
        self.window.bind('<Escape>', lambda _: self.close())
        self.refresh_preview()
        self.position_window(taskbar)

    def form_value(self):
        value = copy.deepcopy(self.preferences)
        try:
            value['font_size'] = float(self.size.get())
            for device, variable in self.offset_vars.items():
                value['left_offsets'][device] = int(variable.get())
        except ValueError as error:
            raise ValueError('预留宽度请输入整数，字号请输入数值。') from error
        value.update(font_family=self.family.get(), bold=self.bold.get(), system_colors=self.system_colors.get(),
                     foreground=self.foreground.get().strip(), background=self.background.get().strip(),
                     layout='two_rows' if self.layout.get() == '双行' else 'one_row', auto_avoid=self.auto_avoid.get(),
                     metrics=[key for key, variable in self.metric_vars.items() if variable.get()])
        value.update(self.weather_location, weather_enabled=self.weather_enabled.get())
        return validate_preferences(value)

    def search_city(self):
        name = self.city_query.get().strip()
        if not 2 <= len(name) <= 60:
            self.city_note.set('请输入至少两个字符的城市名称，例如“哈尔滨”或“Harbin”。')
            return
        self.city_search_button.configure(state='disabled')
        self.city_note.set('正在查找城市…')
        def worker():
            from taskbar_weather import search_cities
            try:
                self.city_events.put((search_cities(name), None))
            except (OSError, ValueError, TypeError, KeyError):
                self.city_events.put(([], '查找失败，请检查网络后重试。'))
        threading.Thread(target=worker, daemon=True).start()
        self.city_after = self.window.after(100, self.poll_city)

    def poll_city(self):
        if self.closed:
            return
        try:
            results, error = self.city_events.get_nowait()
        except queue.Empty:
            self.city_after = self.window.after(100, self.poll_city)
            return
        self.city_after = None
        self.city_search_button.configure(state='normal')
        self.city_results = results
        self.city_choice.configure(values=[item['label'] for item in results])
        self.city_choice.set('')
        self.city_note.set(error or ('请选择匹配的城市，再点击“应用”。' if results else '没有找到城市，可尝试英文名。'))

    def choose_city(self):
        index = self.city_choice.current()
        if 0 <= index < len(self.city_results):
            item = self.city_results[index]
            self.weather_location = {'weather_city': item['city'], 'weather_latitude': item['latitude'],
                                     'weather_longitude': item['longitude']}
            self.city_note.set('待应用城市：' + item['label'])
            self.refresh_preview()

    def pick_color(self, variable):
        _, value = colorchooser.askcolor(color=variable.get(), parent=self.window)
        if value:
            variable.set(value)

    def refresh_preview(self):
        if self.closed:
            return
        self.preview.delete('all')
        self.feedback_label.configure(foreground='#A33B2C')
        for control in self.color_controls:
            control.configure(state='disabled' if self.system_colors.get() else 'normal')
        try:
            value = self.form_value()
        except ValueError as error:
            self.feedback.set(str(error))
            self.apply_button.configure(state='disabled')
            self.save_button.configure(state='disabled')
            return
        from system_status import taskbar_lines
        from taskbar_status import light_taskbar
        foreground, background = effective_colors(value, light_taskbar())
        self.preview.configure(background=background)
        lines = taskbar_lines(self.snapshot, value)
        height = int(self.preview.cget('height'))
        pixels = round(value['font_size'] * self.window.winfo_fpixels('1i') / 72)
        self.preview_font = tkfont.Font(family=value['font_family'], size=-pixels,
                                       weight='bold' if value['bold'] else 'normal')
        while self.preview_font.metrics('linespace') > (height - 4) // len(lines) and pixels > 6:
            pixels -= 1
            self.preview_font.configure(size=-pixels)
        for index, line in enumerate(lines):
            y = height * (index + .5) / len(lines)
            self.preview.create_text(8, y, text=line, anchor='w', font=self.preview_font, fill=foreground)
        box = self.preview.bbox('all')
        if box:
            self.preview.configure(scrollregion=(0, 0, max(self.preview.winfo_width(), box[2] + 8), height))
        self.feedback.set('')
        self.apply_button.configure(state='normal')
        self.save_button.configure(state='normal')

    def apply(self):
        try:
            saved = self.apply_callback(self.form_value())
        except (ValueError, OSError) as error:
            messagebox.showerror('设置未保存', str(error), parent=self.window)
            return False
        self.preferences = copy.deepcopy(saved)
        self.feedback_label.configure(foreground='#25704D')
        self.feedback.set('已应用并保存。')
        return True

    def accept(self):
        if self.apply():
            self.close()

    def position_window(self, taskbar):
        import win32con
        import win32gui
        target = self.target
        self.window.update_idletasks()
        width = self.window.winfo_reqwidth() + 20
        height = self.window.winfo_reqheight() + 20
        self.window.geometry(f'{width}x{height}')
        self.window.minsize(self.window.winfo_reqwidth(), self.window.winfo_reqheight())
        if target:
            self.window.update_idletasks()
            hwnd = win32gui.GetAncestor(self.window.winfo_id(), win32con.GA_ROOT)
            rect = win32gui.GetWindowRect(hwnd)
            width, height = rect[2] - rect[0], rect[3] - rect[1]
            bounds = target['bounds']
            x = bounds[0] + max(0, (bounds[2] - bounds[0] - width) // 2)
            y = bounds[1] + max(0, (bounds[3] - bounds[1] - height) // 2)
            win32gui.SetWindowPos(hwnd, 0, x, y, 0, 0, win32con.SWP_NOSIZE | win32con.SWP_NOZORDER)
        self.window.lift()

    def close(self):
        if not self.closed:
            self.closed = True
            if self.city_after:
                self.window.after_cancel(self.city_after)
            self.window.destroy()
