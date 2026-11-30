"""Desktop PDF workflow that calls the local API directly."""
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import urllib.request
import urllib.error
import webbrowser
import tkinter as tk
from tkinter import ttk,filedialog,messagebox


PROVIDERS={'magpie':'Magpie / WorkBuddy 国际版','google_free_gtx':'Google 翻译'}


def error_text(value):
    translations={
        'Provider omitted or altered original numbers; result not promoted':'译文中的数字与原稿不一致，已停止保存该译文；可从缓存重试。',
        'Provider returned HTTP 429':'翻译接口限流，请稍后重试，已完成的原稿和翻译缓存仍保留。',
        'Provider connection or response failed':'翻译服务连接超时或返回异常，可从缓存重试。',
        'Provider changed protected document placeholders; retry the task':'翻译服务改动了受保护的数字或格式标记，已停止保存该译文，可重试。'}
    return translations.get(value,value)


def job_progress_text(job):
    labels={'queued':'排队中','parsing':'MinerU 解析','translating':'翻译','polishing':'润色','completed':'完成','interrupted':'已中断'}
    stage=labels.get(job.get('stage'),job.get('stage',''))
    status=job.get('status')
    if status=='failed':return f"处理失败 · {stage}（停在 {job.get('progress',0)}%）\n{error_text(job.get('error') or '处理未完成，可重试。')}"
    if status=='interrupted':return '任务已中断，可点击“继续 / 重试任务”从已有结果继续。'
    if status=='completed':return '处理完成 · 100%\n原稿、译文及图片保存在结果目录。'
    elapsed=max(0,int(time.time()-job.get('started_at',job.get('created',time.time()))))
    text=stage+(f" · 本阶段 {job.get('progress',0)}%" if job.get('stage') in ('translating','polishing') else '')
    text+=f' · 已用 {elapsed//60}分{elapsed%60}秒'
    if job.get('total'):text+=f" · {job.get('processed',0)}/{job['total']} 行"
    return text+'\n'+job.get('message','后台正在处理，请保持服务运行。')


class PdfPanel:
    def __init__(self,parent,root,app_dir):
        self.root,self.app_dir=root,Path(app_dir)
        self.folder_mode=False
        self.events=queue.Queue();self.closed=False;self.current_job=None
        self.history_window=None
        self.data=Path(os.environ.get('LOCALAPPDATA',str(Path.home())))/'DeskBits/pdf_service'
        try:self.preferences=json.loads((self.data/'desktop-options.json').read_text(encoding='utf-8'))
        except (OSError,ValueError):self.preferences={}
        frame=ttk.Frame(parent,padding=28);frame.pack(fill='both',expand=True)
        frame.columnconfigure(0,weight=1)
        ttk.Label(frame,text='PDF → Markdown → 翻译',style='Title.TLabel').grid(row=0,column=0,sticky='w')
        ttk.Label(frame,text='选择文件或文件夹，点击开始处理；程序自动启动本机转换服务。',style='Muted.TLabel').grid(row=1,column=0,sticky='w',pady=(4,20))
        self.status=tk.StringVar(value='转换服务将在开始处理时自动连接。')
        ttk.Label(frame,textvariable=self.status).grid(row=2,column=0,sticky='w')
        service_buttons=ttk.Frame(frame);service_buttons.grid(row=3,column=0,sticky='w',pady=10)
        ttk.Button(service_buttons,text='启动 / 检查服务',command=self.start).pack(side='left')
        ttk.Button(service_buttons,text='API 文档',command=lambda:webbrowser.open('http://127.0.0.1:18876/docs')).pack(side='left',padx=8)
        ttk.Label(frame,text='选择 PDF').grid(row=4,column=0,sticky='w',pady=(20,6))
        file_row=ttk.Frame(frame);file_row.grid(row=5,column=0,sticky='ew');file_row.columnconfigure(0,weight=1)
        self.path=tk.StringVar()
        ttk.Entry(file_row,textvariable=self.path).grid(row=0,column=0,sticky='ew',padx=(0,8))
        ttk.Button(file_row,text='选择文件',command=self.choose).grid(row=0,column=1)
        ttk.Button(file_row,text='选择文件夹',command=self.choose_folder).grid(row=0,column=2,padx=(8,0))
        options=ttk.Frame(frame);options.grid(row=6,column=0,sticky='w',pady=(18,8))
        self.translate=tk.BooleanVar(value=False);self.polish=tk.BooleanVar(value=False)
        ttk.Checkbutton(options,text='翻译',variable=self.translate).pack(side='left')
        ttk.Checkbutton(options,text='额外润色（可选）',variable=self.polish,command=lambda:self.translate.set(True) if self.polish.get() else None).pack(side='left',padx=20)
        self.recursive=tk.BooleanVar(value=False)
        ttk.Checkbutton(options,text='包含子文件夹',variable=self.recursive).pack(side='left')
        language=ttk.Frame(frame);language.grid(row=7,column=0,sticky='w')
        ttk.Label(language,text='目标语言').pack(side='left')
        self.target=tk.StringVar(value='zh-CN')
        ttk.Combobox(language,textvariable=self.target,values=['zh-CN','zh-TW','en','ja','ko'],width=10,state='readonly').pack(side='left',padx=10)
        self.key_status=tk.StringVar(value='DeepSeek：点击“启动 / 检查服务”查看配置')
        ttk.Label(language,textvariable=self.key_status,style='Muted.TLabel').pack(side='left',padx=10)
        provider_row=ttk.Frame(frame);provider_row.grid(row=8,column=0,sticky='ew',pady=(10,0))
        ttk.Label(provider_row,text='翻译接口').pack(side='left')
        self.provider=tk.StringVar(value=PROVIDERS.get(self.preferences.get('translation_provider','magpie'),PROVIDERS['magpie']))
        ttk.Combobox(provider_row,textvariable=self.provider,values=list(PROVIDERS.values()),width=22,state='readonly').pack(side='left',padx=8)
        ttk.Label(provider_row,text='国际版 DeepSeek 模型 ID').pack(side='left')
        self.magpie_model=tk.StringVar(value=self.preferences.get('magpie_model',''))
        self.model_picker=ttk.Combobox(provider_row,textvariable=self.magpie_model,width=30)
        self.model_picker.pack(side='left',padx=8,fill='x',expand=True)
        ttk.Label(frame,text='翻译/润色会发送正文至所选服务。Magpie 均使用所填模型；Google 模式的额外润色使用 DeepSeek 官方计费接口。',style='Muted.TLabel',wraplength=700).grid(row=9,column=0,sticky='w',pady=(10,12))
        buttons=ttk.Frame(frame);buttons.grid(row=10,column=0,sticky='w')
        self.convert_button=ttk.Button(buttons,text='开始处理',style='Primary.TButton',command=self.convert)
        self.convert_button.pack(side='left')
        self.retry_button=ttk.Button(buttons,text='继续 / 重试任务',command=self.resume)
        self.retry_button.pack(side='left',padx=(10,0))
        ttk.Button(buttons,text='打开结果目录',command=self.open_output).pack(side='left',padx=10)
        ttk.Button(buttons,text='翻译记录',command=self.open_history).pack(side='left')
        self.progress=tk.StringVar(value='输出保留：原始 Markdown、译文、润色稿以及图片资源。')
        ttk.Label(frame,textvariable=self.progress,wraplength=700).grid(row=11,column=0,sticky='w',pady=(14,6))
        ttk.Label(frame,text='处理顺序：MinerU 转 Markdown → 所选接口翻译 → 可选润色。失败后可继续，原稿与缓存保留。',style='Muted.TLabel',wraplength=700).grid(row=12,column=0,sticky='w',pady=6)
        self.output_dir=None
        self.after_id=root.after(300,self.poll)

    def request(self,path,payload=None,authorized=True):
        headers={}
        if authorized:
            token=(self.data/'api-token.txt').read_text(encoding='utf-8').strip()
            headers['Authorization']='Bearer '+token
        data=None
        if payload is not None:data=json.dumps(payload).encode();headers['Content-Type']='application/json'
        request=urllib.request.Request('http://127.0.0.1:18876'+path,data=data,headers=headers)
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request,timeout=10) as response:
            return json.load(response)

    def ensure_service(self):
        try:
            if self.request('/health',authorized=False).get('service')=='lighttools-pdf':return
        except (OSError,ValueError):pass
        service=self.app_dir/'pdf_service'
        executable=service/'.venv/Scripts/python.exe'
        if not executable.is_file():raise RuntimeError('请从本机安装目录运行；PDF 环境未安装。')
        self.data.mkdir(parents=True,exist_ok=True)
        with (self.data/'server-out.log').open('a',encoding='utf-8') as out,(self.data/'server-error.log').open('a',encoding='utf-8') as err:
            subprocess.Popen([str(executable),'-m','pdf_service.server'],cwd=self.app_dir,stdout=out,stderr=err,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        for _ in range(30):
            time.sleep(.5)
            try:
                if self.request('/health',authorized=False).get('service')=='lighttools-pdf':return
            except (OSError,ValueError):pass
        raise RuntimeError('PDF API 启动未完成，请查看本机服务日志。')

    def background(self,action):
        def run():
            try:action()
            except Exception as error:
                message=str(error) if isinstance(error,RuntimeError) else '连接或处理失败，请检查 API 服务和任务状态。'
                if isinstance(error,urllib.error.HTTPError):
                    try:
                        detail=json.load(error).get('detail')
                        if isinstance(detail,str):message='服务返回：'+detail
                    except (OSError,ValueError):pass
                self.events.put(('error',message))
        threading.Thread(target=run,daemon=True).start()

    def start(self):
        def action():
            self.ensure_service();self.events.put(('status','API 已就绪：http://127.0.0.1:18876'))
            self.events.put(('capabilities',self.request('/v1/capabilities')))
        self.background(action)

    def choose(self):
        path=filedialog.askopenfilename(title='选择 PDF',filetypes=[('PDF','*.pdf')])
        if path:self.path.set(path)

    def choose_folder(self):
        path=filedialog.askdirectory(title='选择包含 PDF 的文件夹')
        if path:self.path.set(path)

    def convert(self):
        selected=self.path.get().strip()
        if not selected:messagebox.showerror('请选择文件','请先选择一个 PDF 或包含 PDF 的文件夹。');return
        path=Path(selected).expanduser()
        if not path.is_dir() and (not path.is_file() or path.suffix.lower()!='.pdf'):
            messagebox.showerror('请选择文件','请先选择一个 PDF 或包含 PDF 的文件夹。');return
        self.folder_mode=path.is_dir()
        options={'path':str(path.resolve()),'translate':self.translate.get(),'polish':self.polish.get(),'target_language':self.target.get()}
        options.update(translation_provider=self.selected_provider(),magpie_model=self.magpie_model.get().strip())
        if (options['translate'] or options['polish']) and options['translation_provider']=='magpie' and (
            not options['magpie_model'].startswith('workbuddy-ai/') or 'deepseek' not in options['magpie_model'].lower()):
            messagebox.showerror('请选择模型','请填写 WorkBuddy 国际版 DeepSeek 的完整模型 ID：workbuddy-ai/…，不会自动改用其他模型。');return
        folder_mode=self.folder_mode
        if folder_mode:
            options['folder']=options.pop('path');options['recursive']=self.recursive.get()
        self.set_busy(True);self.progress.set('正在连接本机转换服务…')
        self.data.mkdir(parents=True,exist_ok=True)
        (self.data/'desktop-options.json').write_text(json.dumps({key:options[key] for key in ('translation_provider','magpie_model')},ensure_ascii=False),encoding='utf-8')
        def action():
            self.ensure_service()
            self.events.put(('status','本机转换服务已就绪，正在直接处理文档。'))
            capabilities=self.request('/v1/capabilities')
            if options['translation_provider']=='magpie' and (options['translate'] or options['polish']):self.require_magpie(capabilities)
            self.events.put(('capabilities',capabilities))
            job=self.request('/v1/batches/from-folder' if folder_mode else '/v1/jobs/from-path',options)
            self.monitor(job,folder_mode)
        self.background(action)

    def set_busy(self,busy):
        self.convert_button.configure(state='disabled' if busy else 'normal')
        self.retry_button.configure(state='disabled' if busy else 'normal')

    def selected_provider(self):
        return next((key for key,label in PROVIDERS.items() if label==self.provider.get()),self.provider.get())

    def require_magpie(self,capabilities):
        if 'magpie' not in capabilities.get('translation_providers',[]):
            raise RuntimeError('本机 API 版本过旧，请重启转换服务后再使用 Magpie；不会回退到 Google。')

    def monitor(self,job,folder_mode):
        self.data.mkdir(parents=True,exist_ok=True)
        (self.data/'desktop-task.json').write_text(json.dumps({'id':job['id'],'folder_mode':folder_mode}),encoding='utf-8')
        self.events.put(('batch' if folder_mode else 'job',job))
        failures=0
        while not self.closed:
            try:job=self.request(('/v1/batches/' if folder_mode else '/v1/jobs/')+job['id']);failures=0
            except (OSError,ValueError) as error:
                if isinstance(error,urllib.error.HTTPError) and error.code in (401,403,404):raise
                failures+=1
                if failures>=5:raise RuntimeError('暂时无法连接服务。后台任务可能仍在运行，请点击“继续 / 重试任务”重新连接。') from None
                self.events.put(('status',f'连接暂时中断，正在重新连接（{failures}/5）；后台任务不会重新提交。'))
                time.sleep(2);continue
            self.events.put(('batch' if folder_mode else 'job',job))
            if job['status'] in ('completed','completed_with_errors','failed','interrupted'):return
            time.sleep(1)

    def resume(self):
        self.set_busy(True)
        def action():
            self.ensure_service()
            try:record=json.loads((self.data/'desktop-task.json').read_text(encoding='utf-8'))
            except (OSError,ValueError):
                jobs=self.request('/v1/jobs')['jobs']
                if not jobs:raise RuntimeError('尚无任务，请先选择 PDF 开始处理。')
                record={'id':jobs[0]['id'],'folder_mode':False}
            folder_mode=record.get('folder_mode',False)
            endpoint=('/v1/batches/' if folder_mode else '/v1/jobs/')+record['id']
            job=self.request(endpoint)
            if job['status'] in ('failed','interrupted','completed_with_errors'):
                selected=self.selected_provider();model=self.magpie_model.get().strip()
                if selected=='magpie' and (not model.startswith('workbuddy-ai/') or 'deepseek' not in model.lower()):
                    raise RuntimeError('请先填写 WorkBuddy 国际版 DeepSeek 模型 ID，再继续任务；不会改用其他接口。')
                if selected=='magpie':self.require_magpie(self.request('/v1/capabilities'))
                previous=job.get('options',{})
                if selected!=previous.get('translation_provider','google_free_gtx') or (selected=='magpie' and model!=previous.get('magpie_model')):
                    options={**previous,'translation_provider':selected,'magpie_model':model}
                    if folder_mode:
                        job=self.request('/v1/batches/from-folder',{**options,'folder':job['folder'],'recursive':job.get('recursive',False)})
                    else:
                        job=self.request('/v1/jobs/from-path',{**options,'path':str(self.data/'jobs'/job['id']/'input.pdf')})
                else:job=self.request(endpoint+'/retry',{})
            self.monitor(job,folder_mode)
        self.background(action)

    def open_output(self):
        directory=Path(self.output_dir) if self.output_dir else self.data/'jobs'
        directory.mkdir(parents=True,exist_ok=True)
        os.startfile(str(directory))

    def open_history(self):
        from pdf_history import PdfHistoryWindow
        if self.history_window and not self.history_window.closed:
            self.history_window.window.lift()
            self.history_window.refresh()
        else:
            self.history_window=PdfHistoryWindow(self.root,self.data)

    def poll(self):
        while True:
            try:kind,value=self.events.get_nowait()
            except queue.Empty:break
            if kind=='status':self.status.set(value)
            elif kind=='capabilities':
                magpie=value.get('magpie',{})
                self.model_picker.configure(values=magpie.get('deepseek_models',[]))
                if self.selected_provider()=='magpie':
                    self.key_status.set(('Magpie 已连接' if magpie.get('deepseek_models') else 'Magpie 已连，待确认 DeepSeek ID') if magpie.get('available') else 'Magpie 未连接；请先启动网关')
                else:self.key_status.set('DeepSeek 官方润色：已配置' if value.get('deepseek_configured') else 'DeepSeek 官方润色：未配置')
            elif kind=='error':
                self.progress.set(value);self.set_busy(False)
            elif kind=='job':
                self.current_job=value['id']
                self.output_dir=value.get('output_dir') or str(self.data/'jobs'/value['id']/'output')
                self.progress.set(job_progress_text(value))
                if value['status'] in ('completed','failed','interrupted'):self.set_busy(False)
            elif kind=='batch':
                self.current_job=value['id'];counts=value['counts']
                self.output_dir=value.get('output_dir') or str(self.data/'batches'/value['id']/'results')
                detail=job_progress_text(value['current_job']) if value.get('current_job') else 'batch-report.json 包含每个文件的结果。'
                self.progress.set(f"批量：{counts['completed']} 成功 / {counts['failed']} 失败 / {value['total']} 个 PDF · {value['progress']}%\n"+detail)
                if value['status'] in ('completed','completed_with_errors','failed','interrupted'):self.set_busy(False)
        self.after_id=self.root.after(300,self.poll)

    def close(self):
        if self.history_window and not self.history_window.closed:self.history_window.close()
        self.closed=True;self.root.after_cancel(self.after_id)
