#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
水線マッパー — 国土地理院標準地形図に水線を重ねて PDF 出力
"""

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from tkinter import scrolledtext
import threading
from pathlib import Path
import sys
import os
import uuid
import webbrowser

# ── パス解決 ─────────────────────────────────────────────────────────────────
def get_base_dir() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent
    return Path(__file__).parent

def get_resource_dir() -> Path:
    if getattr(sys, 'frozen', False):
        return Path(sys._MEIPASS)
    return Path(__file__).parent

sys.path.insert(0, str(get_base_dir()))

# ── フォント（モジュールレベル） ──────────────────────────────────────────────
import platform as _platform
_sys = _platform.system()
if _sys == 'Windows':
    UI_FONT      = 'Meiryo UI'
    UI_FONT_MONO = 'MS Gothic'
elif _sys == 'Darwin':
    UI_FONT      = 'Hiragino Sans'
    UI_FONT_MONO = 'Menlo'
else:
    UI_FONT      = 'Noto Sans CJK JP'
    UI_FONT_MONO = 'Monospace'

# ── Flask ─────────────────────────────────────────────────────────────────────
try:
    from flask import Flask, request, jsonify
    FLASK_AVAILABLE = True
except ImportError:
    FLASK_AVAILABLE = False

MAP_SERVER_PORT = 5002   # 地形模型アプリと衝突しないよう 5002 を使用


# ─────────────────────────────────────────────────────────────────────────────
class WaterLineApp:
    def __init__(self, root):
        self.root = root
        self.root.title('水線マッパー — 国土地理院地形図 × 水線 PDF 出力')

        if _sys == 'Windows':
            self.root.state('zoomed')
        else:
            self.root.attributes('-zoomed', True)

        self.dem_file   = None
        self.geojson    = None
        self.bounds     = None
        self._flask_running = False
        self._config_path = get_base_dir() / 'water_line_config.json'

        self._setup_style()
        self._setup_matplotlib()
        self._build_ui()
        self._load_settings()

    # ── スタイル ──────────────────────────────────────────────────────────────
    def _setup_style(self):
        style = ttk.Style()
        style.theme_use('clam')
        ACCENT   = '#2d6a9f'
        ACCENT_H = '#1a4f7a'
        BG       = '#f0f0f0'
        FRAME_BG = '#e8e8e8'
        style.configure('TFrame',      background=BG)
        style.configure('TLabel',      background=BG,       font=(UI_FONT, 9))
        style.configure('TLabelframe', background=FRAME_BG, font=(UI_FONT, 9, 'bold'),
                        relief='groove', borderwidth=2)
        style.configure('TLabelframe.Label', background=FRAME_BG, foreground=ACCENT,
                        font=(UI_FONT, 9, 'bold'))
        style.configure('TEntry',      fieldbackground='white', relief='sunken')
        style.configure('TCombobox',   fieldbackground='white')
        style.configure('TButton',
                        font=(UI_FONT, 9, 'bold'), padding=(8, 5),
                        relief='raised', background='#dcdcdc')
        style.map('TButton',
                  background=[('active', '#c8c8c8'), ('pressed', '#b0b0b0')],
                  relief=[('pressed', 'sunken')])
        style.configure('Action.TButton',
                        font=(UI_FONT, 9, 'bold'), padding=(8, 6),
                        relief='raised', foreground='white', background=ACCENT)
        style.map('Action.TButton',
                  background=[('active', ACCENT_H), ('pressed', '#0f3356')],
                  relief=[('pressed', 'sunken')])
        # プログレスバー: 待機中=グレー / 計算中=ブルー
        style.configure('Idle.Horizontal.TProgressbar',
                        troughcolor='#e0e0e0', background='#b0b0b0',
                        thickness=12)
        style.configure('Active.Horizontal.TProgressbar',
                        troughcolor='#c8dff5', background='#2176c7',
                        thickness=12)

    def _setup_matplotlib(self):
        import matplotlib
        import matplotlib.font_manager as fm
        import logging
        # findfont 警告を抑制
        logging.getLogger('matplotlib.font_manager').setLevel(logging.ERROR)

        if _sys == 'Windows':
            _pref = ['Meiryo UI', 'Meiryo', 'Yu Gothic UI', 'Yu Gothic',
                     'MS Gothic', 'MS UI Gothic']
        elif _sys == 'Darwin':
            _pref = ['Hiragino Sans', 'Hiragino Kaku Gothic ProN',
                     'AppleGothic']
        else:
            _pref = ['Noto Sans CJK JP', 'Noto Sans CJK', 'IPAPGothic',
                     'IPAGothic', 'TakaoGothic', 'VL Gothic', 'Droid Sans Fallback']

        _avail = {f.name for f in fm.fontManager.ttflist}
        _found = next((f for f in _pref if f in _avail), None)
        if _found:
            matplotlib.rcParams['font.family'] = _found
        matplotlib.rcParams['axes.unicode_minus'] = False

    # ── UI 構築 ───────────────────────────────────────────────────────────────
    def _build_ui(self):
        CTRL_W = 290

        left_panel = tk.Frame(self.root, width=CTRL_W, bd=0)
        left_panel.pack(side='left', fill='y')
        left_panel.pack_propagate(False)

        sep = tk.Frame(self.root, width=3, bg='#888888', cursor='sb_h_double_arrow')
        sep.pack(side='left', fill='y')

        right_panel = tk.Frame(self.root, bd=0)
        right_panel.pack(side='left', fill='both', expand=True)

        def _on_drag(event):
            x = sep.winfo_x() + event.x
            x = max(150, min(x, self.root.winfo_width() - 200))
            left_panel.configure(width=x)
        sep.bind('<B1-Motion>', _on_drag)

        self.root.protocol('WM_DELETE_WINDOW', self._on_close)
        self._build_control_panel(left_panel)
        self._build_right_panel(right_panel)

    def _build_control_panel(self, parent):
        wrap = tk.Frame(parent, bd=0)
        wrap.pack(fill=tk.BOTH, expand=True)
        canvas    = tk.Canvas(wrap, highlightthickness=0, bd=0)
        scrollbar = ttk.Scrollbar(wrap, orient='vertical', command=canvas.yview)
        sf        = ttk.Frame(canvas)
        sf.bind('<Configure>',
                lambda e: canvas.configure(scrollregion=canvas.bbox('all')))
        canvas.create_window((0, 0), window=sf, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        PX, PY = 3, 3

        # ── 1. ファイル選択 ───────────────────────────────────────────────────
        f1 = ttk.LabelFrame(sf, text='1. DEM ファイル選択', padding=6)
        f1.pack(fill=tk.X, padx=PX, pady=PY)

        ttk.Button(f1, text='GeoTIFF を選択',
                   command=self._select_file).pack(fill=tk.X)
        ttk.Button(f1, text='🗾 地図から範囲選択',
                   command=self._start_map_server,
                   style='Action.TButton').pack(fill=tk.X, pady=(3, 0))

        self.file_label = ttk.Label(f1, text='未選択', foreground='gray',
                                    font=(UI_FONT, 8), wraplength=260)
        self.file_label.pack(fill=tk.X, pady=(3, 0))

        # DEM 情報表示
        self.dem_info_label = ttk.Label(f1, text='', foreground='#2d6a9f',
                                        font=(UI_FONT, 8), wraplength=260)
        self.dem_info_label.pack(fill=tk.X)

        # ── 2. 水線設定 ───────────────────────────────────────────────────────
        f2 = ttk.LabelFrame(sf, text='2. 水線設定', padding=6)
        f2.pack(fill=tk.X, padx=PX, pady=PY)
        f2.columnconfigure(1, weight=1)

        ttk.Label(f2, text='流積閾値').grid(row=0, column=0, sticky='w')
        self.threshold_var = tk.StringVar(value='300')
        ttk.Entry(f2, textvariable=self.threshold_var, width=8).grid(
            row=0, column=1, sticky='w', padx=4)
        ttk.Label(f2, text='小→詳細 / 大→主要のみ', foreground='gray',
                  font=(UI_FONT, 7)).grid(row=1, column=0, columnspan=2, sticky='w')

        ttk.Label(f2, text='ギャップ追跡距離').grid(row=2, column=0, sticky='w')
        self.gap_px_var = tk.StringVar(value='50')
        ttk.Entry(f2, textvariable=self.gap_px_var, width=6).grid(
            row=2, column=1, sticky='w', padx=4)
        ttk.Label(f2, text='px  尾根を越えずに繋ぐ最大距離', foreground='gray',
                  font=(UI_FONT, 7)).grid(row=3, column=0, columnspan=2, sticky='w')

        ttk.Button(f2, text='💧 水線を計算',
                   command=self._calc_streams,
                   style='Action.TButton').pack_forget()   # grid で後から追加

        btn_frame = ttk.Frame(f2)
        btn_frame.grid(row=4, column=0, columnspan=2, sticky='ew', pady=(6, 0))
        self.btn_calc = ttk.Button(btn_frame, text='💧 水線を計算',
                                   command=self._calc_streams,
                                   style='Action.TButton')
        self.btn_calc.pack(fill=tk.X)

        self.stream_info_label = ttk.Label(f2, text='', foreground='#2d6a9f',
                                           font=(UI_FONT, 8))
        self.stream_info_label.grid(row=5, column=0, columnspan=2, sticky='w', pady=(3, 0))

        # 集水面積表示
        ca_hdr = ttk.Frame(f2)
        ca_hdr.grid(row=6, column=0, columnspan=2, sticky='w', pady=(6, 0))
        self.catchment_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(ca_hdr, text='集水域を色分け表示',
                        variable=self.catchment_var,
                        command=self._on_overlay_toggle).pack(side='left')

        ca_row = ttk.Frame(f2)
        ca_row.grid(row=7, column=0, columnspan=2, sticky='w', padx=4)
        ttk.Label(ca_row, text='区切り倍率', foreground='gray',
                  font=(UI_FONT, 8)).pack(side='left')
        self.catchment_mul_var = tk.StringVar(value='5')
        ttk.Entry(ca_row, textvariable=self.catchment_mul_var, width=5).pack(side='left', padx=(3,0))
        ttk.Label(ca_row, text='× 水線閾値で色変化', foreground='gray',
                  font=(UI_FONT, 7)).pack(side='left', padx=(3, 0))

        self.catchment_stats_label = ttk.Label(f2, text='',
                                               foreground='#3d6a9f',
                                               font=(UI_FONT, 7), wraplength=260)
        self.catchment_stats_label.grid(row=8, column=0, columnspan=2,
                                        sticky='w', pady=(2, 0))

        # 地理院水線マスク
        self.gsi_mask_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(f2, text='地理院水線でDEM線をマスク（主流補完）',
                        variable=self.gsi_mask_var,
                        command=self._on_overlay_toggle).grid(
                        row=9, column=0, columnspan=2, sticky='w', pady=(6, 0))

        self.debug_gsi_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(f2, text='GSI水線を赤表示（確認用）',
                        variable=self.debug_gsi_var,
                        command=self._on_overlay_toggle).grid(
                        row=10, column=0, columnspan=2, sticky='w', pady=(1, 0))

        # ── 3. PDF 出力設定 ───────────────────────────────────────────────────
        f3 = ttk.LabelFrame(sf, text='3. PDF 出力設定', padding=6)
        f3.pack(fill=tk.X, padx=PX, pady=PY)
        f3.columnconfigure(1, weight=1)

        ttk.Label(f3, text='用紙サイズ').grid(row=0, column=0, sticky='w')
        self.paper_var = tk.StringVar(value='A4')
        ttk.Combobox(f3, textvariable=self.paper_var, width=10,
                     values=['A4', 'A3', 'A4 横', 'A3 横'],
                     state='readonly').grid(row=0, column=1, sticky='w', padx=4)

        ttk.Label(f3, text='地図レイヤー').grid(row=1, column=0, sticky='w', pady=(4, 0))
        self.map_layer_var = tk.StringVar(value='std')
        ttk.Combobox(f3, textvariable=self.map_layer_var, width=10,
                     values=['std', 'pale'],
                     state='readonly').grid(row=1, column=1, sticky='w', padx=4, pady=(4, 0))
        ttk.Label(f3, text='std=標準  pale=淡色', foreground='gray',
                  font=(UI_FONT, 7)).grid(row=2, column=0, columnspan=2, sticky='w')

        # 磁北線
        mn_hdr = ttk.Frame(f3)
        mn_hdr.grid(row=3, column=0, columnspan=2, sticky='w', pady=(6, 0))
        self.mag_north_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(mn_hdr, text='磁北線を描画',
                        variable=self.mag_north_var,
                        command=self._on_overlay_toggle).pack(side='left')
        mn_row = ttk.Frame(f3)
        mn_row.grid(row=4, column=0, columnspan=2, sticky='w', padx=4)
        ttk.Label(mn_row, text='間隔', foreground='gray',
                  font=(UI_FONT, 8)).pack(side='left')
        self.mag_north_spacing_var = tk.StringVar(value='40')
        ttk.Entry(mn_row, textvariable=self.mag_north_spacing_var, width=6).pack(side='left', padx=(3,0))
        ttk.Label(mn_row, text='mm  (40mm=1km)', foreground='gray',
                  font=(UI_FONT, 7)).pack(side='left', padx=(3, 0))

        # 経緯度線
        grd_hdr = ttk.Frame(f3)
        grd_hdr.grid(row=5, column=0, columnspan=2, sticky='w', pady=(5, 0))
        self.grid_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(grd_hdr, text='経緯度線を描画',
                        variable=self.grid_var,
                        command=self._on_overlay_toggle).pack(side='left')
        grd_row = ttk.Frame(f3)
        grd_row.grid(row=6, column=0, columnspan=2, sticky='w', padx=4)
        ttk.Label(grd_row, text='緯線', foreground='gray',
                  font=(UI_FONT, 8)).pack(side='left')
        self.grid_lat_var = tk.StringVar(value='0.05')
        ttk.Entry(grd_row, textvariable=self.grid_lat_var, width=6).pack(side='left', padx=(3,0))
        ttk.Label(grd_row, text='° / 経線', foreground='gray',
                  font=(UI_FONT, 8)).pack(side='left', padx=(5,0))
        self.grid_lon_var = tk.StringVar(value='0.05')
        ttk.Entry(grd_row, textvariable=self.grid_lon_var, width=6).pack(side='left', padx=(3,0))
        ttk.Label(grd_row, text='°', foreground='gray',
                  font=(UI_FONT, 8)).pack(side='left', padx=(2, 0))
        ttk.Label(f3, text='0.05° ≈ 3分 ≈ 5.5km', foreground='gray',
                  font=(UI_FONT, 7)).grid(row=7, column=0, columnspan=2, sticky='w')

        ttk.Label(f3, text='出力先').grid(row=8, column=0, sticky='w', pady=(4, 0))
        out_row = ttk.Frame(f3)
        out_row.grid(row=8, column=1, sticky='ew', padx=4, pady=(4, 0))
        self.output_dir_var = tk.StringVar(value='output')
        ttk.Entry(out_row, textvariable=self.output_dir_var, width=12).pack(side='left')
        ttk.Button(out_row, text='…', width=3,
                   command=self._browse_output).pack(side='left', padx=(2, 0))

        ttk.Button(f3, text='📄 PDF を生成',
                   command=self._generate_pdf,
                   style='Action.TButton').grid(row=9, column=0, columnspan=2,
                                                sticky='ew', pady=(8, 0))

        # ── プログレスバー ────────────────────────────────────────────────────
        prog_frame = ttk.LabelFrame(sf, text='進捗', padding=6)
        prog_frame.pack(fill=tk.X, padx=PX, pady=PY)
        self.progress_var = tk.IntVar(value=0)
        self.progress_bar = ttk.Progressbar(prog_frame, variable=self.progress_var,
                                            maximum=100, length=250,
                                            style='Idle.Horizontal.TProgressbar')
        self.progress_bar.pack(fill=tk.X)
        self.progress_label = ttk.Label(prog_frame, text='待機中',
                                        font=(UI_FONT, 8), foreground='gray')
        self.progress_label.pack(anchor='w')

    def _build_right_panel(self, parent):
        # ── タブヘッダー ──────────────────────────────────────────────────────
        tab_bar = tk.Frame(parent, bg='#1a2535', height=30)
        tab_bar.pack(fill='x')
        tab_bar.pack_propagate(False)

        self._tab_frames = {}
        self._tab_btns   = {}

        def switch_tab(name):
            for n, f in self._tab_frames.items():
                f.pack_forget()
            self._tab_frames[name].pack(fill='both', expand=True)
            for n, b in self._tab_btns.items():
                b.config(bg='#1a2535' if n != name else '#2d6a9f',
                         fg='#4a6278' if n != name else '#ffffff')

        for key, label in [('map', '🗺 地図'), ('log', '📋 ログ')]:
            b = tk.Button(tab_bar, text=label,
                          font=(UI_FONT, 9, 'bold'),
                          bg='#1a2535', fg='#4a6278',
                          relief='flat', bd=0, padx=12,
                          cursor='hand2',
                          command=lambda n=key: switch_tab(n))
            b.pack(side='left', fill='y')
            self._tab_btns[key] = b

        # ── 地図タブ ──────────────────────────────────────────────────────────
        map_frame = tk.Frame(parent, bg='#0f1623')
        self._tab_frames['map'] = map_frame

        from matplotlib.figure import Figure
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

        self._fig = Figure(facecolor='#0f1623')
        self._ax  = self._fig.add_subplot(111)
        self._ax.set_facecolor('#0f1623')
        self._ax.tick_params(colors='#4a6278', labelsize=7)
        for sp in self._ax.spines.values():
            sp.set_edgecolor('#1e2d42')
        self._ax.text(0.5, 0.5, 'DEM を読み込むと\nプレビューが表示されます',
                      ha='center', va='center', color='#3d5570',
                      fontsize=10, transform=self._ax.transAxes)

        self._canvas_mpl = FigureCanvasTkAgg(self._fig, master=map_frame)
        self._canvas_mpl.get_tk_widget().pack(fill='both', expand=True)

        # ── ログタブ ──────────────────────────────────────────────────────────
        log_frame = tk.Frame(parent, bg='#1e2329')
        self._tab_frames['log'] = log_frame

        self.log_text = scrolledtext.ScrolledText(
            log_frame, wrap=tk.WORD,
            font=(UI_FONT_MONO, 9), bg='#1e2329', fg='#b0c4d4',
            insertbackground='white', relief='flat')
        self.log_text.pack(fill='both', expand=True)

        # 地図をデフォルト表示
        switch_tab('map')
        self._switch_tab = switch_tab

    def _update_map_preview(self):
        """DEM 読込後・水線計算後に地図タブを更新。
        データ収集のみバックグラウンド、描画はすべて GUI スレッドで実行。"""

        dem_file  = self.dem_file
        geojson   = self.geojson
        bounds    = self.bounds

        # GUI 変数はメインスレッドで事前に読み取る
        try:
            mn_on      = self.mag_north_var.get()
            mn_spacing = float(self.mag_north_spacing_var.get()) if mn_on else 0.0
        except (ValueError, AttributeError):
            mn_spacing = 0.0
        try:
            grd_on  = self.grid_var.get()
            g_lat   = float(self.grid_lat_var.get()) if grd_on else 0.0
            g_lon   = float(self.grid_lon_var.get()) if grd_on else 0.0
        except (ValueError, AttributeError):
            g_lat = g_lon = 0.0
        try:
            ca_on  = self.catchment_var.get()
            ca_mul = float(self.catchment_mul_var.get()) if ca_on else 5.0
        except (ValueError, AttributeError):
            ca_on = False; ca_mul = 5.0

        def _collect():
            """バックグラウンドスレッド: 重い I/O 処理だけ行い結果を返す"""
            result = {}
            try:
                import rasterio, numpy as np
                from matplotlib.colors import LightSource
                with rasterio.open(dem_file) as src:
                    data = src.read(1, masked=True).astype(float)
                    data = np.ma.filled(data, np.nan)
                    rb   = src.bounds
                result['data'] = data
                result['ext']  = [rb.left, rb.right, rb.bottom, rb.top]
                ls = LightSource(azdeg=315, altdeg=45)
                result['hs'] = ls.hillshade(data, vert_exag=3)
            except Exception as e:
                result['error'] = str(e)
                return result

            # water_line_core をパス解決してインポート
            import sys as _sys2
            _core_dir = str(Path(__file__).parent)
            if _core_dir not in _sys2.path:
                _sys2.path.insert(0, _core_dir)

            # ── 地理院タイル取得（プレビューベースマップ） ───────────────
            # map_layer_var の値（std/pale）をそのまま使う
            # 取得失敗時はヒルシェードにフォールバック
            _preview_layer = self.map_layer_var.get()
            if _preview_layer in ('std', 'pale') and bounds:
                try:
                    from water_line_core import fetch_gsi_tile_image
                    import numpy as _np2
                    tile_img = fetch_gsi_tile_image(bounds, zoom=14,
                                                    layer=_preview_layer)
                    result['tile_img']    = _np2.array(tile_img)
                    result['tile_bounds'] = bounds
                except Exception as e:
                    result['tile_err'] = str(e)

            # 磁北線セグメント
            if mn_spacing > 0 and bounds:
                try:
                    from water_line_core import calc_magnetic_declination, generate_mag_north_lines
                    lat_c = (bounds['north'] + bounds['south']) / 2
                    lon_c = (bounds['east']  + bounds['west'])  / 2
                    result['declination'] = calc_magnetic_declination(lat_c, lon_c)
                    result['mag_segs']    = generate_mag_north_lines(
                                               bounds, result['declination'], mn_spacing)
                except Exception as e:
                    result['mag_err'] = str(e)

            # 経緯度グリッド
            if (g_lat > 0 or g_lon > 0) and bounds:
                try:
                    from water_line_core import generate_grid_lines
                    result['grid'] = generate_grid_lines(bounds, g_lat, g_lon)
                except Exception as e:
                    result['grid_err'] = str(e)

            # 集水域オーバーレイ
            if geojson and ca_on:
                try:
                    from water_line_core import calc_watershed_overlay, get_dem_cell_size
                    dbg = geojson.get('_debug', {})
                    thr = dbg.get('threshold', 50)
                    _b4g = self.bounds if self.gsi_mask_var.get() else None
                    ov  = calc_watershed_overlay(geojson, thr, multiplier=ca_mul,
                                                 bounds_for_gsi=_b4g)
                    result['watershed_overlay'] = ov
                    result['ca_on'] = True
                except Exception as e:
                    result['ca_err'] = str(e)

            return result

        def _draw(result):
            """GUI スレッド: matplotlib 描画をすべてここで実行"""
            if 'error' in result:
                self.log(f'プレビューエラー(DEM): {result["error"]}')
                return
            if 'mag_err' in result:
                self.log(f'プレビュー警告(磁北線): {result["mag_err"]}')
            if 'grid_err' in result:
                self.log(f'プレビュー警告(グリッド): {result["grid_err"]}')
            if 'ca_err' in result:
                self.log(f'プレビュー警告(集水面積): {result["ca_err"]}')
            # acc_max の診断
            if geojson:
                _acc_vals = [f.get('properties', {}).get('acc_max', -1)
                             for f in geojson.get('features', [])[:5]]
                self.log(f'[DEBUG] acc_max 先頭5件: {_acc_vals}')
            try:
                self._ax.clear()
                self._ax.set_facecolor('#0f1623')
                self._ax.tick_params(colors='#4a6278', labelsize=7)
                for sp in self._ax.spines.values():
                    sp.set_edgecolor('#1e2d42')

                # ── ベースマップ: 地理院タイル優先、失敗時はヒルシェード ────
                ext = result['ext']
                if 'tile_img' in result and 'tile_bounds' in result:
                    tb = result['tile_bounds']
                    self._ax.imshow(
                        result['tile_img'],
                        extent=[tb['west'], tb['east'], tb['south'], tb['north']],
                        origin='upper', aspect='equal', zorder=1)
                    if 'tile_err' in result:
                        self.log(f'タイル取得警告: {result["tile_err"]}')
                else:
                    # フォールバック: ヒルシェード
                    self._ax.imshow(result['hs'], extent=ext, cmap='gray',
                                    origin='upper', aspect='equal',
                                    vmin=0, vmax=1, alpha=0.85, zorder=1)

                # ── 集水域オーバーレイ ─────────────────────────────────────
                if result.get('ca_on') and 'watershed_overlay' in result:
                    ov = result['watershed_overlay']
                    if 'error' in ov:
                        self.log(f'[DEBUG] 集水域オーバーレイエラー: {ov["error"]}')
                    elif 'rgba' in ov and 'bounds' in ov:
                        b   = ov['bounds']
                        rgba = ov['rgba']
                        n_colored = ov.get('n_colored', int((rgba[..., 3] > 0).sum()))
                        n_segs    = ov.get('n_segs', '?')
                        self.log(f'[DEBUG] 集水域: {n_colored}px着彩 '
                                 f'セグメント数={n_segs} '
                                 f'extent=[{b["lon_min"]:.4f},{b["lon_max"]:.4f},'
                                 f'{b["lat_min"]:.4f},{b["lat_max"]:.4f}]')
                        self._ax.imshow(
                            rgba,
                            extent=[b['lon_min'], b['lon_max'],
                                    b['lat_min'], b['lat_max']],
                            origin='upper', aspect='equal',
                            interpolation='nearest', zorder=2)
                elif result.get('ca_on'):
                    self.log('[DEBUG] watershed_overlay が result に無い')

                # ── 水線描画 ──────────────────────────────────────────────
                if geojson:
                    STREAM_COLOR_PREVIEW = '#1a5fa8'
                    STREAM_LW_PREVIEW    = 0.8

                    for feat in geojson.get('features', []):
                        geom  = feat.get('geometry', {})

                        def _plot(coords, c=STREAM_COLOR_PREVIEW, w=STREAM_LW_PREVIEW):
                            if len(coords) >= 2:
                                self._ax.plot([p[0] for p in coords],
                                              [p[1] for p in coords],
                                              color=c, lw=w, solid_capstyle='round',
                                              zorder=3)
                        if geom.get('type') == 'LineString':
                            _plot(geom.get('coordinates', []))
                        elif geom.get('type') == 'MultiLineString':
                            for seg in geom.get('coordinates', []):
                                _plot(seg)

                # ── GSI水線プレビュー描画 ──────────────────────────────────
                if self.gsi_mask_var.get() and geojson:
                    try:
                        from water_line_core import extract_gsi_water_lines as _egsi
                        _b = self.bounds
                        _gsi_feats_pv = _egsi({
                            'north': _b['north'], 'south': _b['south'],
                            'east':  _b['east'],  'west':  _b['west']
                        }, zoom=15)
                        for _gf in _gsi_feats_pv:
                            _gc = _gf['geometry']['coordinates']
                            if len(_gc) >= 2:
                                _gsi_color = '#cc0000' if self.debug_gsi_var.get() else '#1a5fa8'
                                self._ax.plot([p[0] for p in _gc],
                                              [p[1] for p in _gc],
                                              color=_gsi_color, lw=1.0,
                                              solid_capstyle='round', zorder=4)
                    except Exception as _ge:
                        self.log(f'[gsi_preview] {_ge}')

                # ── 用紙枠 ────────────────────────────────────────────────
                if bounds:
                    b = bounds
                    self._ax.plot(
                        [b['west'], b['east'], b['east'], b['west'], b['west']],
                        [b['south'], b['south'], b['north'], b['north'], b['south']],
                        color='#ff6b35', lw=1.2, linestyle='--', alpha=0.9)

                # ── 磁北線 ────────────────────────────────────────────────
                _title = Path(dem_file).stem
                if 'mag_segs' in result:
                    for lon1, lat1, lon2, lat2 in result['mag_segs']:
                        self._ax.plot([lon1, lon2], [lat1, lat2],
                                      color='#c80000', lw=0.7, alpha=0.8)
                    _title += f"   磁北 {result.get('declination', 0):+.2f}°"

                # ── 経緯度グリッド ─────────────────────────────────────────
                if 'grid' in result:
                    grid = result['grid']
                    for lat_v, lon_w, lon_e in grid['lat_lines']:
                        self._ax.plot([lon_w, lon_e], [lat_v, lat_v],
                                      color='#5050c8', lw=0.5, alpha=0.7)
                    for lon_v, lat_s, lat_n in grid['lon_lines']:
                        self._ax.plot([lon_v, lon_v], [lat_s, lat_n],
                                      color='#5050c8', lw=0.5, alpha=0.7)

                self._ax.set_title(_title, color='#7ec8e3', fontsize=8, pad=4)
                self._fig.tight_layout(pad=0.5)
                self._canvas_mpl.draw()
                self._switch_tab('map')

                # 集水面積統計ラベルを更新
                if 'ca_stats' in result:
                    st = result['ca_stats']
                    if st['max_km2'] > 0:
                        txt = (f"集水面積  中央値 {st['median']:.2f} km²  "
                               f"75%ile {st['p75']:.2f}  最大 {st['max_km2']:.1f} km²")
                        self.catchment_stats_label.config(text=txt)
                    else:
                        self.catchment_stats_label.config(text='集水面積: データなし')
                if 'ca_err' in result:
                    self.log(f'プレビュー警告(集水面積): {result["ca_err"]}')

            except Exception as e:
                import traceback
                self.log(f'プレビュー描画エラー: {traceback.format_exc()}')

        def _bg():
            result = _collect()
            self.root.after(0, lambda: _draw(result))

        threading.Thread(target=_bg, daemon=True).start()

    # ── 設定 保存/読込 ────────────────────────────────────────────────────────
    def _config_defaults(self):
        return {'dem_file': '', 'threshold': '300', 'output_dir': 'output',
                'paper': 'A4', 'map_layer': 'std',
                'mag_north': True, 'mag_north_spacing': '40',
                'grid': False, 'grid_lat': '0.05', 'grid_lon': '0.05',
                'catchment': False, 'catchment_mul': '5',
                'gsi_mask': False, 'debug_gsi': False}

    def _load_settings(self):
        cfg = self._config_defaults()
        if self._config_path.exists():
            try:
                import json
                cfg.update(json.loads(self._config_path.read_text(encoding='utf-8')))
            except Exception:
                pass
        self.threshold_var.set(cfg['threshold'])
        self.output_dir_var.set(cfg['output_dir'])
        self.paper_var.set(cfg['paper'])
        self.map_layer_var.set(cfg['map_layer'])
        self.mag_north_var.set(bool(cfg['mag_north']))
        self.mag_north_spacing_var.set(cfg['mag_north_spacing'])
        self.grid_var.set(bool(cfg['grid']))
        self.grid_lat_var.set(cfg['grid_lat'])
        self.grid_lon_var.set(cfg['grid_lon'])
        self.catchment_var.set(False)  # 起動時は常にOFF（安全のため）
        self.gsi_mask_var.set(bool(cfg.get('gsi_mask', False)))
        self.debug_gsi_var.set(bool(cfg.get('debug_gsi', False)))
        self.catchment_mul_var.set(cfg.get('catchment_mul', '5'))
        if cfg['dem_file'] and Path(cfg['dem_file']).exists():
            self._set_dem_file(cfg['dem_file'], save=False)

    def _save_settings(self):
        import json
        cfg = {
            'dem_file':   self.dem_file or '',
            'threshold':  self.threshold_var.get(),
            'output_dir': self.output_dir_var.get(),
            'paper':      self.paper_var.get(),
            'map_layer':  self.map_layer_var.get(),
            'mag_north':         self.mag_north_var.get(),
            'mag_north_spacing': self.mag_north_spacing_var.get(),
            'grid':              self.grid_var.get(),
            'grid_lat':          self.grid_lat_var.get(),
            'grid_lon':          self.grid_lon_var.get(),
            'catchment':         self.catchment_var.get(),
            'catchment_mul':     self.catchment_mul_var.get(),
            'gsi_mask':          self.gsi_mask_var.get(),
            'debug_gsi':         self.debug_gsi_var.get(),
        }
        try:
            self._config_path.write_text(
                json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            pass

    def _on_overlay_toggle(self):
        """磁北線・経緯度線トグル変更時にプレビューを更新"""
        if self.dem_file:
            self._update_map_preview()

    def _on_close(self):
        self._save_settings()
        self.root.destroy()

    # ── ファイル選択 ──────────────────────────────────────────────────────────
    def _select_file(self):
        path = filedialog.askopenfilename(
            title='GeoTIFF を選択',
            filetypes=[('GeoTIFF', '*.tif *.tiff'), ('すべて', '*.*')])
        if path:
            self._set_dem_file(path)

    def _browse_output(self):
        d = filedialog.askdirectory(title='出力先フォルダ')
        if d:
            self.output_dir_var.set(d)

    def _set_dem_file(self, path: str, save: bool = True):
        self.dem_file = path
        p = Path(path)
        self.file_label.config(text=p.name, foreground='black')
        # DEM 情報を非同期で取得
        def _load():
            try:
                from water_line_core import get_dem_info
                info = get_dem_info(path)
                if 'error' not in info:
                    msg = (f"標高: {info['min_elev']:.0f}〜{info['max_elev']:.0f} m  "
                           f"({info['width']}×{info['height']} px)")
                    self.root.after(0, lambda: self.dem_info_label.config(text=msg))
                    self.bounds = {
                        'west': info['west'], 'south': info['south'],
                        'east': info['east'], 'north': info['north'],
                    }
                self.root.after(0, self._update_map_preview)
            except Exception:
                pass
        threading.Thread(target=_load, daemon=True).start()
        if save:
            self._save_settings()
        self.log(f'DEM 読込: {p.name}')

    # ── 水線計算 ──────────────────────────────────────────────────────────────
    def _calc_streams(self):
        if not self.dem_file:
            messagebox.showwarning('警告', 'DEM ファイルを選択してください。')
            return
        try:
            threshold = int(self.threshold_var.get())
        except ValueError:
            messagebox.showwarning('警告', '流積閾値は整数で入力してください。')
            return
        try:
            max_trace_px = int(self.gap_px_var.get())
            max_trace_px = max(1, min(max_trace_px, 500))
        except (ValueError, AttributeError):
            max_trace_px = 50

        self.btn_calc.config(state='disabled')
        self.log(f'\n=== 水線計算開始 (閾値: {threshold}, 追跡: {max_trace_px}px) ===')
        self._set_progress('開始...', 1)

        def _progress(step: str, pct: int):
            self.root.after(0, lambda s=step, p=pct: self._set_progress(s, p))


        def _run():
            try:
                from water_line_core import calc_streams
            except ImportError as e:
                self.root.after(0, lambda: messagebox.showerror(
                    'エラー', f'water_line_core が読み込めません:\n{e}'))
                self.root.after(0, lambda: self.btn_calc.config(state='normal'))
                return
            try:
                geojson = calc_streams(self.dem_file, threshold=threshold,
                                       max_trace_px=max_trace_px,
                                       progress_callback=_progress)
                self.geojson = geojson
                n = len(geojson.get('features', []))
                self.root.after(0, lambda: self._on_streams_done(n))
            except ImportError as e:
                msg = str(e)
                self.root.after(0, lambda: messagebox.showerror(
                    'エラー',
                    f'依存ライブラリが不足しています:\n{msg}\n\n'
                    'pip install pysheds scikit-image'))
                self.root.after(0, lambda: self.btn_calc.config(state='normal'))
                self.root.after(0, lambda: self._set_progress('エラー', 0))
            except Exception as e:
                import traceback
                self.log(f'エラー: {traceback.format_exc()}')
                self.root.after(0, lambda: self.btn_calc.config(state='normal'))
                self.root.after(0, lambda: self._set_progress('エラー', 0))

        threading.Thread(target=_run, daemon=True).start()

    def _on_streams_done(self, n_features: int):
        self.btn_calc.config(state='normal')
        self._set_progress('水線計算完了', 100)
        self.stream_info_label.config(text=f'{n_features} フィーチャー抽出')
        self.log(f'水線計算完了: {n_features} フィーチャー')
        # 診断ログ
        if self.geojson:
            dbg = self.geojson.get('_debug', {})
            if dbg:
                engine = dbg.get('engine', '')
                if engine.startswith('PlanCurv'):
                    self.log(f'[DEBUG] engine={engine} '
                             f'features={dbg.get("n_features",0)} '
                             f'valley_pct={dbg.get("valley_pct","?")}% '
                             f'plan_curv_thr={dbg.get("plan_curv_thr","?")} '
                             f'threshold={dbg.get("threshold",0)}')
                elif 'TPI' in engine or 'D8' in engine:
                    self.log(f'[DEBUG] engine={engine} '
                             f'features={dbg.get("n_features",0)} '
                             f'removed={dbg.get("n_removed",0)} '
                             f'threshold={dbg.get("threshold",0)}')
                elif engine.startswith('WBT'):
                    self.log(f'[DEBUG] engine={engine} '
                             f'TWI範囲={dbg.get("twi_range","?")} '
                             f'閾値={dbg.get("twi_thr","?")} '
                             f'features={dbg.get("n_features",0)}')
                else:
                    self.log(f'[DEBUG] 抽出: {dbg.get("n_raw",0)} → '
                             f'フィルタ後: {dbg.get("n_kept",0)} '
                             f'(除去: {dbg.get("n_removed",0)}, '
                             f'acc_floor={dbg.get("acc_floor",0)})')
        self.catchment_stats_label.config(text='集水面積を計算中...')
        self._update_map_preview()

    # ── PDF 生成 ──────────────────────────────────────────────────────────────
    def _generate_pdf(self):
        if not self.dem_file:
            messagebox.showwarning('警告', 'DEM ファイルを選択してください。')
            return
        if not self.geojson:
            messagebox.showwarning('警告', '先に「水線を計算」を実行してください。')
            return
        if not self.bounds:
            messagebox.showwarning('警告', 'DEM の範囲情報が取得できていません。')
            return

        output_dir = Path(self.output_dir_var.get())
        output_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = output_dir / 'water_line_map.pdf'

        self.log(f'\n=== PDF 生成開始 ===')
        self._set_progress('PDF 生成中...', 5)

        def _run():
            try:
                from water_line_core import generate_pdf
                try:
                    _mn_spacing = float(self.mag_north_spacing_var.get()) if self.mag_north_var.get() else 0.0
                except ValueError:
                    _mn_spacing = 0.0
                try:
                    _g_lat = float(self.grid_lat_var.get()) if self.grid_var.get() else 0.0
                    _g_lon = float(self.grid_lon_var.get()) if self.grid_var.get() else 0.0
                except ValueError:
                    _g_lat = _g_lon = 0.0
                try:
                    _ca_mul = float(self.catchment_mul_var.get()) if self.catchment_var.get() else 0.0
                except ValueError:
                    _ca_mul = 0.0
                # 集水域オーバーレイ（ON時のみ計算）
                _watershed_ov = None
                if _ca_mul > 0 and self.geojson:
                    try:
                        from water_line_core import calc_watershed_overlay
                        dbg = self.geojson.get('_debug', {})
                        thr = dbg.get('threshold', 50)
                        _b4g2 = self.bounds if self.gsi_mask_var.get() else None
                        _watershed_ov = calc_watershed_overlay(
                            self.geojson, thr, multiplier=_ca_mul,
                            bounds_for_gsi=_b4g2)
                    except Exception:
                        pass
                generate_pdf(
                    dem_path             = self.dem_file,
                    geojson              = self.geojson,
                    bounds               = self.bounds,
                    output_path          = str(pdf_path),
                    paper                = self.paper_var.get(),
                    map_layer            = self.map_layer_var.get(),
                    mag_north_spacing_mm = _mn_spacing,
                    grid_lat_interval    = _g_lat,
                    grid_lon_interval    = _g_lon,
                    dem_path_for_cell    = self.dem_file,
                    include_watershed    = self.catchment_var.get(),
                    watershed_multiplier = float(self.catchment_mul_var.get()) if self.catchment_var.get() else 5.0,
                    use_gsi_mask         = self.gsi_mask_var.get(),
                    debug_gsi_red        = self.debug_gsi_var.get(),
                    progress_callback    = lambda step, pct:
                        self.root.after(0, lambda s=step, p=pct: self._set_progress(s, p)),
                )
                self.root.after(0, lambda: self._on_pdf_done(pdf_path))
            except ImportError as e:
                self.root.after(0, lambda: messagebox.showerror(
                    'エラー',
                    f'必要なライブラリが不足しています:\n{e}\n\n'
                    'pip install reportlab svglib Pillow requests --break-system-packages'))
            except Exception as e:
                import traceback
                msg = traceback.format_exc()
                self.log(f'エラー:\n{msg}')
                self.root.after(0, lambda: self._set_progress('エラー', 0))

        threading.Thread(target=_run, daemon=True).start()

    def _on_pdf_done(self, pdf_path: Path):
        self._set_progress('PDF 生成完了', 100)
        self.log(f'PDF 生成完了: {pdf_path}')
        if messagebox.askyesno('完了', f'PDF を生成しました。\n{pdf_path}\n\n開きますか？'):
            webbrowser.open(f'file://{pdf_path.absolute()}')
        # ダイアログで canvas が消えるので再描画
        if self.dem_file:
            self._update_map_preview()

    # ── Flask サーバー（地図選択） ────────────────────────────────────────────
    def _start_map_server(self):
        if not FLASK_AVAILABLE:
            messagebox.showerror('エラー',
                'flask がインストールされていません。\n'
                'pip install flask --break-system-packages')
            return

        if self._flask_running:
            webbrowser.open(f'http://localhost:{MAP_SERVER_PORT}')
            return

        try:
            from download_dem import create_geotiff
        except ImportError:
            messagebox.showerror('エラー',
                'download_dem.py が見つかりません。\n同じフォルダに配置してください。')
            return

        template_dir = get_resource_dir() / 'templates'
        flask_app = Flask(__name__,
                          template_folder=str(template_dir),
                          root_path=str(get_resource_dir()))
        flask_app.logger.disabled = True
        import logging
        logging.getLogger('werkzeug').setLevel(logging.ERROR)

        jobs = {}

        @flask_app.route('/')
        def index():
            html_path = get_resource_dir() / 'templates' / 'water_map_viewer.html'
            return html_path.read_text(encoding='utf-8')

        @flask_app.route('/api/download_dem', methods=['POST'])
        def api_download_dem():
            data = request.json
            try:
                north = float(data['north']); south = float(data['south'])
                east  = float(data['east']);  west  = float(data['west'])
            except Exception as e:
                return jsonify(success=False, error=str(e)), 400

            job_id   = str(uuid.uuid4())
            area     = abs(north - south) * abs(east - west)
            zoom     = 13 if area > 0.1 else 14
            out_dir  = get_base_dir() / 'dem_downloads'
            out_dir.mkdir(exist_ok=True)
            fname    = f'dem_N{north:.3f}_S{south:.3f}_E{east:.3f}_W{west:.3f}.tif'
            out_file = out_dir / fname
            jobs[job_id] = dict(status='processing', progress=0,
                                output_file=str(out_file), error=None)

            def run():
                try:
                    def on_progress(done, total):
                        jobs[job_id]['progress'] = int(done / total * 100)
                    ok = create_geotiff(south, north, west, east, str(out_file),
                                       zoom=zoom, skip_confirm=True, max_workers=15,
                                       progress_callback=on_progress)
                    jobs[job_id]['status']   = 'completed' if ok else 'failed'
                    jobs[job_id]['progress'] = 100
                    if not ok:
                        jobs[job_id]['error'] = '有効なデータが取得できませんでした'
                except Exception as e:
                    jobs[job_id]['status'] = 'failed'
                    jobs[job_id]['error']  = str(e)

            threading.Thread(target=run, daemon=True).start()
            return jsonify(success=True, job_id=job_id)

        @flask_app.route('/api/job_status/<job_id>')
        def api_job_status(job_id):
            if job_id not in jobs:
                return jsonify(success=False, error='not found'), 404
            j = jobs[job_id]
            return jsonify(success=True, status=j['status'],
                           progress=j.get('progress', 0), error=j.get('error'))

        @flask_app.route('/api/load_in_gui/<job_id>', methods=['POST'])
        def api_load_in_gui(job_id):
            if job_id not in jobs or jobs[job_id]['status'] != 'completed':
                return jsonify(success=False, error='未完了またはジョブ不明'), 400
            fp = jobs[job_id]['output_file']
            if not Path(fp).exists():
                return jsonify(success=False, error='ファイルが見つかりません'), 404
            # ブラウザから paper と bounds を受け取る
            data   = request.get_json(silent=True) or {}
            paper  = data.get('paper', None)
            bounds = data.get('bounds', None)
            self.root.after(0, lambda: self._on_dem_ready(fp, paper=paper, bounds=bounds))
            return jsonify(success=True)

        threading.Thread(
            target=lambda: flask_app.run(host='127.0.0.1', port=MAP_SERVER_PORT,
                                         debug=False, use_reloader=False),
            daemon=True).start()
        self._flask_running = True

        def _open():
            import time; time.sleep(0.8)
            webbrowser.open(f'http://localhost:{MAP_SERVER_PORT}')
        threading.Thread(target=_open, daemon=True).start()
        self.log(f'地図サーバー起動: http://localhost:{MAP_SERVER_PORT}')

    def _on_dem_ready(self, filepath: str, paper: str = None, bounds: dict = None):
        self._set_dem_file(filepath)
        # ブラウザから用紙サイズが送られてきた場合は GUI に反映
        if paper:
            paper_map = {'A4': 'A4', 'A4L': 'A4 横', 'A3': 'A3', 'A3L': 'A3 横'}
            self.paper_var.set(paper_map.get(paper, 'A4'))
        # 用紙枠の正確な bounds を保存（PDF 生成で使用）
        if bounds:
            self.bounds = bounds
            self.log(f'用紙枠 bounds: N{bounds["north"]:.4f} S{bounds["south"]:.4f} '
                     f'E{bounds["east"]:.4f} W{bounds["west"]:.4f}')
        self.log('DEM 取得完了 → 水線計算ボタンで水線を生成してください。')

    # ── ユーティリティ ────────────────────────────────────────────────────────
    def log(self, msg: str):
        self.log_text.insert(tk.END, msg + '\n')
        self.log_text.see(tk.END)

    def _set_progress(self, label: str, pct: int):
        self.progress_var.set(pct)
        self.progress_label.config(text=label)
        if 0 < pct < 100:
            self.progress_bar.config(style='Active.Horizontal.TProgressbar')
            self.progress_label.config(foreground='#1a4f7a')
        else:
            self.progress_bar.config(style='Idle.Horizontal.TProgressbar')
            self.progress_label.config(foreground='gray')
        self.root.update_idletasks()


# ─────────────────────────────────────────────────────────────────────────────
def main():
    root = tk.Tk()
    app  = WaterLineApp(root)
    root.mainloop()


if __name__ == '__main__':
    main()
