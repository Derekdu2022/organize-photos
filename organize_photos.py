#!/usr/bin/env python3
"""
按日期和地点整理照片 (优化版)
- 支持命令行参数指定目录
- 支持同名文件自动重命名防覆盖
- 支持视频文件和无 EXIF 照片的修改时间兜底
- 通过 Nominatim 反向地理编码获取城市名称
"""

import os
import re
import shutil
import time
import json
import argparse
from datetime import datetime
from urllib.request import urlopen, Request
from urllib.parse import urlencode
from PIL import Image
from PIL.ExifTags import TAGS, GPSTAGS

NO_GPS_LABEL = "未知地点"
MEDIA_EXTS = (".jpg", ".jpeg", ".mp4", ".mov", ".png", ".heic")

# ── EXIF 工具 ────────────────────────────────────────────────────────────────

def dms_to_decimal(dms, ref):
    """度分秒 → 十进制度数"""
    d, m, s = dms
    decimal = float(d) + float(m) / 60 + float(s) / 3600
    if ref in ('S', 'W'):
        decimal = -decimal
    return decimal

def get_gps_and_date(img_path):
    """返回 (date_str, lat, lon)，无数据则相应字段为 None"""
    try:
        # PIL 主要支持图片，遇到视频会直接抛出异常，进入外层的兜底逻辑
        img = Image.open(img_path)
        exif = img._getexif()
    except Exception:
        return None, None, None

    if not exif:
        return None, None, None

    date_str = None
    lat = lon = None

    for tag_id, value in exif.items():
        tag_name = TAGS.get(tag_id, tag_id)

        if tag_name == "DateTime" and date_str is None:
            # "2025:04:13 17:28:54" → "2025-04-13"
            date_str = value[:10].replace(":", "-")

        elif tag_name == "GPSInfo":
            gps = {}
            for gps_tag, gps_val in value.items():
                gps[GPSTAGS.get(gps_tag, gps_tag)] = gps_val
            if "GPSLatitude" in gps and "GPSLongitude" in gps:
                try:
                    lat = dms_to_decimal(gps["GPSLatitude"],  gps.get("GPSLatitudeRef",  "N"))
                    lon = dms_to_decimal(gps["GPSLongitude"], gps.get("GPSLongitudeRef", "E"))
                except Exception:
                    pass # 容错处理：处理部分损坏的 GPS 数据

    return date_str, lat, lon

# ── 地理编码 ─────────────────────────────────────────────────────────────────

_geocode_cache = {}

def round_coord(lat, lon, decimals=2):
    """将坐标舍入用于缓存（2位小数 ≈ 1.1km）"""
    return round(lat, decimals), round(lon, decimals)

def reverse_geocode_city(lat, lon):
    """调用 Nominatim，返回城市级名称（中文）"""
    key = round_coord(lat, lon)
    if key in _geocode_cache:
        return _geocode_cache[key]

    params = urlencode({
        "lat": lat,
        "lon": lon,
        "format": "json",
        "accept-language": "zh-CN",
        "zoom": 6, 
    })
    url = f"https://nominatim.openstreetmap.org/reverse?{params}"
    req = Request(url, headers={"User-Agent": "PhotoOrganizerPro/1.1"})

    try:
        with urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode())
        addr = data.get("address", {})

        name = (
            addr.get("city") or
            addr.get("state") or
            data.get("display_name", NO_GPS_LABEL).split(",")[0]
        )
        name = re.sub(r'[\\/:*?"<>|]', "_", name).strip()
    except Exception as e:
        print(f"  [警告] 地理编码失败 ({lat:.4f}, {lon:.4f}): {e}")
        name = NO_GPS_LABEL

    _geocode_cache[key] = name
    time.sleep(1) # Nominatim 限速要求
    return name

# ── 文件操作辅助 ─────────────────────────────────────────────────────────────

def get_unique_filepath(filepath):
    """如果目标文件已存在，自动追加 _1, _2 等后缀以防止覆盖"""
    if not os.path.exists(filepath):
        return filepath
    
    base, ext = os.path.splitext(filepath)
    counter = 1
    new_filepath = f"{base}_{counter}{ext}"
    while os.path.exists(new_filepath):
        counter += 1
        new_filepath = f"{base}_{counter}{ext}"
    return new_filepath

def collect_all_media(base_dir):
    """递归收集目录下所有媒体文件"""
    results = []
    for root, _, files in os.walk(base_dir):
        for fname in files:
            if fname.startswith(".") or fname.endswith(".py"):
                continue
            if fname.lower().endswith(MEDIA_EXTS):
                results.append((fname, os.path.join(root, fname)))
    return results

def flatten_to_root(base_dir, all_media):
    """将子目录中的文件移回根目录，再删除空子目录"""
    moved = 0
    for fname, fpath in all_media:
        if os.path.dirname(fpath) == base_dir:
            continue
        
        dst = os.path.join(base_dir, fname)
        dst = get_unique_filepath(dst) # 展平时也防止重名覆盖
        
        shutil.move(fpath, dst)
        moved += 1

    # 清理空目录
    for entry in os.scandir(base_dir):
        if entry.is_dir():
            try:
                os.removedirs(entry.path)
            except OSError:
                pass
    if moved:
        print(f"  已将 {moved} 个文件移回根目录并解决潜在命名冲突")

# ── 主流程 ───────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="按日期和地点自动整理照片和视频。")
    parser.add_argument(
        "-d", "--dir", 
        default=".", 
        help="指定需要整理的相册目录路径 (默认: 当前目录)"
    )
    args = parser.parse_args()

    camera_dir = os.path.abspath(args.dir)
    if not os.path.isdir(camera_dir):
        print(f"错误: 目录 '{camera_dir}' 不存在。")
        return

    print(f"📁 目标目录: {camera_dir}")
    print("正在扫描并准备文件...")
    
    # 第零步：展平
    all_media = collect_all_media(camera_dir)
    if not all_media:
        print("没有找到受支持的媒体文件，退出。")
        return
    flatten_to_root(camera_dir, all_media)

    # 第一步：收集和提取
    root_files = [
        f for f in os.listdir(camera_dir)
        if os.path.isfile(os.path.join(camera_dir, f))
        and not f.startswith(".")
        and not f.endswith(".py")
        and f.lower().endswith(MEDIA_EXTS)
    ]
    print(f"\n共找到 {len(root_files)} 个待处理文件")

    file_info = {}
    coord_set = set()

    for fname in sorted(root_files):
        fpath = os.path.join(camera_dir, fname)
        date_str, lat, lon = get_gps_and_date(fpath)

        # 日期兜底逻辑
        if date_str is None:
            # 1. 尝试从文件名正则提取 (例如 20240101_xxx)
            m = re.match(r"(\d{4})(\d{2})(\d{2})_", fname)
            if m:
                date_str = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
            else:
                # 2. 终极兜底：使用文件最后修改时间
                mtime = os.path.getmtime(fpath)
                date_str = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d")

        file_info[fname] = (date_str, lat, lon)

        if lat is not None and lon is not None:
            coord_set.add(round_coord(lat, lon))

    # 第二步：地理编码
    unique_coords = list(coord_set)
    if unique_coords:
        print(f"\n需要反向地理编码的唯一坐标：{len(unique_coords)} 个")
        for i, (rlat, rlon) in enumerate(unique_coords, 1):
            city = reverse_geocode_city(rlat, rlon)
            print(f"  [{i}/{len(unique_coords)}] ({rlat}, {rlon}) → {city}")
    else:
        print("\n未发现有效的 GPS 坐标，全部归入未知地点。")

    # 第三步：移动文件
    print("\n开始归档文件...")
    moved = 0
    folder_summary = {}

    for fname in sorted(root_files):
        date_str, lat, lon = file_info[fname]
        city_name = reverse_geocode_city(lat, lon) if lat is not None else NO_GPS_LABEL

        dest_dir = os.path.join(camera_dir, date_str, city_name)
        os.makedirs(dest_dir, exist_ok=True)

        src = os.path.join(camera_dir, fname)
        dst_base = os.path.join(dest_dir, fname)
        dst = get_unique_filepath(dst_base) # 防覆盖重命名

        key = f"{date_str}/{city_name}"
        folder_summary[key] = folder_summary.get(key, 0) + 1

        shutil.move(src, dst)
        moved += 1

    # 汇总输出
    print("\n✅ 整理完成！")
    print(f"   成功处理：{moved} 个文件\n")
    print("目录汇总：")
    
    from collections import defaultdict
    by_date = defaultdict(dict)
    for key, count in folder_summary.items():
        date_part, city_part = key.split("/", 1)
        by_date[date_part][city_part] = count
        
    for date_part in sorted(by_date):
        print(f"  📁 {date_part}/")
        for city_part, count in sorted(by_date[date_part].items()):
            print(f"      └─ {city_part}  ({count} 个文件)")

if __name__ == "__main__":
    main()


