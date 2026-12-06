from __future__ import annotations

import os
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit

from cad_sources import MODULES, environment, worker
from connections import Settings, WorkbenchError, complete, make_profile
from native_execution import run_native, worker as native_worker
from workflows import ROLES, run_task


TITLE = 'CAD 协作工作台'
VERSION = '0.3.1'
BG, PANEL, INK, MUTED = '#F3F6FA', '#FFFFFF', '#16283F', '#495C72'
BLUE, DARK_BLUE, BORDER = '#1C55BA', '#16489E', '#CDD8E5'
FONT = 'Microsoft YaHei UI'
SKIP = '跳过此阶段'
SELECT = '请选择连接'


def skin(root):
    root.configure(background=BG)
    root.option_add('*Font', (FONT, 10))
    style = ttk.Style(root)
    style.theme_use('clam')
    style.configure('.', font=(FONT, 10), background=BG, foreground=INK, focuscolor=BLUE)
    style.configure('Card.TFrame', background=PANEL)
    style.configure('Card.TLabel', background=PANEL, foreground=INK)
    style.configure('Hint.TLabel', background=PANEL, foreground=MUTED, font=(FONT, 9))
    style.configure('CardTitle.TLabel', background=PANEL, font=(FONT, 14, 'bold'))
    style.configure('TButton', padding=(13, 7), bordercolor=BORDER, lightcolor=PANEL, darkcolor=BORDER, background=PANEL)
    style.configure('Primary.TButton', background=BLUE, foreground='white', bordercolor=BLUE, lightcolor=BLUE, darkcolor=BLUE)
    style.map('Primary.TButton', background=[('disabled', '#536C8C'), ('active', DARK_BLUE)], foreground=[('disabled', 'white')])
    style.map('TButton', background=[('active', '#E6EEFC')])
    style.configure('TEntry', padding=6, fieldbackground='#FCFDFF', bordercolor=BORDER)
    style.configure('TCombobox', padding=6, fieldbackground='#FCFDFF', bordercolor=BORDER)
    style.map('TCombobox', fieldbackground=[('readonly', '#FCFDFF')], foreground=[('readonly', INK)])
    style.configure('TNotebook', borderwidth=0, tabmargins=(0, 0, 0, 8), background=BG)
    style.configure('TNotebook.Tab', padding=(23, 8), foreground=MUTED, background=BG, borderwidth=0)
    style.map('TNotebook.Tab', foreground=[('selected', 'white')], background=[('selected', BLUE), ('active', '#E6EEFC')])
    style.configure('TCheckbutton', background=PANEL)


def card(parent, title: str):
    frame = ttk.Frame(parent, style='Card.TFrame', padding=(18, 14))
    ttk.Label(frame, text=title, style='CardTitle.TLabel').grid(row=0, column=0, columnspan=4, sticky='w', pady=(0, 10))
    return frame


def label(parent, text, row, column=0):
    ttk.Label(parent, text=text, style='Card.TLabel').grid(row=row, column=column, sticky='w', pady=(6, 2))


class App:
    def __init__(self, root: tk.Tk, settings: Settings):
        self.root, self.settings = root, settings
        self.jobs = queue.Queue()
        self.active = None
        self.cancel = threading.Event()
        self.selected_id = ''
        self.loading = False
        self.last_output: Path | None = None
        self.module = tk.StringVar(value=next(iter(MODULES.values())))
        self.source, self.preview, self.notes = (tk.StringVar() for _ in range(3))
        self.output = tk.StringVar(value=str(Path.home() / 'Documents' / TITLE))
        self.route_choices = {role: tk.StringVar() for role in ROLES}
        self.status = tk.StringVar(value='就绪')
        self.connect_status = tk.StringVar(value='')
        self.inputs = {name: tk.StringVar() for name in ('name', 'url', 'model', 'key')}
        self.clear_key = tk.BooleanVar()
        self.share_summary = tk.BooleanVar()
        self.native_spec: Path | None = None
        self.native_spec_status = tk.StringVar(value='自动识别有明确依据的板件')
        self.build()
        self.refresh_profiles()
        self.load_route()
        self.root.after(60, self.drain)

    def build(self):
        self.root.title(f'{TITLE} · {VERSION}')
        self.root.geometry('1100x780')
        self.root.minsize(920, 735)
        self.root.protocol('WM_DELETE_WINDOW', self.close)
        skin(self.root)
        header = tk.Frame(self.root, background='#142943', padx=27, pady=15)
        header.pack(fill='x')
        tk.Label(header, text=TITLE, background='#142943', foreground='white', font=(FONT, 20, 'bold')).pack(anchor='w')
        tk.Label(header, text='机械建模与工程出图  /  模型协作预览版', background='#142943', foreground='#DAE6FA',
                 font=(FONT, 10)).pack(anchor='w', pady=(4, 0))
        outer = ttk.Frame(self.root, padding=(24, 14, 24, 9))
        outer.pack(fill='both', expand=True)
        self.tabs = ttk.Notebook(outer)
        self.tabs.pack(fill='both', expand=True)
        self.task_tab, self.profile_tab, env_tab = (ttk.Frame(self.tabs) for _ in range(3))
        for tab, title in ((self.task_tab, '任务'), (self.profile_tab, '模型连接'), (env_tab, 'CAD 环境')):
            self.tabs.add(tab, text=title)
        self.build_task()
        self.build_connections()
        self.build_environment(env_tab)
        ttk.Label(outer, textvariable=self.status, foreground=MUTED).pack(fill='x', pady=(8, 0))

    def path_field(self, parent, row, name, variable, browse):
        label(parent, name, row)
        ttk.Entry(parent, textvariable=variable).grid(row=row + 1, column=0, sticky='ew', padx=(0, 8))
        ttk.Button(parent, text='浏览…', command=browse).grid(row=row + 1, column=1, sticky='e')

    def build_task(self):
        tab = self.task_tab
        tab.columnconfigure(0, weight=3)
        tab.columnconfigure(1, weight=2)
        tab.rowconfigure(2, weight=1)
        inputs = card(tab, '任务输入')
        inputs.grid(row=0, column=0, sticky='nsew', padx=(0, 9))
        inputs.columnconfigure(0, weight=1)
        pick = ttk.Combobox(inputs, state='readonly', textvariable=self.module, values=list(MODULES.values()))
        pick.grid(row=1, column=0, sticky='ew', padx=(0, 8))
        pick.bind('<<ComboboxSelected>>', self.switch_module)
        self.path_field(inputs, 2, '源文件', self.source, self.browse_source)
        self.path_field(inputs, 4, '预览图（可选，发给输入理解模型）', self.preview, self.browse_preview)
        self.path_field(inputs, 6, '输出目录', self.output, self.browse_output)
        label(inputs, '补充说明（可选）', 8)
        ttk.Entry(inputs, textvariable=self.notes).grid(row=9, column=0, columnspan=2, sticky='ew')
        roles = card(tab, '模型分工')
        roles.grid(row=0, column=1, sticky='nsew', padx=(9, 0))
        roles.columnconfigure(0, weight=1)
        self.route_boxes = {}
        for index, (role, title) in enumerate(ROLES.items()):
            row = 1 + index * 2
            label(roles, title + ('（必选）' if role == 'plan' else '（可选）'), row)
            box = ttk.Combobox(roles, state='readonly', textvariable=self.route_choices[role])
            box.grid(row=row + 1, column=0, sticky='ew')
            box.bind('<<ComboboxSelected>>', self.save_route)
            self.route_boxes[role] = box
        ttk.Label(roles, text='可为每一步单独选模型，也可重复使用同一连接。', style='Hint.TLabel',
                  wraplength=300).grid(row=7, column=0, sticky='w', pady=12)
        ttk.Button(roles, text='配置模型连接', command=lambda: self.tabs.select(self.profile_tab)).grid(row=8, column=0, sticky='w')
        spec_line = ttk.Frame(roles, style='Card.TFrame')
        spec_line.grid(row=9, column=0, sticky='w', pady=(8, 0))
        ttk.Button(spec_line, text='选已核对方案…', command=self.browse_spec).pack(side='left')
        ttk.Button(spec_line, text='清除', command=self.clear_spec).pack(side='left', padx=6)
        ttk.Label(roles, textvariable=self.native_spec_status, style='Hint.TLabel', wraplength=300).grid(row=10, column=0, sticky='w')
        actions = ttk.Frame(tab, padding=(0, 10))
        actions.grid(row=1, column=0, columnspan=2, sticky='ew')
        self.run_button = ttk.Button(actions, text='本地生成 CAD', style='Primary.TButton', command=self.start_native)
        self.run_button.pack(side='left')
        self.plan_button = ttk.Button(actions, text='生成模型方案', command=self.start_task)
        self.plan_button.pack(side='left', padx=(8, 0))
        self.stop_button = ttk.Button(actions, text='停止', command=self.stop_task, state='disabled')
        self.stop_button.pack(side='left', padx=8)
        self.open_button = ttk.Button(actions, text='打开结果目录', command=self.open_results, state='disabled')
        self.open_button.pack(side='right')
        ttk.Checkbutton(actions, text='向所选接口发送结构摘要及已选预览图', variable=self.share_summary).pack(side='left', padx=7)
        progress = card(tab, '运行记录')
        progress.grid(row=2, column=0, columnspan=2, sticky='nsew')
        progress.rowconfigure(1, weight=1)
        progress.columnconfigure(0, weight=1)
        self.log = tk.Text(progress, height=5, wrap='word', bg='#F7FAFE', fg=INK,
                           padx=11, pady=8, highlightthickness=1, highlightbackground=BORDER, highlightcolor=BLUE, relief='flat')
        self.log.grid(row=1, column=0, sticky='nsew')
        scrollbar = ttk.Scrollbar(progress, orient='vertical', command=self.log.yview)
        scrollbar.grid(row=1, column=1, sticky='ns')
        self.log.configure(yscrollcommand=scrollbar.set)
        self.append('本地生成无需 API。出图按零件与装配选择 A4 或 A3 第一角法参考图；建模只执行有证据的板件或经核对的局部方案。')

    def build_connections(self):
        tab = self.profile_tab
        tab.columnconfigure(0, weight=2)
        tab.columnconfigure(1, weight=3)
        tab.rowconfigure(0, weight=1)
        left, right = card(tab, '已保存连接'), card(tab, '连接设置')
        left.grid(row=0, column=0, sticky='nsew', padx=(0, 9))
        right.grid(row=0, column=1, sticky='nsew', padx=(9, 0))
        left.columnconfigure(0, weight=1)
        left.rowconfigure(1, weight=1)
        right.columnconfigure(0, weight=1)
        self.profile_list = tk.Listbox(left, exportselection=False, relief='flat', selectmode='browse',
                                       bg='#F7FAFE', fg=INK, selectbackground=BLUE, selectforeground='white',
                                       highlightthickness=1, highlightbackground=BORDER, highlightcolor=BLUE)
        self.profile_list.grid(row=1, column=0, sticky='nsew', pady=(4, 12))
        scroll = ttk.Scrollbar(left, orient='vertical', command=self.profile_list.yview)
        scroll.grid(row=1, column=1, sticky='ns', pady=(4, 12))
        self.profile_list.configure(yscrollcommand=scroll.set)
        self.profile_list.bind('<<ListboxSelect>>', self.pick_profile)
        buttons = ttk.Frame(left, style='Card.TFrame')
        buttons.grid(row=2, column=0, sticky='w')
        ttk.Button(buttons, text='新建连接', command=self.new_profile).pack(side='left', padx=(0, 8))
        ttk.Button(buttons, text='删除选中', command=self.delete_profile).pack(side='left')
        self.profile_entries = {}
        for index, (key, title) in enumerate(zip(self.inputs, ('连接名称', 'API 地址（Base URL）', '模型 ID', 'API Key（可留空）'))):
            row = 1 + index * 2
            label(right, title, row)
            entry = ttk.Entry(right, textvariable=self.inputs[key], show='•' if key == 'key' else '')
            entry.grid(row=row + 1, column=0, sticky='ew')
            self.profile_entries[key] = entry
        ttk.Checkbutton(right, text='清除已保存的 API Key', variable=self.clear_key).grid(row=9, column=0, sticky='w', pady=8)
        ttk.Label(right, text='兼容 Chat Completions。地址可填服务的 /v1 根地址，也可填完整的 /chat/completions 接口。',
                  style='Hint.TLabel', wraplength=400).grid(row=10, column=0, sticky='w', pady=(0, 8))
        self.key_hint = ttk.Label(right, style='Hint.TLabel')
        self.key_hint.grid(row=11, column=0, sticky='w')
        actions = ttk.Frame(right, style='Card.TFrame')
        actions.grid(row=12, column=0, sticky='w', pady=12)
        ttk.Button(actions, text='保存连接', style='Primary.TButton', command=self.save_profile).pack(side='left')
        self.test_button = ttk.Button(actions, text='测试连接', command=self.test_connection)
        self.test_button.pack(side='left', padx=8)
        ttk.Label(right, textvariable=self.connect_status, style='Card.TLabel', wraplength=430).grid(row=13, column=0, sticky='w')

    def build_environment(self, tab):
        info = card(tab, '本机 CAD 自动化入口')
        info.pack(fill='x')
        self.environment_text = tk.StringVar()
        ttk.Label(info, textvariable=self.environment_text, style='Card.TLabel', wraplength=750).grid(row=1, column=0, sticky='w')
        ttk.Button(info, text='刷新检测', command=self.refresh_environment).grid(row=2, column=0, sticky='w', pady=(12, 0))
        details = card(tab, '输入方式')
        details.pack(fill='x', pady=14)
        lines = ('DWG · 先启动 AutoCAD，工作台通过 ObjectDBX 读取。',
                 'DXF · 工作台可直接提取线、圆、轮廓和部分标注。',
                 'SLDPRT / SLDASM · 在 SolidWorks 中打开并保存所选配置，工作台读取特征清单。')
        for index, line in enumerate(lines, 1):
            ttk.Label(details, text=line, style='Card.TLabel', wraplength=740).grid(row=index, column=0, sticky='w', pady=5)
        self.refresh_environment()

    def append(self, message):
        self.log.configure(state='normal')
        self.log.insert('end', message + '\n')
        self.log.see('end')
        self.log.configure(state='disabled')

    @property
    def task_module(self):
        return next(key for key, label_text in MODULES.items() if label_text == self.module.get())

    def switch_module(self, _event=None):
        self.source.set('')
        self.preview.set('')
        self.load_route()

    def load_route(self):
        route = self.settings.routes.get(self.task_module, {})
        profiles = {p.id: p.name for p in self.settings.profiles}
        names = list(profiles.values())
        for role, box in self.route_boxes.items():
            blank = SELECT if role == 'plan' else SKIP
            box.configure(values=[blank, *names])
            choice = route.get(role)
            self.route_choices[role].set(profiles.get(choice.get('modelId') if isinstance(choice, dict) else choice, blank))

    def chosen_route(self):
        profiles = {p.name: p for p in self.settings.profiles}
        return {role: profiles[var.get()] for role, var in self.route_choices.items() if var.get() in profiles}

    def save_route(self, _event=None):
        current = self.settings.routes.get(self.task_module, {})
        chosen = self.chosen_route()
        updates = {role: (current[role] if isinstance(current.get(role), dict)
                          and current[role]['modelId'] == profile.id else profile.id)
                   for role, profile in chosen.items()}
        routes = {**self.settings.routes, self.task_module: {
            **{key: value for key, value in current.items() if key not in ROLES}, **updates}}
        try:
            self.settings.commit(self.settings.profiles, routes)
        except OSError:
            self.status.set('无法保存模型分工，请检查本机配置目录。')
            self.load_route()

    def refresh_environment(self):
        self.environment_text.set('\n'.join(
            f'{name}   {"已注册" if path else "未检测到注册入口"}\n{path}' for name, path in environment().items()
        ))

    def refresh_profiles(self):
        self.profile_list.delete(0, 'end')
        for index, item in enumerate(self.settings.profiles):
            self.profile_list.insert('end', item.name)
            if item.id == self.selected_id:
                self.profile_list.selection_set(index)
        self.load_route()

    def new_profile(self):
        self.profile_list.selection_clear(0, 'end')
        self.populate(None)
        self.profile_entries['name'].focus_set()

    def pick_profile(self, _event=None):
        selected = self.profile_list.curselection()
        if selected:
            self.populate(self.settings.profiles[selected[0]])

    def populate(self, profile):
        self.selected_id = profile.id if profile else ''
        for field, attribute in (('name', 'name'), ('url', 'base_url'), ('model', 'model')):
            self.inputs[field].set(getattr(profile, attribute, ''))
        self.inputs['key'].set('')
        self.clear_key.set(False)
        self.key_hint.configure(text='已加密保存。留空可继续使用原密钥。' if profile and profile.secret else '密钥由当前 Windows 用户账户保护。')
        self.connect_status.set('')

    def edited_profile(self):
        old_profile = next((p for p in self.settings.profiles if p.id == self.selected_id), None)
        name, url, model, key = (var.get() for var in self.inputs.values())
        if name.strip() in {SKIP, SELECT}:
            raise WorkbenchError('请使用其他连接名称。')
        old_key = old_profile.secret if old_profile and not self.clear_key.get() else ''
        if old_key and not key.strip() and urlsplit(old_profile.base_url).netloc.casefold() != urlsplit(url).netloc.casefold():
            raise WorkbenchError('API 主机已更换。请填写新密钥，或勾选清除旧密钥。')
        return make_profile(self.selected_id, name, url, model, key, old_key)

    def save_profile(self):
        try:
            profile = self.edited_profile()
            self.settings.put_profile(profile)
            self.populate(profile)
            self.refresh_profiles()
            self.connect_status.set('连接已保存。')
        except (WorkbenchError, OSError, ValueError) as exc:
            self.connect_status.set(str(exc) if isinstance(exc, WorkbenchError) else '无法保存连接，请检查地址和本机配置目录。')

    def delete_profile(self):
        if not self.selected_id:
            self.connect_status.set('请先选择一个已保存连接。')
            return
        if not messagebox.askyesno(TITLE, '删除所选连接及其在各模块中的分工？', parent=self.root):
            return
        try:
            self.settings.remove_profile(self.selected_id)
            self.new_profile()
            self.refresh_profiles()
            self.connect_status.set('连接已删除。')
        except OSError:
            self.connect_status.set('无法写入本机配置目录。')

    def test_connection(self):
        if self.active:
            return
        try:
            profile = self.edited_profile()
        except (ValueError, WorkbenchError) as exc:
            self.connect_status.set(str(exc) if isinstance(exc, WorkbenchError) else 'API 地址格式不正确。')
            return
        self.connect_status.set(f'正在用 {profile.name} 发送一条测试消息…')

        def probe():
            complete(profile, [{'role': 'user', 'content': 'Reply with OK.'}], timeout=15)
            return f'{profile.name} 连接成功，已收到 {profile.model} 的文本响应。'

        self.background('test', probe)

    def browse_source(self):
        filters = [('CAD 图纸', '*.dwg *.dxf')] if self.task_module == 'cad_to_sw' else [('SW 模型', '*.sldprt *.sldasm')]
        selected = filedialog.askopenfilename(parent=self.root, filetypes=filters + [('所有文件', '*.*')])
        if selected:
            self.source.set(selected)

    def browse_preview(self):
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[('预览图片', '*.png *.jpg *.jpeg')])
        if selected:
            self.preview.set(selected)

    def browse_output(self):
        selected = filedialog.askdirectory(parent=self.root)
        if selected:
            self.output.set(selected)

    def browse_spec(self):
        selected = filedialog.askopenfilename(parent=self.root, filetypes=[('已核对的建模方案', '*.json')])
        if selected:
            self.native_spec = Path(selected)
            self.native_spec_status.set(self.native_spec.name)

    def clear_spec(self):
        self.native_spec = None
        self.native_spec_status.set('自动识别有明确依据的板件')

    def start_native(self):
        if self.active:
            return
        if not self.source.get().strip() or not self.output.get().strip():
            self.status.set('请选择源文件和输出目录。')
            return
        module, source, output = self.task_module, Path(self.source.get().strip()), Path(self.output.get().strip())
        spec = self.native_spec if module == 'cad_to_sw' else None
        self.cancel.clear()
        self.last_output = None
        self.open_button.configure(state='disabled')
        self.status.set('正在本地执行…')
        self.append(f'本地执行 · {MODULES[module]} · {source.name}')

        def progress(label_text, detail):
            self.jobs.put(('progress', (label_text, detail)))

        self.background('task', lambda: run_native(module, source, output, spec, self.cancel, progress))

    def start_task(self):
        if self.active:
            return
        route = self.chosen_route()
        if 'plan' not in route:
            self.status.set('请先添加模型连接，并为方案规划选择一个连接。')
            return
        if not self.source.get().strip() or not self.output.get().strip():
            self.status.set('请选择源文件和输出目录。')
            return
        if not self.share_summary.get():
            self.status.set('勾选发送选项后，所选模型才能处理本次 CAD 摘要。')
            return
        module, source, output = self.task_module, Path(self.source.get().strip()), Path(self.output.get().strip())
        notes = self.notes.get().strip()
        if len(notes) > 5000:
            self.status.set('补充说明请控制在 5000 字以内。')
            return
        image = Path(self.preview.get().strip()) if self.preview.get().strip() else None
        if image and 'interpret' not in route:
            self.status.set('要使用预览图，请先为输入理解阶段选择模型。')
            return
        self.cancel.clear()
        self.last_output = None
        self.open_button.configure(state='disabled')
        self.append(f'开始任务 · {MODULES[module]} · {source.name}')
        self.append('发送目标 · ' + ' / '.join(f'{ROLES[role]} {urlsplit(p.base_url).netloc}' for role, p in route.items()))
        self.status.set('运行中…')

        def progress(label_text, detail):
            self.jobs.put(('progress', (label_text, detail)))

        self.background('task', lambda: run_task(module, source, output, notes, image, route, self.cancel, progress))

    def background(self, kind, call):
        assert self.active is None
        self.active = kind
        self.run_button.configure(state='disabled')
        self.plan_button.configure(state='disabled')
        self.test_button.configure(state='disabled')
        if kind == 'task':
            self.stop_button.configure(state='normal')

        def invoke():
            try:
                self.jobs.put((kind, (True, call())))
            except WorkbenchError as exc:
                self.jobs.put((kind, (False, str(exc))))
            except Exception as exc:
                self.jobs.put((kind, (False, f'操作失败（{type(exc).__name__}）。请检查设置后重试。')))

        threading.Thread(target=invoke, daemon=True).start()

    def drain(self):
        while True:
            try:
                kind, (first, second) = self.jobs.get_nowait()
            except queue.Empty:
                break
            if kind == 'progress':
                self.append(first + (f' · {second}' if second else ''))
                if first == '任务记录':
                    self.last_output = Path(second).parent
                    self.open_button.configure(state='normal')
                continue
            self.active = None
            self.run_button.configure(state='normal')
            self.plan_button.configure(state='normal')
            self.test_button.configure(state='normal')
            self.stop_button.configure(state='disabled')
            if kind == 'test':
                self.connect_status.set(second)
            elif first:
                self.last_output, report = second
                self.open_button.configure(state='normal')
                result = 'CAD 文件已生成' if report['cad_generated'] else '方案已保存'
                self.status.set(f'{result}。待确认事项 {len(report["questions"])} 项。')
                for question in report['questions']:
                    self.append('待确认 · ' + question)
            else:
                self.status.set(second)
                self.append(second)
        if self.loading and self.active is None:
            self.root.destroy()
        else:
            self.root.after(60, self.drain)

    def open_results(self):
        if self.last_output:
            try:
                os.startfile(self.last_output)
            except OSError:
                self.status.set('无法打开输出目录。')

    def stop_task(self):
        self.cancel.set()
        self.stop_button.configure(state='disabled')
        self.status.set('正在停止，等待当前调用返回。')

    def close(self):
        if self.active == 'task':
            self.loading = True
            self.stop_task()
            return
        self.root.destroy()


def main():
    if len(sys.argv) == 4 and sys.argv[1] == '--cad-read':
        worker(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    if len(sys.argv) == 4 and sys.argv[1] == '--cad-execute':
        native_worker(Path(sys.argv[2]), Path(sys.argv[3]))
        return
    if len(sys.argv) in (5, 6) and sys.argv[1] == '--run-local':
        module, source, output = sys.argv[2:5]
        if module not in MODULES:
            raise SystemExit(2)
        plan = Path(sys.argv[5]) if len(sys.argv) == 6 else None
        try:
            run_native(module, Path(source), Path(output), plan, threading.Event(), lambda *_: None)
        except WorkbenchError as err:
            if sys.stderr:
                print(err, file=sys.stderr)
            raise SystemExit(1) from err
        return
    root = tk.Tk()
    if len(sys.argv) == 3 and sys.argv[1] == '--ui-check':
        result = Path(sys.argv[2])
        app = App(root, Settings(result.with_suffix('.settings.json')))
        root.update()
        result.write_text(f'{root.winfo_width()}x{root.winfo_height()} / {len(app.tabs.tabs())} tabs', encoding='utf-8')
        root.after(1200, root.destroy)
    else:
        try:
            App(root, Settings())
        except WorkbenchError as exc:
            root.withdraw()
            messagebox.showerror(TITLE, str(exc), parent=root)
            root.destroy()
            return
    root.mainloop()


if __name__ == '__main__':
    main()
