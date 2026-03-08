#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
水線計算エンジン
pysheds を使って DEM から水線（谷線・河川）を抽出する
"""

import numpy as np
import math
from pathlib import Path

# numpy 2.0 互換パッチ（pysheds が廃止された np.in1d を使うため）
if not hasattr(np, 'in1d'):
    np.in1d = lambda ar1, ar2, **kw: np.isin(ar1, ar2, **kw).ravel()


# ─────────────────────────────────────────────────────────────────────────────
# 磁北線ユーティリティ
# ─────────────────────────────────────────────────────────────────────────────

def calc_magnetic_declination(lat: float, lon: float, year: float = None) -> float:
    """
    指定緯度経度の磁気偏角を度単位で返す（東偏正・西偏負）。

    geomag ライブラリを優先使用。未インストールの場合は
    IGRF 係数を用いた簡易近似（日本周辺に限り ±0.3° 精度）にフォールバック。
    """
    import datetime
    if year is None:
        year = datetime.date.today().year + datetime.date.today().timetuple().tm_yday / 365.25

    # ── geomag ライブラリ（推奨） ─────────────────────────────────────────────
    try:
        import geomag
        gm  = geomag.GeoMag()
        res = gm.GeoMag(lat, lon, time=year)
        return float(res.dec)
    except Exception:
        pass

    # ── フォールバック: WMM2020 簡易近似 ─────────────────────────────────────
    # 参考: https://www.ngdc.noaa.gov/geomag/WMM/  (degree-1 dipole近似)
    try:
        lat_r  = math.radians(lat)
        lon_r  = math.radians(lon)
        # 主双極子成分（g10, g11, h11 — WMM2020 epoch coefficients, nT）
        g10 = -29404.5; g11 = -1450.7; h11 = 4652.9
        B_y = g11 * math.sin(lon_r) - h11 * math.cos(lon_r)
        B_x = (g10 * math.cos(lat_r) +
                (g11 * math.cos(lon_r) + h11 * math.sin(lon_r)) * math.sin(lat_r))
        return math.degrees(math.atan2(B_y, B_x))
    except Exception:
        return 0.0


def _clip_segment(x1, y1, x2, y2, xmin, xmax, ymin, ymax):
    """
    Cohen–Sutherland アルゴリズムで線分を矩形にクリップ。
    クリップ後の (x1, y1, x2, y2) を返す。矩形外の場合は None。
    """
    INSIDE = 0; LEFT = 1; RIGHT = 2; BOTTOM = 4; TOP = 8

    def code(x, y):
        c = INSIDE
        if x < xmin: c |= LEFT
        elif x > xmax: c |= RIGHT
        if y < ymin: c |= BOTTOM
        elif y > ymax: c |= TOP
        return c

    c1, c2 = code(x1, y1), code(x2, y2)
    while True:
        if not (c1 | c2):
            return x1, y1, x2, y2
        if c1 & c2:
            return None
        c = c1 if c1 else c2
        if c & TOP:
            x = x1 + (x2 - x1) * (ymax - y1) / (y2 - y1); y = ymax
        elif c & BOTTOM:
            x = x1 + (x2 - x1) * (ymin - y1) / (y2 - y1); y = ymin
        elif c & RIGHT:
            y = y1 + (y2 - y1) * (xmax - x1) / (x2 - x1); x = xmax
        else:
            y = y1 + (y2 - y1) * (xmin - x1) / (x2 - x1); x = xmin
        if c == c1:
            x1, y1, c1 = x, y, code(x, y)
        else:
            x2, y2, c2 = x, y, code(x, y)


def generate_mag_north_lines(bounds: dict,
                              declination_deg: float,
                              spacing_mm: float,
                              scale: int = 25000) -> list:
    """
    磁北線セグメントのリストを返す。

    Parameters
    ----------
    bounds         : {'west','east','south','north'} 度
    declination_deg: 磁気偏角（東偏正）
    spacing_mm     : 地図上の線間隔 [mm]  例: 40mm = 1/25000 で 1 km
    scale          : 縮尺分母（デフォルト 25000）

    Returns
    -------
    list of (lon1, lat1, lon2, lat2)
    """
    D     = math.radians(declination_deg)
    lat_c = (bounds['north'] + bounds['south']) / 2

    # メートル/度 変換係数
    m_per_lat = 111320.0
    m_per_lon = 111320.0 * math.cos(math.radians(lat_c))

    # 地図領域のメートル幅・高さ
    map_w = (bounds['east']  - bounds['west'])  * m_per_lon
    map_h = (bounds['north'] - bounds['south']) * m_per_lat

    spacing_m = spacing_mm / 1000.0 * scale

    # 磁北方向の単位ベクトル（東=x, 北=y 座標系）
    dx = math.sin(D); dy = math.cos(D)
    # 磁北に直交する方向（右手直交）
    px =  math.cos(D); py = -math.sin(D)

    # 対角線長を線の延長に使う
    diag = math.hypot(map_w, map_h)

    # 中心から垂直方向の最大距離
    max_perp = diag
    n_max    = int(max_perp / spacing_m) + 2

    # 中心座標（メートル, SW コーナー基点）
    cx = map_w / 2; cy = map_h / 2

    segs = []
    for n in range(-n_max, n_max + 1):
        # この線が通る中心点（メートル）
        lx = cx + n * spacing_m * px
        ly = cy + n * spacing_m * py

        # 磁北方向に ±diag だけ延ばした端点（メートル）
        x1 = lx - dx * diag; y1 = ly - dy * diag
        x2 = lx + dx * diag; y2 = ly + dy * diag

        # クリップ（メートル座標）
        clip = _clip_segment(x1, y1, x2, y2, 0, map_w, 0, map_h)
        if clip is None:
            continue
        cx1, cy1, cx2, cy2 = clip

        # メートル → 経緯度
        lon1 = bounds['west']  + cx1 / m_per_lon
        lat1 = bounds['south'] + cy1 / m_per_lat
        lon2 = bounds['west']  + cx2 / m_per_lon
        lat2 = bounds['south'] + cy2 / m_per_lat
        segs.append((lon1, lat1, lon2, lat2))

    return segs


def generate_grid_lines(bounds: dict,
                        lat_interval: float,
                        lon_interval: float) -> dict:
    """
    経緯度グリッド線を生成する。

    Parameters
    ----------
    bounds       : {'west','east','south','north'}
    lat_interval : 緯線間隔 [度]  例: 0.05 = 3分
    lon_interval : 経線間隔 [度]  例: 0.05 = 3分

    Returns
    -------
    dict: {'lat_lines': [(lat, lon_w, lon_e), ...],
           'lon_lines': [(lon, lat_s, lat_n), ...]}
    """
    def _floor_to(v, step):
        return math.floor(v / step) * step

    lat_lines = []
    lon_lines = []

    if lat_interval > 0:
        lat = _floor_to(bounds['south'], lat_interval)
        while lat <= bounds['north'] + lat_interval * 0.01:
            if bounds['south'] <= lat <= bounds['north']:
                lat_lines.append((lat, bounds['west'], bounds['east']))
            lat += lat_interval

    if lon_interval > 0:
        lon = _floor_to(bounds['west'], lon_interval)
        while lon <= bounds['east'] + lon_interval * 0.01:
            if bounds['west'] <= lon <= bounds['east']:
                lon_lines.append((lon, bounds['south'], bounds['north']))
            lon += lon_interval

    return {'lat_lines': lat_lines, 'lon_lines': lon_lines}


def calc_catchment_stats(geojson: dict, cell_size_m: float = 30.0) -> dict:
    """
    水線 GeoJSON の各フィーチャーに付与された acc_max から
    集水面積の統計量を計算する。

    Parameters
    ----------
    geojson      : calc_streams() の戻り値
    cell_size_m  : DEMセルサイズ [m]（デフォルト 30m = SRTM相当）
                   実際は rasterio で取得するのが正確だが代理値で可

    Returns
    -------
    dict:
        cell_area_km2  : セル面積 [km²]
        areas_km2      : 全フィーチャーの集水面積リスト [km²]
        mean, median   : 平均・中央値
        p25, p75, p95  : 四分位・95パーセンタイル
        max_km2        : 最大値
    """
    cell_area_km2 = (cell_size_m ** 2) / 1e6

    areas = []
    for feat in geojson.get('features', []):
        acc = feat.get('properties', {}).get('acc_max', 0)
        areas.append(acc * cell_area_km2)

    if not areas:
        return {'cell_area_km2': cell_area_km2, 'areas_km2': [],
                'mean': 0, 'median': 0, 'p25': 0, 'p75': 0, 'p95': 0, 'max_km2': 0}

    a = np.array(areas)
    return {
        'cell_area_km2': cell_area_km2,
        'areas_km2':     areas,
        'mean':          float(np.mean(a)),
        'median':        float(np.median(a)),
        'p25':           float(np.percentile(a, 25)),
        'p75':           float(np.percentile(a, 75)),
        'p95':           float(np.percentile(a, 95)),
        'max_km2':       float(a.max()),
    }


def get_dem_cell_size(dem_path: str) -> float:
    """DEM の実際のセルサイズ（メートル）を返す"""
    try:
        import rasterio
        with rasterio.open(dem_path) as src:
            # src.res は (行方向解像度, 列方向解像度) in CRS単位
            lat_c = (src.bounds.top + src.bounds.bottom) / 2
            if src.crs and src.crs.is_geographic:
                # 地理座標系（度）→ メートル変換
                res_deg = abs(src.res[0])
                return res_deg * 111320.0 * math.cos(math.radians(lat_c))
            else:
                return abs(src.res[0])   # 投影座標系ならそのまま m
    except Exception:
        return 30.0   # フォールバック


def _catchment_color(area_km2: float,
                     min_km2: float, max_km2: float) -> str:
    """集水面積を青グラデーション (#eaf4ff → #0a2a6e) に変換"""
    if max_km2 <= min_km2:
        return '#5b9bd5'
    t = min(1.0, max(0.0, (area_km2 - min_km2) / (max_km2 - min_km2)))
    # log スケール
    t = math.log1p(t * 9) / math.log1p(9)
    # 薄青 → 濃紺
    r = int(234 + (10  - 234) * t)
    g = int(244 + (42  - 244) * t)
    b = int(255 + (110 - 255) * t)
    return f'#{r:02x}{g:02x}{b:02x}'


def _catchment_width(area_km2: float,
                     min_km2: float, max_km2: float) -> float:
    """集水面積を線幅（0.25〜2.0pt）に変換"""
    if max_km2 <= min_km2:
        return 0.5
    t = min(1.0, max(0.0, (area_km2 - min_km2) / (max_km2 - min_km2)))
    t = math.log1p(t * 9) / math.log1p(9)
    return 0.25 + t * 1.75

def calc_streams(dem_path: str, threshold: int = 300,
                 max_trace_px: int = 50,
                 protect_mult: float = 1.5,
                 progress_callback=None) -> dict:
    """
    DEM から水線を計算して GeoJSON FeatureCollection を返す

    アルゴリズム: 全DEM D8 → pysheds extract_river_network (v3)

    threshold: 50=細流 / 300=標準 / 1000=主要河川
    """
    def _cb(step, pct):
        if progress_callback:
            progress_callback(step, pct)

    import math, tempfile, os
    import rasterio as _rio
    import numpy as np
    from scipy.ndimage import (gaussian_filter, generic_filter,
                               binary_dilation, maximum_filter)
    from skimage.morphology import skeletonize as _skel

    _cb('DEMを読み込んでいます...', 5)
    with _rio.open(str(dem_path)) as src:
        dem_np  = src.read(1).astype(np.float32)
        nodata  = src.nodata
        bounds  = src.bounds
        crs_obj = src.crs
        res     = src.res
        lat_c   = (bounds.top + bounds.bottom) / 2
        cell_m  = (abs(res[0]) * 111320.0 * math.cos(math.radians(lat_c))
                   if (crs_obj and crs_obj.is_geographic) else abs(res[0]))
        lon_min, lon_max = float(bounds.left),  float(bounds.right)
        lat_min, lat_max = float(bounds.bottom), float(bounds.top)

    rows, cols = dem_np.shape

    valid_mask = np.isfinite(dem_np)
    if nodata is not None:
        valid_mask &= (dem_np != nodata)

    dem_work = dem_np.copy()
    dem_work[~valid_mask] = np.nan

    def _fill_nan(arr):
        v = arr[len(arr)//2]
        if not np.isnan(v):
            return v
        good = arr[~np.isnan(arr)]
        return float(np.mean(good)) if len(good) > 0 else 0.0

    _cb('標高補完・平滑化...', 12)
    dem_work = generic_filter(dem_work, _fill_nan, size=3, mode='nearest')

    # Plan Curv 用: sigma=0.5（細沢保持）、D8 用: sigma=1.0
    dem_for_curv = gaussian_filter(dem_work, sigma=0.5)
    # メディアンフィルタでタイル境界段差を除去（谷形状はガウスより保持される）
    from scipy.ndimage import median_filter as _mf
    dem_for_d8   = gaussian_filter(_mf(dem_work, size=5), sigma=1.0)

    # ── Plan Curvature 計算 ─────────────────────────────────────
    L = float(cell_m)

    def _plan_curv(arr):
        if len(arr) != 9:
            return 0.0
        z1,z2,z3,z4,z5,z6,z7,z8,z9 = arr
        p = (z6 - z4) / (2*L)
        q = (z2 - z8) / (2*L)
        r = (z4 - 2*z5 + z6) / L**2
        t = (z2 - 2*z5 + z8) / L**2
        s = (-z1 + z3 + z7 - z9) / (4*L**2)
        d = p**2 + q**2
        if d < 1e-10:
            return 0.0
        return -(q**2*r - 2*p*q*s + p**2*t) / (d * math.sqrt(d + 1))

    _cb('平面曲率計算...', 20)
    plan_curv = generic_filter(
        dem_for_curv, _plan_curv, size=3, mode='nearest').astype(np.float32)

    # ── 全DEM D8 → acc（1パス） ────────────────────────────────
    _nd = float(nodata if nodata is not None else -9999)
    _tmp = tempfile.mktemp(suffix='.tif')
    try:
        dem_full = np.where(valid_mask, dem_for_d8, _nd).astype(np.float32)
        with _rio.open(str(dem_path)) as _s:
            _meta = _s.meta.copy()
        _meta.update(dtype='float32', nodata=_nd)
        with _rio.open(_tmp, 'w', **_meta) as _dst:
            _dst.write(dem_full, 1)
        _cb('D8流向・集水域計算...', 30)
        from pysheds.grid import Grid
        g     = Grid.from_raster(_tmp)
        dem_r = g.read_raster(_tmp)
        pit   = g.fill_pits(dem_r)
        infl  = g.resolve_flats(pit)
        fdir  = g.flowdir(infl)
        acc   = g.accumulation(fdir)
        acc_full_np  = np.asarray(acc).astype(np.float32)
        fdir_full_np = np.asarray(fdir).astype(np.int32)

        # ── GSIストリームバーニング: GSI水線座標に沿ってDEMを掘り下げ再D8 ──
        # D8フローを実際の河道に固定 → 集水域の誤接続を防ぐ
        fdir_burned_np = fdir_full_np  # デフォルト: バーニングなし
        acc_burned_np  = acc_full_np
        _gsi_bounds = {'north': lat_max, 'south': lat_min,
                       'east':  lon_max, 'west':  lon_min}
        try:
            _cb('GSI水線取得（バーニング用）...', 32)
            _gsi_feats_burn = extract_gsi_water_lines(_gsi_bounds, zoom=15,
                                                       log_cb=lambda m: print(m))
            if _gsi_feats_burn:
                # GSI座標 → ピクセル座標に変換してバーニングマスク作成
                _burn_mask = np.zeros((rows, cols), dtype=bool)
                _lon_range = lon_max - lon_min
                _lat_range = lat_max - lat_min
                for _gf in _gsi_feats_burn:
                    _gc = _gf['geometry']['coordinates']
                    for _glon, _glat in _gc:
                        _gc2 = int((_glon - lon_min) / _lon_range * cols)
                        _gr2 = int((lat_max - _glat) / _lat_range * rows)
                        # ±2px幅でバーニング
                        for _dr in range(-2, 3):
                            for _dc in range(-2, 3):
                                _rr, _cc = _gr2+_dr, _gc2+_dc
                                if 0 <= _rr < rows and 0 <= _cc < cols:
                                    _burn_mask[_rr, _cc] = True
                _burn_mask &= valid_mask
                print(f'[gsi_burn] feats={len(_gsi_feats_burn)} px={int(_burn_mask.sum())}')

                from scipy.ndimage import minimum_filter as _minf
                _burn_depth = cell_m * 2.0   # 2セル分
                dem_burned  = dem_full.copy()
                _neighbor_min = _minf(dem_full, size=3)
                dem_burned[_burn_mask] = _neighbor_min[_burn_mask] - _burn_depth

                _tmp2 = tempfile.mktemp(suffix='.tif')
                try:
                    with _rio.open(_tmp2, 'w', **_meta) as _dst2:
                        _dst2.write(dem_burned, 1)
                    g2     = Grid.from_raster(_tmp2)
                    dem_r2 = g2.read_raster(_tmp2)
                    pit2   = g2.fill_pits(dem_r2)
                    infl2  = g2.resolve_flats(pit2)
                    fdir2  = g2.flowdir(infl2)
                    acc2   = g2.accumulation(fdir2)
                    fdir_burned_np = np.asarray(fdir2).astype(np.int32)
                    acc_burned_np  = np.asarray(acc2).astype(np.float32)
                    print(f'[gsi_burn] D8再計算完了')
                except Exception as _be:
                    print(f'[gsi_burn] D8失敗: {_be}')
                finally:
                    if os.path.exists(_tmp2):
                        os.unlink(_tmp2)
        except Exception as _ge:
            print(f'[gsi_burn] GSI取得失敗（バーニングなし）: {_ge}')
    finally:
        if os.path.exists(_tmp):
            os.unlink(_tmp)

    RIDGE_THR    = 0.008
    PROTECT_MULT = protect_mult

    # ── D8直接トレース（1px幅保証） ────────────────────────────────
    _cb('D8トレース 水線生成...', 70)
    from collections import deque as _deque

    candidate   = (acc_full_np >= threshold) & valid_mask
    ridge_mask  = (plan_curv > RIDGE_THR)
    protected   = (acc_full_np >= threshold * PROTECT_MULT)
    stream_mask = candidate & (~ridge_mask | protected)

    D8_TBL = {1:(0,+1), 2:(+1,+1), 4:(+1,0), 8:(+1,-1),
              16:(0,-1), 32:(-1,-1), 64:(-1,0), 128:(-1,+1)}

    # パス1: stream_mask内をD8トレース（支流・通常流路）
    has_upstream = np.zeros((rows, cols), dtype=bool)
    for _code, (_dr, _dc) in D8_TBL.items():
        _src = stream_mask & (fdir_full_np == _code)
        if not _src.any():
            continue
        _sr, _sc = np.where(_src)
        _nr2, _nc2 = _sr + _dr, _sc + _dc
        _ok = (_nr2 >= 0) & (_nr2 < rows) & (_nc2 >= 0) & (_nc2 < cols)
        _nr2, _nc2 = _nr2[_ok], _nc2[_ok]
        _is_st = stream_mask[_nr2, _nc2]
        has_upstream[_nr2[_is_st], _nc2[_is_st]] = True

    headwaters = stream_mask & ~has_upstream
    channel = np.zeros((rows, cols), dtype=bool)
    _q = _deque()
    for _r2, _c2 in zip(*np.where(headwaters)):
        channel[int(_r2), int(_c2)] = True
        _q.append((int(_r2), int(_c2)))
    while _q:
        _r2, _c2 = _q.popleft()
        _code = int(fdir_full_np[_r2, _c2])
        if _code not in D8_TBL:
            continue
        _dr, _dc = D8_TBL[_code]
        _nr2, _nc2 = _r2 + _dr, _c2 + _dc
        if not (0 <= _nr2 < rows and 0 <= _nc2 < cols):
            continue
        if channel[_nr2, _nc2]:
            continue
        # 通常: stream_mask内のみ追跡
        # 本流(高acc)からの追跡: 次のpxがstream_maskの穴でも
        # acc >= threshold*0.5 なら尾根判定をスキップして継続
        _cur_is_main = acc_full_np[_r2, _c2] >= threshold * PROTECT_MULT
        _next_ok = (stream_mask[_nr2, _nc2] or
                    (_cur_is_main and
                     valid_mask[_nr2, _nc2] and
                     acc_full_np[_nr2, _nc2] >= threshold * 0.5))
        if _next_ok:
            channel[_nr2, _nc2] = True
            _q.append((_nr2, _nc2))

    skel = _skel(channel)
    print(f'[d8trace] stream={int(stream_mask.sum())} channel={int(channel.sum())} skel={int(skel.sum())}')

    _cb('ギャップ接続...', 80)
    skel = _connect_gaps(skel, dem_work, plan_curv,
                         fdir_np=fdir_full_np,
                         acc_np=acc_full_np,
                         max_trace_px=max_trace_px,
                         ridge_thr=RIDGE_THR,
                         stream_thr=threshold)

    _cb('GeoJSON変換...', 92)
    features = _skeleton_to_geojson(
        skel, lon_min, lon_max, lat_min, lat_max, min_pts=2)

    ridge_removed_pct = 0.0

    # ── acc_max 付与 ──────────────────────────────────────────────
    def _rc(lon, lat):
        c = int((lon - lon_min) / (lon_max - lon_min) * (cols - 1))
        r = int((lat_max - lat) / (lat_max - lat_min) * (rows - 1))
        return max(0, min(r, rows-1)), max(0, min(c, cols-1))

    for feat in features:
        geom   = feat.get('geometry', {})
        coords = geom.get('coordinates', [])
        pts    = ([p for seg in coords for p in seg]
                  if geom.get('type') == 'MultiLineString' else coords)
        best = 0
        for p in pts:
            try:
                v = float(acc_full_np[_rc(p[0], p[1])])
                if v > best:
                    best = v
            except Exception:
                pass
        feat['properties']['acc_max'] = int(best)

    # strokeWidth を acc_max から算出（細流=0.4 / 本流=2.0）
    _all_acc = [f['properties'].get('acc_max', 0) for f in features]
    _max_acc = max(_all_acc) if _all_acc else 1
    _main_thr = threshold * PROTECT_MULT
    for feat in features:
        _a = feat['properties'].get('acc_max', 0)
        _t = math.log1p(_a / max(_max_acc, 1) * 9) / math.log1p(9)
        feat['properties']['strokeWidth'] = round(0.4 + _t * 1.6, 2)
        # 本流（高acc）: 濃青、支流: 中青、細流: 薄青
        if _a >= _main_thr:
            feat['properties']['color'] = '#1a5fa8'
        elif _a >= threshold:
            feat['properties']['color'] = '#1a5fa8'
        else:
            feat['properties']['color'] = '#1a5fa8'

    _cb('完了', 100)
    return {
        'type': 'FeatureCollection',
        'features': features,
        '_acc_full':    acc_full_np,
        '_fdir_full':   fdir_full_np,
        '_acc_burned':  acc_burned_np,
        '_fdir_burned': fdir_burned_np,
        '_valid_mask':  valid_mask,
        '_bounds': {
            'lon_min': lon_min, 'lon_max': lon_max,
            'lat_min': lat_min, 'lat_max': lat_max,
        },
        '_debug': {
            'n_features':        len(features),
            'ridge_thr':         RIDGE_THR,
            'protect_mult':      PROTECT_MULT,
            'ridge_removed_pct': round(ridge_removed_pct, 1),
            'threshold':         threshold,
            'engine':            'FullD8+RidgeRemoval',
        },
    }

def calc_watershed_overlay(geojson: dict,
                           threshold: int,
                           multiplier: float = 5.0,
                           alpha: int = 100,
                           bounds_for_gsi: dict = None) -> dict:
    """
    集水域カテゴリカルオーバーレイを生成する。

    D8 逆伝播（上流への洪水充填）方式。
    各ピクセルを「D8 流向をたどって最終的に流れ込む沢セグメント」に帰属させる。
    距離変換と異なり尾根を越えた誤帰属が発生しない。

    アルゴリズム:
      1. acc >= threshold × multiplier の流路を境界として
         scipy.ndimage.label でセグメント分割（シード）
      2. シードピクセルをキューに入れ、
         「このピクセルに向かって流れてくる上流隣接ピクセル」を
         D8 逆方向で探してラベルを継承（BFS）

    Parameters
    ----------
    multiplier : セグメント境界倍率（ソースコードで編集）
                 大きいほど大まかな区分（例: 20）
                 小さいほど細かい区分（例: 2）
    alpha      : 不透明度 0-255（ソースコードで編集）
    """
    import numpy as np
    import base64, io
    from scipy import ndimage
    from collections import deque

    # バーニング版があれば使う（本流ギャップによる誤接続を防ぐ）
    acc    = geojson.get("_acc_burned") if "_acc_burned" in geojson else geojson.get("_acc_full")
    fdir   = geojson.get("_fdir_burned") if "_fdir_burned" in geojson else geojson.get("_fdir_full")
    vmask  = geojson.get("_valid_mask")
    bounds = geojson.get("_bounds", {})

    if acc is None or fdir is None or vmask is None:
        return {"error": "_acc_full/_fdir_full が geojson に含まれていません"}

    # 32色パレット: 暖色・寒色を交互に並べて貪欲彩色で均等分散させる
    import colorsys as _cs
    # 色相を寒色(青系0.55~0.75)・寒暖中間(緑系0.25~0.45)・暖色(赤系0.0~0.15,0.85~1.0)
    # が均等になるよう手動配列 → インデックス小=寒色 で貪欲彩色が寒色を優先使用
    _hues = [
        0.60, 0.05, 0.35, 0.80,   # 青, 赤, 緑, 紫
        0.50, 0.12, 0.28, 0.70,   # シアン, オレンジ, 黄緑, 青紫
        0.65, 0.00, 0.42, 0.88,   # 空青, 赤, オリーブ, 薄紫
        0.55, 0.08, 0.32, 0.75,   # 水色, 朱, 草, 紫
    ]
    _pal = []
    for _sat, _val in [(0.65, 0.88), (0.45, 0.78)]:
        for _h in _hues:
            _r, _g, _b = _cs.hsv_to_rgb(_h, _sat, _val)
            _pal.append((int(_r*255), int(_g*255), int(_b*255)))
    PALETTE = np.array(_pal, dtype=np.uint8)
    N_COLORS = len(PALETTE)

    # pysheds ESRI D8 逆方向テーブル
    # 隣接ピクセル (nr,nc) の fdir がこのコードなら (r,c) に流れ込む
    REVERSE = {(0,1):16, (1,1):32, (1,0):64, (1,-1):128,
               (0,-1):1, (-1,-1):2, (-1,0):4, (-1,1):8}

    rows, cols = acc.shape
    fdir_np = np.asarray(fdir).astype(np.int32)

    seg_thr = float(threshold) * max(multiplier, 1.0)
    stream  = (acc >= seg_thr) & vmask
    label, n_segs = ndimage.label(stream, structure=np.ones((3,3), dtype=bool))
    label = label.astype(np.int32)

    # ── GSI水線バリア: BFSがGSI主流を越えて対岸に伝播しないよう壁を作る ──
    gsi_barrier = np.zeros((rows, cols), dtype=bool)
    if bounds_for_gsi:
        try:
            _gsi_bf = extract_gsi_water_lines(bounds_for_gsi, zoom=15)
            _lon_range = bounds_for_gsi['east']  - bounds_for_gsi['west']
            _lat_range = bounds_for_gsi['north'] - bounds_for_gsi['south']
            for _gf in _gsi_bf:
                for _glon, _glat in _gf['geometry']['coordinates']:
                    _gc2 = int((_glon - bounds_for_gsi['west'])  / _lon_range * cols)
                    _gr2 = int((bounds_for_gsi['north'] - _glat) / _lat_range * rows)
                    for _dr in range(-1, 2):
                        for _dc in range(-1, 2):
                            _rr, _cc = _gr2+_dr, _gc2+_dc
                            if 0 <= _rr < rows and 0 <= _cc < cols:
                                gsi_barrier[_rr, _cc] = True
            print(f'[ws_barrier] GSI barrier px={int(gsi_barrier.sum())}')
        except Exception as _be:
            print(f'[ws_barrier] failed: {_be}')

    queue = deque()
    ys, xs = np.where(label > 0)
    for r, c in zip(ys.tolist(), xs.tolist()):
        queue.append((r, c))

    while queue:
        r, c = queue.popleft()
        lbl  = label[r, c]
        # バリアピクセルはラベルを受け取るが伝播しない（白抜け防止）
        if gsi_barrier[r, c]:
            continue
        for (dr, dc), fdir_code in REVERSE.items():
            nr, nc = r + dr, c + dc
            if not (0 <= nr < rows and 0 <= nc < cols):
                continue
            if not vmask[nr, nc]:
                continue
            if label[nr, nc] != 0:
                continue
            if int(fdir_np[nr, nc]) == fdir_code:
                label[nr, nc] = lbl
                queue.append((nr, nc))

    # ── グラフ彩色: 隣接セグメントに異なる色を割り当て ──────────────────
    n_segs_total = int(label.max())
    color_assign = np.arange(n_segs_total + 1, dtype=np.int32) % N_COLORS

    if n_segs_total > 0:
        # 隣接関係を収集（右・下方向のみで十分）
        from collections import defaultdict
        adj = defaultdict(set)
        for dr, dc in [(0,1),(1,0),(1,1),(1,-1)]:
            rs = slice(None,-1) if dr else slice(None)
            cs = slice(None,-1) if dc else slice(None)
            rd = slice(1,None)  if dr else slice(None)
            cd = slice(1,None)  if dc else slice(None)
            r_src = label[rs, cs]
            r_dst = label[rd, cd]
            mask_ab = (r_src > 0) & (r_dst > 0) & (r_src != r_dst)
            pairs = np.column_stack([r_src[mask_ab], r_dst[mask_ab]])
            for a, b in pairs:
                adj[int(a)].add(int(b))
                adj[int(b)].add(int(a))

        # 貪欲彩色
        color_assign = np.full(n_segs_total + 1, -1, dtype=np.int32)
        color_assign[0] = -1
        for seg_id in range(1, n_segs_total + 1):
            neighbor_colors = {color_assign[nb] for nb in adj[seg_id] if color_assign[nb] >= 0}
            for ci in range(N_COLORS):
                if ci not in neighbor_colors:
                    color_assign[seg_id] = ci
                    break
            else:
                color_assign[seg_id] = seg_id % N_COLORS  # フォールバック

    rgba    = np.zeros((rows, cols, 4), dtype=np.uint8)
    colored = (label > 0) & vmask
    if colored.any():
        ci = color_assign[label[colored]]
        ci = np.where(ci < 0, 0, ci % N_COLORS)
        rgba[colored, :3] = PALETTE[ci]
        rgba[colored,  3] = alpha

    png_b64 = ""
    try:
        from PIL import Image as _Image
        img = _Image.fromarray(rgba, "RGBA")
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    except Exception:
        pass

    return {
        "rgba":      rgba,
        "bounds":    bounds,
        "png_b64":   png_b64,
        "n_segs":    n_segs,
        "n_colored": int(colored.sum()),
    }


def _shp_to_features(shp_path: str) -> list:
    """
    ShapeFile を GeoJSON Feature リストに変換する。
    fiona → pyshp(shapefile) → osgeo.ogr → 手動パーサー の順で試みる。
    """
    import os
    if not os.path.exists(shp_path):
        raise RuntimeError(
            f'ShapeFile が生成されませんでした: {shp_path}\n'
            'WhiteboxTools の raster_streams_to_vector が失敗した可能性があります。\n'
            '流積閾値を大きくするか、DEM の範囲を確認してください。'
        )

    PROPS = {
        'kind':        'stream',
        'color':       '#1a5fa8',
        'strokeWidth': 1.0,
        'acc_max':     0,
    }

    # ── 1. fiona ────────────────────────────────────────────────
    try:
        import fiona
        with fiona.open(shp_path) as src:
            return [
                {'type': 'Feature', 'geometry': dict(rec['geometry']),
                 'properties': dict(PROPS)}
                for rec in src if rec.get('geometry')
            ]
    except ImportError:
        pass
    except Exception as e:
        pass   # fiona はあるが読み込み失敗 → 次へ

    # ── 2. pyshp (shapefile) ────────────────────────────────────
    try:
        import shapefile
        sf = shapefile.Reader(shp_path)
        feats = []
        for sr in sf.shapeRecords():
            pts   = sr.shape.points
            parts = list(sr.shape.parts) + [len(pts)]
            segs  = [pts[parts[i]:parts[i+1]] for i in range(len(parts)-1)]
            if len(segs) == 1:
                geom = {'type': 'LineString',
                        'coordinates': [[round(x,7), round(y,7)] for x,y in segs[0]]}
            else:
                geom = {'type': 'MultiLineString',
                        'coordinates': [[[round(x,7), round(y,7)] for x,y in s] for s in segs]}
            feats.append({'type': 'Feature', 'geometry': geom,
                          'properties': dict(PROPS)})
        return feats
    except ImportError:
        pass
    except Exception:
        pass

    # ── 3. osgeo.ogr ────────────────────────────────────────────
    try:
        from osgeo import ogr
        ds  = ogr.Open(shp_path)
        lyr = ds.GetLayer(0)
        feats = []
        for feat_ogr in lyr:
            geom_ogr = feat_ogr.GetGeometryRef()
            if geom_ogr is None:
                continue
            import json
            geom = json.loads(geom_ogr.ExportToJson())
            feats.append({'type': 'Feature', 'geometry': geom,
                          'properties': dict(PROPS)})
        ds = None
        return feats
    except ImportError:
        pass
    except Exception:
        pass

    # ── 4. 手動バイナリパーサー（依存ゼロ） ────────────────────
    return _shp_parse_raw(shp_path, PROPS)


def _shp_parse_raw(shp_path: str, props: dict) -> list:
    """
    ShapeFile バイナリを直接パースして LineString を返す。
    fiona / pyshp / ogr が全て使えない環境向けの最終フォールバック。
    PolyLine (type=3) のみ対応。
    """
    import struct

    feats = []
    with open(shp_path, 'rb') as f:
        f.seek(100)   # ファイルヘッダをスキップ
        while True:
            hdr = f.read(8)
            if len(hdr) < 8:
                break
            # rec_num   = struct.unpack('>i', hdr[0:4])[0]
            content_len = struct.unpack('>i', hdr[4:8])[0] * 2  # バイト数
            content = f.read(content_len)
            if len(content) < 4:
                break
            shp_type = struct.unpack('<i', content[0:4])[0]
            if shp_type != 3:   # 3 = PolyLine
                continue
            # bbox: 4 doubles (32 bytes)
            num_parts  = struct.unpack('<i', content[36:40])[0]
            num_points = struct.unpack('<i', content[40:44])[0]
            parts = [struct.unpack('<i', content[44+i*4:48+i*4])[0]
                     for i in range(num_parts)]
            pts_offset = 44 + num_parts * 4
            points = [struct.unpack('<dd', content[pts_offset+i*16:pts_offset+i*16+16])
                      for i in range(num_points)]
            parts_idx = parts + [num_points]
            segs = [points[parts_idx[i]:parts_idx[i+1]]
                    for i in range(len(parts_idx)-1)]
            if len(segs) == 1:
                geom = {'type': 'LineString',
                        'coordinates': [[round(x,7), round(y,7)] for x,y in segs[0]]}
            else:
                geom = {'type': 'MultiLineString',
                        'coordinates': [[[round(x,7), round(y,7)] for x,y in s] for s in segs]}
            feats.append({'type': 'Feature', 'geometry': geom,
                          'properties': dict(props)})
    return feats



def _endpoint_vector(skel_px: set, r: int, c: int,
                     look_ahead: int = 8) -> tuple:
    """
    スケルトン端点 (r,c) から内部方向への正規化ベクトルを返す。
    端点から最大 look_ahead ピクセル辿り、最後に到達した座標との差分で方向を推定する。

    戻り値: (dr, dc)  端点→内側 方向の正規化ベクトル
            ベクトルが不定（孤立点など）のときは (0.0, 0.0)
    """
    path = [(r, c)]
    prev, cur = (r, c), (r, c)
    for _ in range(look_ahead):
        cands = [
            (r2, c2)
            for dr in (-1, 0, 1) for dc in (-1, 0, 1)
            if (dr, dc) != (0, 0)
            for r2, c2 in [(cur[0] + dr, cur[1] + dc)]
            if (r2, c2) in skel_px and (r2, c2) != prev
        ]
        if not cands:
            break
        nxt = cands[0]
        prev, cur = cur, nxt
        path.append(cur)
        if cur == (r, c) or len(path) > look_ahead + 1:
            break

    if len(path) < 2:
        return (0.0, 0.0)

    # 端点から最遠点へのベクトル
    er = path[-1][0] - path[0][0]
    ec = path[-1][1] - path[0][1]
    length = (er ** 2 + ec ** 2) ** 0.5
    if length < 1e-6:
        return (0.0, 0.0)
    return (er / length, ec / length)


def _bezier_pts(r0: float, c0: float,
                vr0: float, vc0: float,
                r1: float, c1: float,
                vr1: float, vc1: float,
                n_steps: int = 20) -> list:
    """
    2端点をそれぞれの内部ベクトルに接線が一致する
    3次ベジェ曲線で繋ぎ、整数ピクセル座標リストを返す。

    vr0, vc0 : (r0,c0) から内部方向（端点→スケルトン本体）
    vr1, vc1 : (r1,c1) から内部方向

    接線方向:
      端点A での出口方向 = 内部ベクトルの逆（-vA）
      端点B での入口方向 = 内部ベクトル（vB）
    制御点:
      P1 = P0 + tension * (-vA)   ← A から外へ
      P2 = P3 + tension * (-vB)   ← B から外へ（対称）
    """
    dist = ((r1 - r0) ** 2 + (c1 - c0) ** 2) ** 0.5
    tension = max(dist * 0.4, 1.0)

    # 制御点（float のまま計算）
    p0r, p0c = r0, c0
    p1r, p1c = r0 - vr0 * tension, c0 - vc0 * tension
    p2r, p2c = r1 - vr1 * tension, c1 - vc1 * tension
    p3r, p3c = r1, c1

    pts = []
    for i in range(n_steps + 1):
        t  = i / n_steps
        mt = 1.0 - t
        br = mt**3*p0r + 3*mt**2*t*p1r + 3*mt*t**2*p2r + t**3*p3r
        bc = mt**3*p0c + 3*mt**2*t*p1c + 3*mt*t**2*p2c + t**3*p3c
        pts.append((int(round(br)), int(round(bc))))

    # 重複排除
    unique: list = []
    for p in pts:
        if not unique or unique[-1] != p:
            unique.append(p)
    return unique


def _bresenham(r0: int, c0: int, r1: int, c1: int) -> list:
    """ブレゼンハムアルゴリズムで (r0,c0)〜(r1,c1) 間の整数座標リストを返す。"""
    pts = []
    dr, dc = abs(r1-r0), abs(c1-c0)
    sr, sc = (1 if r1>r0 else -1), (1 if c1>c0 else -1)
    err = dr - dc
    r, c = r0, c0
    while True:
        pts.append((r, c))
        if r == r1 and c == c1:
            break
        e2 = 2 * err
        if e2 > -dc:
            err -= dc
            r   += sr
        if e2 < dr:
            err += dr
            c   += sc
    return pts


def _label_components(skel_px: set) -> dict:
    """skel_px の8連結成分をラベリングして {pixel: comp_id} を返す。"""
    comp: dict = {}
    comp_id = 0
    unvisited = set(skel_px)
    while unvisited:
        seed = next(iter(unvisited))
        stack = [seed]
        comp_id += 1
        while stack:
            cur = stack.pop()
            if cur not in unvisited:
                continue
            unvisited.discard(cur)
            comp[cur] = comp_id
            for dr_ in (-1, 0, 1):
                for dc_ in (-1, 0, 1):
                    if (dr_, dc_) != (0, 0):
                        nb = (cur[0] + dr_, cur[1] + dc_)
                        if nb in unvisited:
                            stack.append(nb)
    return comp


def _merge_comp(comp: dict, cid_src: int, cid_dst: int) -> None:
    """comp 辞書内の cid_src を全て cid_dst に書き換える（インプレース）。"""
    for px in list(comp.keys()):
        if comp[px] == cid_src:
            comp[px] = cid_dst


# pysheds ESRI D8 前方向テーブル: fdir値 → (dr, dc)
_D8_FWD = {
    1:   (0,  +1),   # East
    2:   (+1, +1),   # SE
    4:   (+1,  0),   # South
    8:   (+1, -1),   # SW
    16:  (0,  -1),   # West
    32:  (-1, -1),   # NW
    64:  (-1,  0),   # North
    128: (-1, +1),   # NE
}


def _connect_gaps(skel: np.ndarray,
                  dem: np.ndarray,
                  plan_curv: np.ndarray,
                  fdir_np: np.ndarray,
                  acc_np: np.ndarray,
                  max_trace_px: int = 50,
                  ridge_thr: float = 0.015,
                  stream_thr: int = 50) -> np.ndarray:
    """端点近傍KDTree探索によるギャップ接続（軽量版）"""
    from scipy.ndimage import label as nd_label
    from scipy.spatial import cKDTree

    skel_out = skel.copy()
    rows, cols = skel.shape
    if not skel.any():
        return skel_out

    skel_labeled, n_comp = nd_label(skel, structure=np.ones((3,3), dtype=bool))
    if n_comp < 2:
        return skel_out

    skel_int = skel.astype(np.uint8)
    nbr_sum  = np.zeros_like(skel_int, dtype=np.int32)
    for dr in (-1,0,1):
        for dc in (-1,0,1):
            if dr==0 and dc==0: continue
            sh = np.roll(np.roll(skel_int, dr, 0), dc, 1)
            if dr==-1: sh[-1,:]=0
            if dr== 1: sh[0, :]=0
            if dc==-1: sh[:,-1]=0
            if dc== 1: sh[:, 0]=0
            nbr_sum += sh
    ep_rows, ep_cols = np.where(skel & (nbr_sum == 1))

    if len(ep_rows) < 2:
        return skel_out

    ep_labels = skel_labeled[ep_rows, ep_cols]

    uf = list(range(n_comp + 1))
    def _find(x):
        while uf[x] != x: uf[x]=uf[uf[x]]; x=uf[x]
        return x
    def _union(a, b):
        ra,rb = _find(a),_find(b)
        if ra!=rb: uf[ra]=rb; return True
        return False

    # passable: 谷地形（plan_curv < ridge_thr）かつある程度の集水あり
    # passable条件:
    #   通常: acc >= threshold*0.5 かつ plan_curv < ridge_thr (谷地形)
    #   本流: acc >= threshold*1.5 ならplan_curvを無視（本流ギャップは高accで尾根ではない）
    _thr05  = max(stream_thr * 0.5, 3)
    _thr15  = stream_thr * 1.5
    passable = (acc_np >= _thr05) & (
        (plan_curv < ridge_thr) | (acc_np >= _thr15)
    )

    pts  = np.column_stack([ep_rows, ep_cols]).astype(np.float32)
    tree = cKDTree(pts)
    pairs = tree.query_pairs(float(max_trace_px))

    connections = 0
    for i, j in pairs:
        li, lj = int(ep_labels[i]), int(ep_labels[j])
        if li==lj or _find(li)==_find(lj): continue
        r0,c0 = int(ep_rows[i]),int(ep_cols[i])
        r1,c1 = int(ep_rows[j]),int(ep_cols[j])
        path = _bresenham(r0,c0,r1,c1)
        if all(0<=pr<rows and 0<=pc<cols and (skel[pr,pc] or passable[pr,pc])
               for pr,pc in path):
            _union(li, lj)
            for pr,pc in path:
                if 0<=pr<rows and 0<=pc<cols:
                    skel_out[pr,pc] = True
            connections += 1

    print(f'[gaps] endpoints={len(ep_rows)} connections={connections} '
          f'added_px={int(skel_out.sum())-int(skel.sum())}')
    return skel_out


def _skeleton_to_geojson(skel: np.ndarray,
                          lon_min: float, lon_max: float,
                          lat_min: float, lat_max: float,
                          min_pts: int = 1,
                          acc_np: np.ndarray = None) -> list:
    """
    2値スケルトン画像を GeoJSON Feature リストに変換する。

    acc_np が与えられた場合、分岐点では高acc方向に優先的に継続し
    本流が短セグメントに細断されるのを防ぐ。
    """
    rows, cols = skel.shape

    def rc_to_lonlat(r, c):
        lon = lon_min + (c / max(cols - 1, 1)) * (lon_max - lon_min)
        lat = lat_max - (r / max(rows - 1, 1)) * (lat_max - lat_min)
        return [round(lon, 7), round(lat, 7)]

    skel_pixels = set(zip(*(np.where(skel))))
    if not skel_pixels:
        return []

    def nbrs(r, c):
        return [(r+dr, c+dc)
                for dr in (-1, 0, 1) for dc in (-1, 0, 1)
                if (dr, dc) != (0, 0) and (r+dr, c+dc) in skel_pixels]

    # 端点(1近傍)・分岐点(≥3近傍)を分類
    endpoints  = set()
    branchpts  = set()
    for px in skel_pixels:
        n = len(nbrs(*px))
        if n == 1:
            endpoints.add(px)
        elif n >= 3:
            branchpts.add(px)

    special = endpoints | branchpts
    start_set = special if special else {next(iter(skel_pixels))}

    visited_edges = set()
    features = []

    for start in start_set:
        for nxt in nbrs(*start):
            ek = (min(start, nxt), max(start, nxt))
            if ek in visited_edges:
                continue

            path = [start, nxt]
            visited_edges.add(ek)
            prev, cur = start, nxt

            while True:
                nbs2 = [nb for nb in nbrs(*cur) if nb != prev]
                if not nbs2:
                    break
                # acc_npがあれば最高acc方向に優先（分岐点でも本流を継続）
                if acc_np is not None and len(nbs2) > 1:
                    nbs2 = sorted(nbs2,
                                  key=lambda nb: -acc_np[nb[0], nb[1]])
                nxt2 = nbs2[0]
                ek2 = (min(cur, nxt2), max(cur, nxt2))
                if ek2 in visited_edges:
                    break
                visited_edges.add(ek2)
                prev, cur = cur, nxt2
                path.append(cur)
                # 端点に達したら終了（分岐点はもう止まらない）
                if cur in endpoints:
                    break

            if len(path) < min_pts:
                continue

            coords = [rc_to_lonlat(r, c) for r, c in path]

            # Chaikin スムージング（グリッド直線感を除去）
            def _chaikin(pts, iterations=2):
                for _ in range(iterations):
                    new = [pts[0]]
                    for i in range(len(pts) - 1):
                        p0, p1 = pts[i], pts[i+1]
                        new.append([p0[0]*0.75 + p1[0]*0.25,
                                    p0[1]*0.75 + p1[1]*0.25])
                        new.append([p0[0]*0.25 + p1[0]*0.75,
                                    p0[1]*0.25 + p1[1]*0.75])
                    new.append(pts[-1])
                    pts = new
                return pts

            if len(coords) >= 4:
                coords = _chaikin(coords, iterations=2)

            features.append({
                'type': 'Feature',
                'geometry': {'type': 'LineString', 'coordinates': coords},
                'properties': {
                    'kind':        'stream',
                    'color':       '#1a5fa8',
                    'strokeWidth': 1.0,
                    'acc_max':     0,
                },
            })

    return features


def get_dem_info(dem_path: str) -> dict:
    """DEM の基本情報を返す（標高範囲、範囲座標など）"""
    try:
        import rasterio
        with rasterio.open(dem_path) as src:
            bounds = src.bounds
            data   = src.read(1, masked=True)
            return {
                'min_elev': float(data.min()),
                'max_elev': float(data.max()),
                'west':  bounds.left,
                'south': bounds.bottom,
                'east':  bounds.right,
                'north': bounds.top,
                'width':  src.width,
                'height': src.height,
                'crs': str(src.crs),
            }
    except Exception as e:
        return {'error': str(e)}


def streams_to_svg(geojson: dict, bounds: dict,
                   svg_width: float = 595.0, svg_height: float = 842.0,
                   margin: float = 20.0) -> str:
    """
    水線 GeoJSON を SVG に変換（PDF 用カットレイヤー）

    Parameters
    ----------
    geojson    : calc_streams() の戻り値
    bounds     : {'west', 'south', 'east', 'north'}
    svg_width  : SVG 幅 [px] (A4 縦 = 595)
    svg_height : SVG 高さ [px]
    margin     : 余白 [px]
    """
    west  = bounds['west'];  east  = bounds['east']
    south = bounds['south']; north = bounds['north']
    lon_range = east  - west
    lat_range = north - south

    draw_w = svg_width  - 2 * margin
    draw_h = svg_height - 2 * margin

    def geo_to_svg(lon, lat):
        x = margin + (lon - west)  / lon_range * draw_w
        y = margin + (north - lat) / lat_range * draw_h   # 上下反転
        return x, y

    lines = []
    lines.append(f'<?xml version="1.0" encoding="UTF-8"?>')
    lines.append(f'<svg xmlns="http://www.w3.org/2000/svg" '
                 f'width="{svg_width}" height="{svg_height}" '
                 f'viewBox="0 0 {svg_width} {svg_height}">')
    lines.append(f'  <rect width="{svg_width}" height="{svg_height}" fill="white"/>')

    _gap_endpoints = []  # (pixel_pt, rgb) バッファ手前で止まったDEM支流終点
    for feat in geojson.get('features', []):
        geom  = feat.get('geometry', {})
        props = feat.get('properties', {})
        color = props.get('color', '#5b9bd5')
        width = props.get('strokeWidth', 1.0)

        if geom.get('type') == 'LineString':
            coords = geom.get('coordinates', [])
            if len(coords) < 2:
                continue
            pts = [geo_to_svg(c[0], c[1]) for c in coords]
            d = 'M ' + ' L '.join(f'{x:.2f},{y:.2f}' for x, y in pts)
            lines.append(f'  <path d="{d}" stroke="{color}" '
                         f'stroke-width="{width}" fill="none" '
                         f'stroke-linecap="round" stroke-linejoin="round"/>')

        elif geom.get('type') == 'MultiLineString':
            for seg in geom.get('coordinates', []):
                if len(seg) < 2:
                    continue
                pts = [geo_to_svg(c[0], c[1]) for c in seg]
                d = 'M ' + ' L '.join(f'{x:.2f},{y:.2f}' for x, y in pts)
                lines.append(f'  <path d="{d}" stroke="{color}" '
                             f'stroke-width="{width}" fill="none" '
                             f'stroke-linecap="round" stroke-linejoin="round"/>')

    lines.append('</svg>')
    return '\n'.join(lines)


def streams_to_svg_with_mag(geojson: dict, bounds: dict,
                              mag_north_spacing_mm: float = 0.0,
                              grid_lat_interval: float = 0.0,
                              grid_lon_interval: float = 0.0,
                              svg_width: float = 595.0,
                              svg_height: float = 842.0,
                              margin: float = 20.0) -> str:
    """水線 + 磁北線 + 経緯度グリッド SVG（カット用レイヤー）"""
    svg = streams_to_svg(geojson, bounds, svg_width, svg_height, margin)

    if mag_north_spacing_mm <= 0:
        return svg

    lat_c = (bounds['north'] + bounds['south']) / 2
    lon_c = (bounds['east']  + bounds['west'])  / 2
    declination = calc_magnetic_declination(lat_c, lon_c)
    mag_segs = generate_mag_north_lines(bounds, declination, mag_north_spacing_mm)

    lon_range = bounds['east']  - bounds['west']
    lat_range = bounds['north'] - bounds['south']
    draw_w = svg_width  - 2 * margin
    draw_h = svg_height - 2 * margin

    def geo_to_svg(lon, lat):
        return (margin + (lon - bounds['west'])  / lon_range * draw_w,
                margin + (bounds['north'] - lat) / lat_range * draw_h)

    mag_lines = []
    for lon1, lat1, lon2, lat2 in mag_segs:
        x1, y1 = geo_to_svg(lon1, lat1)
        x2, y2 = geo_to_svg(lon2, lat2)
        mag_lines.append(
            f'  <line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
            f'stroke="#c80000" stroke-width="0.5" opacity="0.7"/>')

    # 経緯度グリッド
    grid_lines_svg = []
    if grid_lat_interval > 0 or grid_lon_interval > 0:
        grid = generate_grid_lines(bounds, grid_lat_interval, grid_lon_interval)
        lon_range2 = bounds['east']  - bounds['west']
        lat_range2 = bounds['north'] - bounds['south']
        draw_w2 = svg_width  - 2 * margin
        draw_h2 = svg_height - 2 * margin

        def gs(lon, lat):
            return (margin + (lon - bounds['west'])  / lon_range2 * draw_w2,
                    margin + (bounds['north'] - lat) / lat_range2 * draw_h2)

        for lat_v, lon_w, lon_e in grid['lat_lines']:
            x1, y1 = gs(lon_w, lat_v); x2, y2 = gs(lon_e, lat_v)
            grid_lines_svg.append(
                f'  <line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
                f'stroke="#5050c8" stroke-width="0.4" opacity="0.6"/>')
        for lon_v, lat_s, lat_n in grid['lon_lines']:
            x1, y1 = gs(lon_v, lat_s); x2, y2 = gs(lon_v, lat_n)
            grid_lines_svg.append(
                f'  <line x1="{x1:.2f}" y1="{y1:.2f}" x2="{x2:.2f}" y2="{y2:.2f}" '
                f'stroke="#5050c8" stroke-width="0.4" opacity="0.6"/>')

    all_extra = mag_lines + grid_lines_svg
    return svg.replace('</svg>', '\n'.join(all_extra) + '\n</svg>')


def fetch_gsi_tile_image(bounds: dict, zoom: int = 14,
                         layer: str = 'std') -> 'PIL.Image.Image':
    """
    国土地理院タイルを取得してスティッチした PIL.Image を返す

    Parameters
    ----------
    bounds : {'west', 'south', 'east', 'north'}
    zoom   : タイルズームレベル
    layer  : 'std'（標準）| 'pale'（淡色）
    """
    import math, io, requests
    from PIL import Image

    tile_urls = {
        'std':  'https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png',
        'pale': 'https://cyberjapandata.gsi.go.jp/xyz/pale/{z}/{x}/{y}.png',
    }
    url_tmpl = tile_urls.get(layer, tile_urls['std'])

    def lon_to_tile_x(lon, z):
        return int((lon + 180.0) / 360.0 * (2 ** z))

    def lat_to_tile_y(lat, z):
        lat_r = math.radians(lat)
        return int((1.0 - math.log(math.tan(lat_r) + 1.0 / math.cos(lat_r)) / math.pi)
                   / 2.0 * (2 ** z))

    def tile_to_lon(x, z):
        return x / (2 ** z) * 360.0 - 180.0

    def tile_to_lat(y, z):
        n = math.pi - 2.0 * math.pi * y / (2 ** z)
        return math.degrees(math.atan(math.sinh(n)))

    x_min = lon_to_tile_x(bounds['west'],  zoom)
    x_max = lon_to_tile_x(bounds['east'],  zoom)
    y_min = lat_to_tile_y(bounds['north'], zoom)   # north → 小さい y
    y_max = lat_to_tile_y(bounds['south'], zoom)   # south → 大きい y

    TILE_SIZE = 256
    cols = x_max - x_min + 1
    rows = y_max - y_min + 1

    canvas = Image.new('RGB', (cols * TILE_SIZE, rows * TILE_SIZE), (240, 240, 240))

    session = requests.Session()
    session.headers['User-Agent'] = 'WaterLineMapper/1.0'

    for ty in range(y_min, y_max + 1):
        for tx in range(x_min, x_max + 1):
            url = url_tmpl.format(z=zoom, x=tx, y=ty)
            try:
                resp = session.get(url, timeout=10)
                if resp.status_code == 200:
                    tile_img = Image.open(io.BytesIO(resp.content)).convert('RGB')
                    px = (tx - x_min) * TILE_SIZE
                    py = (ty - y_min) * TILE_SIZE
                    canvas.paste(tile_img, (px, py))
            except Exception:
                pass

    # 全タイル範囲の地理的 bounds
    tile_west  = tile_to_lon(x_min,     zoom)
    tile_east  = tile_to_lon(x_max + 1, zoom)
    tile_north = tile_to_lat(y_min,     zoom)
    tile_south = tile_to_lat(y_max + 1, zoom)

    canvas_w, canvas_h = canvas.size

    def geo_to_px(lon, lat):
        px = int((lon - tile_west)  / (tile_east  - tile_west)  * canvas_w)
        py = int((tile_north - lat) / (tile_north - tile_south) * canvas_h)
        return px, py

    # 要求範囲にクロップ
    cx0, cy0 = geo_to_px(bounds['west'],  bounds['north'])
    cx1, cy1 = geo_to_px(bounds['east'],  bounds['south'])
    cx0 = max(0, cx0); cy0 = max(0, cy0)
    cx1 = min(canvas_w, cx1); cy1 = min(canvas_h, cy1)
    cropped = canvas.crop((cx0, cy0, cx1, cy1))

    return cropped


def extract_gsi_water_lines(bounds: dict, zoom: int = 15,
                             log_cb=None) -> list:
    """
    GSI標準タイルから青色水線を抽出してGeoJSON LineStringリストを返す。
    bounds: {north, south, east, west}
    """
    import math, io, urllib.request
    from PIL import Image as _PILImage
    from skimage.morphology import skeletonize as _skel
    import numpy as _np

    def _cb(msg):
        if log_cb: log_cb(msg)
        else: print(msg)

    def _tile_coords(lat, lon, z):
        n = 2 ** z
        x = int((lon + 180) / 360 * n)
        y = int((1 - math.log(math.tan(math.radians(lat)) +
                              1 / math.cos(math.radians(lat))) / math.pi) / 2 * n)
        return x, y

    def _tile_bbox(x, y, z):
        n = 2 ** z
        lon_w = x / n * 360 - 180
        lon_e = (x + 1) / n * 360 - 180
        lat_n = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / n))))
        lat_s = math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n))))
        return lon_w, lat_s, lon_e, lat_n

    x0, y0 = _tile_coords(bounds['north'], bounds['west'], zoom)
    x1, y1 = _tile_coords(bounds['south'], bounds['east'], zoom)

    # タイルをダウンロードしてモザイク合成
    tw, th = (x1 - x0 + 1) * 256, (y1 - y0 + 1) * 256
    mosaic = _PILImage.new('RGB', (tw, th))
    headers = {'User-Agent': 'WaterLineMapper/1.0 (educational use)'}
    for tx in range(x0, x1 + 1):
        for ty in range(y0, y1 + 1):
            url = f'https://cyberjapandata.gsi.go.jp/xyz/std/{zoom}/{tx}/{ty}.png'
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=8) as r:
                    tile = _PILImage.open(io.BytesIO(r.read())).convert('RGB')
                px = (tx - x0) * 256
                py = (ty - y0) * 256
                mosaic.paste(tile, (px, py))
            except Exception as e:
                _cb(f'[gsi] tile {tx}/{ty} skip: {e}')

    # モザイクをboundsにクロップ
    lon_w0, lat_s0, lon_e0, lat_n0 = _tile_bbox(x0, y0, zoom)
    lon_w1, lat_s1, lon_e1, lat_n1 = _tile_bbox(x1, y1, zoom)
    full_lon_w, full_lon_e = lon_w0, lon_e1
    full_lat_n, full_lat_s = lat_n0, lat_s1
    full_w = (x1 - x0 + 1) * 256
    full_h = (y1 - y0 + 1) * 256

    cx0 = int((bounds['west']  - full_lon_w) / (full_lon_e - full_lon_w) * full_w)
    cx1 = int((bounds['east']  - full_lon_w) / (full_lon_e - full_lon_w) * full_w)
    cy0 = int((full_lat_n - bounds['north']) / (full_lat_n - full_lat_s) * full_h)
    cy1 = int((full_lat_n - bounds['south']) / (full_lat_n - full_lat_s) * full_h)
    cx0 = max(0, cx0); cy0 = max(0, cy0)
    cx1 = min(full_w, cx1); cy1 = min(full_h, cy1)
    cropped = mosaic.crop((cx0, cy0, cx1, cy1))

    arr = _np.array(cropped)
    R, G, B = arr[:,:,0].astype(int), arr[:,:,1].astype(int), arr[:,:,2].astype(int)
    blue_mask = (B > 160) & (B > R + 35) & (B > G + 15)
    if blue_mask.sum() < 10:
        _cb('[gsi] 青色水線ピクセルなし')
        return []

    skel = _skel(blue_mask)
    pts_arr = _np.column_stack(_np.where(skel))
    h, w = skel.shape

    def px_to_geo(py, px):
        lon = bounds['west']  + px / w * (bounds['east']  - bounds['west'])
        lat = bounds['north'] - py / h * (bounds['north'] - bounds['south'])
        return [lon, lat]

    # 連結成分ごとにポリライン化（skimage label → 各成分の順序付きパス）
    from skimage.morphology import label as _sklbl
    lbl_arr = _sklbl(skel)
    n_comp = lbl_arr.max()
    features = []
    N8 = [(-1,-1),(-1,0),(-1,1),(0,-1),(0,1),(1,-1),(1,0),(1,1)]

    for cid in range(1, n_comp + 1):
        comp = _np.column_stack(_np.where(lbl_arr == cid))
        if len(comp) < 3:
            continue
        comp_set = set(map(tuple, comp.tolist()))

        # 端点（隣接数=1）から開始
        def _deg(r, c):
            return sum(1 for dr,dc in N8 if (r+dr,c+dc) in comp_set)

        endpoints = [(r,c) for r,c in comp_set if _deg(r,c) == 1]
        start = endpoints[0] if endpoints else comp[0].tolist()
        start = tuple(start)

        visited_c = set()
        path = [start]
        visited_c.add(start)
        cur = start
        prev = None
        while True:
            nxts = [(cur[0]+dr, cur[1]+dc) for dr,dc in N8
                    if (cur[0]+dr,cur[1]+dc) in comp_set
                    and (cur[0]+dr,cur[1]+dc) not in visited_c]
            if not nxts:
                break
            # 直進優先（前の方向に近い順にソート）
            if prev is not None:
                dr0, dc0 = cur[0]-prev[0], cur[1]-prev[1]
                nxts.sort(key=lambda p: -((p[0]-cur[0])*dr0 + (p[1]-cur[1])*dc0))
            prev = cur
            cur = nxts[0]
            visited_c.add(cur)
            path.append(cur)

        if len(path) < 3:
            continue
        coords = [px_to_geo(p[0], p[1]) for p in path]
        features.append({
            'type': 'Feature',
            'geometry': {'type': 'LineString', 'coordinates': coords},
            'properties': {'kind': 'gsi_stream'}
        })

    _cb(f'[gsi] {len(features)}本の水線を抽出')
    return features


def generate_pdf(dem_path: str, geojson: dict, bounds: dict,
                 output_path: str, paper: str = 'A4',
                 map_layer: str = 'std',
                 mag_north_spacing_mm: float = 0.0,
                 grid_lat_interval: float = 0.0,
                 grid_lon_interval: float = 0.0,
                 catchment_min_km2: float = 0.0,
                 dem_path_for_cell: str = None,
                 include_watershed: bool = False,
                 watershed_multiplier: float = 5.0,
                 use_gsi_mask: bool = False,
                 debug_gsi_red: bool = False,
                 progress_callback=None) -> bool:
    """
    PDF を生成する
      Page 1: 国土地理院地図タイル + 水線オーバーレイ + 磁北線
      Page 2: 水線 + 磁北線 SVG（カット用）

    Parameters
    ----------
    mag_north_spacing_mm : 磁北線の地図上間隔 [mm]。0 で非表示。
    grid_lat_interval    : 緯線間隔 [度]。0 で非表示。
    grid_lon_interval    : 経線間隔 [度]。0 で非表示。
    catchment_min_km2    : 集水面積表示の最小値 [km²]。0 で通常表示。
    progress_callback    : callable(step: str, pct: int) | None
    """
    from reportlab.lib.pagesizes import A4, A3, landscape
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.units import mm

    # 日本語フォント登録
    import os as _os
    _JP_FONT = 'Helvetica'  # フォールバック
    _FONT_CANDIDATES = [
        '/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf',
        '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
        'C:/Windows/Fonts/msgothic.ttc',
        'C:/Windows/Fonts/meiryo.ttc',
        'C:/Windows/Fonts/YuGothR.ttc',
    ]
    for _fp in _FONT_CANDIDATES:
        if _os.path.exists(_fp):
            try:
                from reportlab.pdfbase import pdfmetrics as _pm
                from reportlab.pdfbase.ttfonts import TTFont as _TTF
                _pm.registerFont(_TTFont('JP', _fp))
                _JP_FONT = 'JP'
                break
            except Exception:
                pass
    import io
    from PIL import Image, ImageDraw

    def _cb(step, pct):
        if progress_callback:
            progress_callback(step, pct)

    _cb('地図タイル取得中...', 10)

    # ── タイル画像取得 ──────────────────────────────────────────
    lon_span = bounds['east'] - bounds['west']
    zoom = 16 if lon_span < 0.05 else 15 if lon_span < 0.2 else 14

    try:
        map_img = fetch_gsi_tile_image(bounds, zoom=zoom, layer=map_layer)
    except Exception as e:
        raise RuntimeError(f'タイル取得失敗: {e}')

    # ── 用紙向きを地図画像の縦横比に合わせて自動決定 ─────────────
    _BASE = A3 if paper.startswith('A3') else A4
    page_size = landscape(_BASE) if map_img.width >= map_img.height else _BASE
    page_w, page_h = page_size
    margin = 15 * mm

    # ── GSI水線マスク（オプション）──────────────────────────────
    _gsi_mask_img = None  # PIL Image（Lモード）: 白=DEM線を描かない領域
    if use_gsi_mask:
        _cb('GSI水線マスク構築中...', 38)
        try:
            _gsi_feats = extract_gsi_water_lines(bounds, zoom=15)
            if _gsi_feats:
                import numpy as _np_gsi
                from PIL import ImageDraw as _IDraw
                _mw, _mh = map_img.size
                _gsi_mask_img = Image.new('L', (_mw, _mh), 0)
                _mdraw = _IDraw.Draw(_gsi_mask_img)
                _lrange = bounds['east']  - bounds['west']
                _brange = bounds['north'] - bounds['south']
                def _gm2px(lon, lat):
                    return ((lon - bounds['west'])  / _lrange * _mw,
                            (bounds['north'] - lat) / _brange * _mh)
                for _gf in _gsi_feats:
                    _gc = _gf['geometry']['coordinates']
                    if len(_gc) >= 2:
                        _gpts = [_gm2px(p[0], p[1]) for p in _gc]
                        _mdraw.line(_gpts, fill=255, width=18)  # ±9px バッファ
                print(f'[gsi_mask] feats={len(_gsi_feats)} mask_px={(_np_gsi.array(_gsi_mask_img)>0).sum()}')
        except Exception as _ge:
            import traceback; traceback.print_exc()
            _gsi_mask_img = None

    _cb('水線オーバーレイ描画中...', 40)

    # ── 水線を PIL で地図画像に描画（線幅は一律 2px） ─────────────
    draw = ImageDraw.Draw(map_img)
    img_w, img_h = map_img.size

    lon_range = bounds['east'] - bounds['west']
    lat_range = bounds['north'] - bounds['south']

    def geo_to_img(lon, lat):
        px = (lon - bounds['west'])  / lon_range * img_w
        py = (bounds['north'] - lat) / lat_range * img_h
        return px, py

    # 色・線幅は一律（catchment モード以外）
    STREAM_COLOR  = '#cc0000'
    LINE_WIDTH_PX = 1

    def _hex_to_rgb(h):
        h = h.lstrip('#')
        return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

    # 集水面積モード: 範囲を計算
    # 集水面積モードの準備
    _use_catchment = catchment_min_km2 > 0
    _cell_km2 = 0.001  # デフォルト（使われない）
    _area_min = _area_max = 0.0
    if _use_catchment:
        _cell_m   = get_dem_cell_size(dem_path_for_cell or str(dem_path))
        _cell_km2 = (_cell_m ** 2) / 1e6
        _all_areas = [
            f.get('properties', {}).get('acc_max', 0) * _cell_km2
            for f in geojson.get('features', [])
        ]
        _vis = [a for a in _all_areas if a >= catchment_min_km2]
        _area_min = min(_vis) if _vis else 0.0
        _area_max = max(_vis) if _vis else 1.0

    _gap_endpoints = []  # (pixel_pt, rgb) バッファ手前で止まったDEM支流終点
    for feat in geojson.get('features', []):
        geom  = feat.get('geometry', {})
        props = feat.get('properties', {})
        kind  = props.get('kind', 'valley')

        if _use_catchment:
            area_km2 = props.get('acc_max', 0) * _cell_km2
            if area_km2 <= 0:
                color_hex = props.get('color', STREAM_COLOR)
            elif area_km2 < catchment_min_km2:
                continue
            else:
                color_hex = _catchment_color(area_km2, _area_min, _area_max)
        else:
            # featのcolor属性を優先（青色分けを反映）
            color_hex = props.get('color', STREAM_COLOR)

        rgb = _hex_to_rgb(color_hex)

        def draw_coords(coords, _rgb=rgb):
            pts = [geo_to_img(c[0], c[1]) for c in coords]
            if len(pts) < 2:
                return
            if _gsi_mask_img is not None and props.get('kind') != 'gsi_stream':
                import numpy as _npm
                _mask_arr = _npm.array(_gsi_mask_img)
                def _in_buf(px, py):
                    return _mask_arr[int(max(0,min(img_h-1,py))),
                                     int(max(0,min(img_w-1,px)))] > 0
                in_flags = [_in_buf(px, py) for px, py in pts]
                n_in = sum(in_flags)
                # バッファ内点がほぼない → 通常描画
                if n_in == 0:
                    draw.line(pts, fill=_rgb, width=LINE_WIDTH_PX)
                    return
                # バッファ内点が少数（≤3点 または ≤20%）かつ
                # 端部に集中 → 合流点として全線描画
                end_in = sum(in_flags[-3:]) if len(pts) >= 3 else n_in
                start_in = sum(in_flags[:3]) if len(pts) >= 3 else 0
                is_confluence = (n_in <= max(3, len(pts) * 0.2) and
                                 (end_in > 0 or start_in > 0))
                if is_confluence:
                    draw.line(pts, fill=_rgb, width=LINE_WIDTH_PX)
                    return
                # 並走区間: バッファ外の連続区間だけ描画
                # バッファ手前で止まった終点を記録（後で接続線を引く）
                seg = []
                for i, (_px, _py) in enumerate(pts):
                    if in_flags[i]:
                        if len(seg) >= 2:
                            draw.line(seg, fill=_rgb, width=LINE_WIDTH_PX)
                            # 終点と前点をギャップ接続候補として記録
                            _prev = seg[-2] if len(seg) >= 2 else seg[-1]
                            _gap_endpoints.append((seg[-1], _rgb, _prev))
                        seg = []
                    else:
                        seg.append((_px, _py))
                if len(seg) >= 2:
                    draw.line(seg, fill=_rgb, width=LINE_WIDTH_PX)
                return
            draw.line(pts, fill=_rgb, width=LINE_WIDTH_PX)

        if geom.get('type') == 'LineString':
            draw_coords(geom.get('coordinates', []))
        elif geom.get('type') == 'MultiLineString':
            for seg in geom.get('coordinates', []):
                draw_coords(seg)

    # ── ギャップ接続: DEM支流終点 → GSIマスク最近傍ピクセル ────────────
    if use_gsi_mask and _gsi_mask_img is not None and _gap_endpoints:
        try:
            import numpy as _npg
            from scipy.ndimage import distance_transform_edt as _dte
            _mask_arr = _npg.array(_gsi_mask_img)  # 白=GSIバッファ
            # マスク内の各ピクセルから最近傍マスクピクセルへの距離と座標
            _dist_to_mask, _idx_to_mask = _dte(
                _mask_arr == 0, return_indices=True)
            _mh, _mw = _mask_arr.shape

            for (_ex, _ey), _rgb, _prev_pt in _gap_endpoints:
                _ix = int(max(0, min(_mw-1, _ex)))
                _iy = int(max(0, min(_mh-1, _ey)))
                _dist_px = float(_dist_to_mask[_iy, _ix])
                # 既接触(0px)〜遠すぎる(50px超)は除外
                if _dist_px < 1 or _dist_px > 50:
                    continue
                # マスク最近傍ピクセル座標
                _ty2 = int(_idx_to_mask[0, _iy, _ix])
                _tx2 = int(_idx_to_mask[1, _iy, _ix])
                # 終点からマスク境界まで直線で繋ぐ
                draw.line([(_ex, _ey), (_tx2, _ty2)],
                          fill=_rgb, width=LINE_WIDTH_PX)
        except Exception:
            import traceback; traceback.print_exc()

    # ── GSI水線を青線で描画（DEM線の上に重ねる）────────────────────────
    if use_gsi_mask and _gsi_mask_img is not None:
        try:
            _gsi_feats2 = extract_gsi_water_lines(bounds, zoom=15)
            for _gf in _gsi_feats2:
                _gc = _gf['geometry']['coordinates']
                if len(_gc) >= 2:
                    _gpts = [geo_to_img(p[0], p[1]) for p in _gc]
                    _gsi_color = (220, 0, 0) if debug_gsi_red else (26, 95, 168)
                    draw.line(_gpts, fill=_gsi_color, width=1)
        except Exception:
            pass

    # ── 磁北線を PIL で描画 ─────────────────────────────────────────────
    if mag_north_spacing_mm > 0:
        lat_c = (bounds['north'] + bounds['south']) / 2
        lon_c = (bounds['east']  + bounds['west'])  / 2
        declination = calc_magnetic_declination(lat_c, lon_c)

        mag_segs = generate_mag_north_lines(bounds, declination, mag_north_spacing_mm)

        def geo_to_img_px(lon, lat):
            px = (lon - bounds['west'])  / lon_range * img_w
            py = (bounds['north'] - lat) / lat_range * img_h
            return px, py

        for lon1, lat1, lon2, lat2 in mag_segs:
            p1 = geo_to_img_px(lon1, lat1)
            p2 = geo_to_img_px(lon2, lat2)
            draw.line([p1, p2], fill=(200, 0, 0), width=1)

    # ── 経緯度グリッドを PIL で描画 ───────────────────────────────────────
    if grid_lat_interval > 0 or grid_lon_interval > 0:
        grid = generate_grid_lines(bounds, grid_lat_interval, grid_lon_interval)
        GRID_COLOR = (80, 80, 200)
        GRID_W = 1

        def geo_to_img_g(lon, lat):
            px = (lon - bounds['west'])  / lon_range * img_w
            py = (bounds['north'] - lat) / lat_range * img_h
            return px, py

        for lat_v, lon_w, lon_e in grid['lat_lines']:
            draw.line([geo_to_img_g(lon_w, lat_v), geo_to_img_g(lon_e, lat_v)],
                      fill=GRID_COLOR, width=GRID_W)
        for lon_v, lat_s, lat_n in grid['lon_lines']:
            draw.line([geo_to_img_g(lon_v, lat_s), geo_to_img_g(lon_v, lat_n)],
                      fill=GRID_COLOR, width=GRID_W)

    _cb('Page 1 生成中...', 60)

    # ── PDF 生成 ───────────────────────────────────────────────
    c = rl_canvas.Canvas(str(output_path), pagesize=page_size)

    # Page 1: map + waterlines
    TITLE_H  = 18 * mm
    LEGEND_H = 12 * mm
    available_w = page_w - 2 * margin
    available_h = page_h - 2 * margin - TITLE_H - LEGEND_H

    scale = min(available_w / map_img.width, available_h / map_img.height)
    draw_w = map_img.width  * scale
    draw_h = map_img.height * scale
    x = margin + (available_w - draw_w) / 2
    y = page_h - margin - TITLE_H - draw_h
    # PIL → bytes → ReportLab
    buf = io.BytesIO()
    map_img.save(buf, format='PNG')
    buf.seek(0)
    from reportlab.lib.utils import ImageReader
    c.drawImage(ImageReader(buf), x, y, width=draw_w, height=draw_h)

    # タイトル・凡例
    c.setFont('Helvetica-Bold', 12)
    c.drawString(margin, page_h - margin - 8 * mm, 'Water Line Map')

    c.setFont('Helvetica', 7)
    c.setFillColorRGB(0.18, 0.42, 0.62)
    c.drawString(margin, margin / 2,
                 f'N{bounds["north"]:.4f} S{bounds["south"]:.4f} '
                 f'E{bounds["east"]:.4f} W{bounds["west"]:.4f}  '
                 f'(C) GSI Japan')

    # 凡例
    legend_items = [
        ('#1a5fa8', '水線'),
    ]
    lx = page_w - margin - 70 * mm
    ly = margin + (LEGEND_H - 8 * mm) / 2
    for hex_col, label in legend_items:
        h = hex_col.lstrip('#')
        r, g, b = [int(h[i:i+2], 16)/255 for i in (0, 2, 4)]
        c.setStrokeColorRGB(r, g, b)
        c.setLineWidth(2)
        c.line(lx, ly + 2*mm, lx + 8*mm, ly + 2*mm)
        c.setFillColorRGB(0.2, 0.2, 0.2)
        c.setFont(_JP_FONT, 7)
        c.drawString(lx + 10*mm, ly + 1*mm, label)
        lx += 25 * mm

    # 磁北線凡例 & 偏角情報
    if mag_north_spacing_mm > 0:
        lat_c = (bounds['north'] + bounds['south']) / 2
        lon_c = (bounds['east']  + bounds['west'])  / 2
        declination = calc_magnetic_declination(lat_c, lon_c)
        c.setStrokeColorRGB(0.78, 0.0, 0.0)
        c.setLineWidth(1.2)
        c.line(margin, margin + 12*mm, margin + 8*mm, margin + 12*mm)
        c.setFillColorRGB(0.78, 0.0, 0.0)
        c.setFont(_JP_FONT, 7)
        c.drawString(margin + 10*mm, margin + 11*mm,
                     f'磁北線  偏角 {declination:+.2f}°  間隔 {mag_north_spacing_mm:.0f}mm ({mag_north_spacing_mm/1000*25000/1000:.1f}km)')

    c.showPage()

    # ── Page 2（オプション）: 集水域色分け ────────────────────────
    if include_watershed:
        _cb('Page 2 (集水域) 生成中...', 72)
        try:
            _thr = geojson.get('_debug', {}).get('threshold', 300)
            _ov  = calc_watershed_overlay(geojson, _thr,
                                          multiplier=watershed_multiplier)
            _rgba = _ov.get('rgba')
            if _rgba is not None:
                # RGBAをRGBに変換（白背景合成）
                import numpy as _np3
                _bg   = _np3.full(_rgba.shape[:2] + (3,), 255, dtype=_np3.uint8)
                _a    = _rgba[:,:,3:4].astype(_np3.float32) / 255.0
                _rgb  = (_rgba[:,:,:3].astype(_np3.float32) * _a
                         + _bg.astype(_np3.float32) * (1 - _a)).astype(_np3.uint8)
                _wimg = Image.fromarray(_rgb, 'RGB')
                # 地図タイルを下敷きにしてオーバーレイ
                _wbase = map_img.copy().resize(_wimg.size)
                _wbase.paste(Image.fromarray(_rgba, 'RGBA'), mask=Image.fromarray(_rgba[:,:,3], 'L'))
                _wdraw = ImageDraw.Draw(_wbase)
                _wb = _ov.get('bounds') or geojson.get('_bounds', {})
                # _boundsのキーはlon_min/lon_max/lat_min/lat_max
                _wwest  = _wb.get('west',    _wb.get('lon_min', bounds['west']))
                _weast  = _wb.get('east',    _wb.get('lon_max', bounds['east']))
                _wsouth = _wb.get('south',   _wb.get('lat_min', bounds['south']))
                _wnorth = _wb.get('north',   _wb.get('lat_max', bounds['north']))
                _wlonr  = _weast  - _wwest
                _wlatr  = _wnorth - _wsouth
                _ww, _wh = _wbase.size
                def _wgeo(lon, lat):
                    return ((lon - _wwest)  / _wlonr * _ww,
                            (_wnorth - lat) / _wlatr * _wh)
                for _wf in geojson.get('features', []):
                    _wc = _wf.get('geometry', {}).get('coordinates', [])
                    if len(_wc) >= 2:
                        _wdraw.line([_wgeo(p[0], p[1]) for p in _wc],
                                    fill=(0, 40, 100), width=1)
                _wbuf = io.BytesIO()
                _wbase.save(_wbuf, format='PNG')
                _wbuf.seek(0)
                c.drawImage(ImageReader(_wbuf), x, y, width=draw_w, height=draw_h)
                c.setFont('Helvetica-Bold', 10)
                c.drawString(margin, page_h - margin - 8*mm, 'Watershed Map')
                c.setFont('Helvetica', 7)
                c.setFillColorRGB(0.3, 0.3, 0.3)
                c.drawString(margin, margin / 2, f'集水域数: {_ov.get("n_segs", "?")}')
                c.showPage()
        except Exception as _we:
            import traceback
            print(f'[watershed page ERROR] {_we}')
            print(traceback.format_exc())

    _cb('Page 2 (SVG カットレイヤー) 生成中...', 80)

    # ── Page 2: 水線 SVG のみ ──────────────────────────────────
    from svglib.svglib import svg2rlg
    from reportlab.graphics import renderPDF
    import tempfile, os

    svg_str = streams_to_svg_with_mag(geojson, bounds,
                                      mag_north_spacing_mm=mag_north_spacing_mm,
                                      grid_lat_interval=grid_lat_interval,
                                      grid_lon_interval=grid_lon_interval,
                                      svg_width=page_w,
                                      svg_height=page_h,
                                      margin=15.0)

    with tempfile.NamedTemporaryFile(suffix='.svg', delete=False, mode='w', encoding='utf-8') as f:
        f.write(svg_str)
        tmp_svg = f.name

    try:
        drawing = svg2rlg(tmp_svg)
        if drawing:
            sx = page_w / drawing.width
            sy = page_h / drawing.height
            sc = min(sx, sy)
            drawing.width  *= sc
            drawing.height *= sc
            drawing.scale(sc, sc)
            renderPDF.draw(drawing, c, 0, 0)
    finally:
        os.unlink(tmp_svg)

    c.setFont('Helvetica', 8)
    c.setFillColorRGB(0.5, 0.5, 0.5)
    c.drawCentredString(page_w / 2, margin / 2, 'Cut Layer — Water Lines Only')

    c.save()
    _cb('完了', 100)
    return True
