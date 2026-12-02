"""确定性音视频与封面图像后处理工具（基于 ffmpeg / ffprobe，零第三方 Python 依赖）。

涵盖标准流水线中的确定性媒体加工：
1. 音频无损切片（供 AI 介入点 ① 在跨时间段主题合流后做秒级二次复听校准）；
2. 视频关键帧与 PPT 画面抽取（按时间戳点穴、转场检测或等间隔抽帧至 figures/）；
3. AI 封面原画无痕镜像扩边至微信公众号标准横幅尺寸 1410 × 600（2.35:1 头条横幅 + 正中央 600 × 600 转发方卡双兼容）。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path


def parse_timestamp_seconds(ts: str) -> float:
    """将 'SS'、'MM:SS' 或 'HH:MM:SS(.ms)' 解析为总秒数。"""
    parts = [p.strip() for p in ts.strip().split(":") if p.strip()]
    if not parts:
        raise ValueError(f"无效时间格式: {ts!r}")
    nums = [float(p) for p in parts]
    if len(nums) == 1:
        return nums[0]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    if len(nums) == 3:
        return nums[0] * 3600 + nums[1] * 60 + nums[2]
    raise ValueError(f"不支持的时间格式: {ts!r}")


def format_seconds_slug(seconds: float) -> str:
    """将秒数格式化为紧凑的文件名安全时间标记（如 75.2 -> '01m15s' 或 '01h02m05s'）。"""
    total = max(0, int(round(seconds)))
    h = total // 3600
    m = (total % 3600) // 60
    s = total % 60
    if h > 0:
        return f"{h:02d}h{m:02d}m{s:02d}s"
    return f"{m:02d}m{s:02d}s"


def format_time_slug(ts: str) -> str:
    """将时间标记（如 '17:22' 或 '00:17:22.5'）转换为文件名安全片段（如 '17m22s'）。"""
    parts = [p.strip() for p in ts.strip().split(":")]
    if len(parts) == 2:
        return f"{parts[0]}m{parts[1].replace('.', '_')}s"
    if len(parts) == 3:
        return f"{parts[0]}h{parts[1]}m{parts[2].replace('.', '_')}s"
    return re.sub(r"[^0-9A-Za-z_-]+", "_", ts.strip())


def slice_audio_mp3(
    audio_path: Path,
    start: str,
    end: str,
    out_path: Path,
    ffmpeg_bin: str = "ffmpeg",
) -> Path:
    """使用 ffmpeg -c copy 毫秒级无损切出轻量级 MP3 片段，用于多模态精确时间轴校准。"""
    if not audio_path.is_file():
        raise FileNotFoundError(f"未找到源音轨文件: {audio_path}")
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-ss",
        start.strip(),
        "-to",
        end.strip(),
        "-i",
        str(audio_path),
        "-c",
        "copy",
        str(out_path),
    ]
    subprocess.run(cmd, check=True)
    return out_path


def probe_image_dimensions(image_path: Path, ffprobe_bin: str = "ffprobe") -> tuple[int, int]:
    """使用 ffprobe 读取图像像素宽高 (width, height)。"""
    if not image_path.is_file():
        raise FileNotFoundError(f"未找到图像文件: {image_path}")
    cmd = [
        ffprobe_bin,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-show_entries",
        "stream=width,height",
        "-of",
        "csv=p=0",
        str(image_path),
    ]
    res = subprocess.run(cmd, check=True, capture_output=True, text=True)
    line = res.stdout.strip().splitlines()[0].strip().rstrip(",")
    w_str, h_str = line.split(",")[:2]
    return int(w_str), int(h_str)


def pad_cover_banner(
    src_image: Path,
    dest_image: Path,
    target_width: int = 1410,
    target_height: int = 600,
    max_strip_ratio: float = 0.22,
    ffmpeg_bin: str = "ffmpeg",
    ffprobe_bin: str = "ffprobe",
) -> tuple[int, int]:
    """将 AI 生成的封面原画等比缩放到指定高度，并通过左右边缘纯净底纹水平镜像拼接（hflip + hstack）
    无痕补足至 1410 × 600（2.35:1），确保正中央 600 × 600（1:1 转发卡片安全区）绝不被裁切且两侧零接缝。
    """
    src_w, src_h = probe_image_dimensions(src_image, ffprobe_bin=ffprobe_bin)
    dest_image.parent.mkdir(parents=True, exist_ok=True)

    if (src_w, src_h) == (target_width, target_height) and src_image.suffix.lower() == dest_image.suffix.lower():
        if src_image.resolve() != dest_image.resolve():
            shutil.copy2(src_image, dest_image)
        return target_width, target_height

    scaled_w = max(1, round(src_w * target_height / src_h))
    # 若宽度差为奇数，优先微调 1px 使左右扩边严格对称
    if scaled_w < target_width and (target_width - scaled_w) % 2 == 1 and scaled_w > 2:
        scaled_w -= 1

    if scaled_w == target_width:
        vf_or_fc = ["-vf", f"scale={target_width}:{target_height}:flags=lanczos,setsar=1"]
    elif scaled_w > target_width:
        crop_x = (scaled_w - target_width) // 2
        vf_or_fc = [
            "-vf",
            f"scale={scaled_w}:{target_height}:flags=lanczos,crop={target_width}:{target_height}:{crop_x}:0,setsar=1",
        ]
    else:
        # 迭代式边缘镜像扩边：单次最大只取原画两侧安全留白带（默认 22%），16:9 原图仅需 1 次拼接；
        # 即便输入为 1:1 窄图也能自动多轮乒乓镜像，绝不将中央文字/插画镜像到两侧。
        safe_strip = max(16, int(scaled_w * max_strip_ratio))
        cur_w = scaled_w
        step = 0
        chains: list[str] = [f"[0:v]scale={scaled_w}:{target_height}:flags=lanczos,setsar=1[v0]"]
        while cur_w < target_width:
            rem = target_width - cur_w
            left_w = min(safe_strip, rem // 2 if rem > 1 else 1)
            right_w = min(safe_strip, rem - left_w)
            nxt = step + 1
            if left_w > 0 and right_w > 0:
                chains.append(f"[v{step}]split=3[c{step}][ls{step}][rs{step}]")
                chains.append(f"[ls{step}]crop={left_w}:{target_height}:0:0,hflip[lw{step}]")
                chains.append(
                    f"[rs{step}]crop={right_w}:{target_height}:{cur_w - right_w}:0,hflip[rw{step}]"
                )
                chains.append(f"[lw{step}][c{step}][rw{step}]hstack=inputs=3[v{nxt}]")
            else:
                # 仅剩 1px 尾差时单侧补齐
                chains.append(f"[v{step}]split=2[c{step}][rs{step}]")
                chains.append(f"[rs{step}]crop=1:{target_height}:{cur_w - 1}:0,hflip[rw{step}]")
                chains.append(f"[c{step}][rw{step}]hstack=inputs=2[v{nxt}]")
            cur_w += left_w + right_w
            step = nxt
        vf_or_fc = ["-filter_complex", ";".join(chains), "-map", f"[v{step}]"]

    cmd = [
        ffmpeg_bin,
        "-y",
        "-loglevel",
        "error",
        "-i",
        str(src_image),
        *vf_or_fc,
        "-frames:v",
        "1",
        "-update",
        "1",
        str(dest_image),
    ]
    subprocess.run(cmd, check=True)

    out_w, out_h = probe_image_dimensions(dest_image, ffprobe_bin=ffprobe_bin)
    if (out_w, out_h) != (target_width, target_height):
        raise RuntimeError(
            f"封面扩边尺寸校验未通过：期望 {target_width}x{target_height}，实际输出 {out_w}x{out_h}"
        )
    return out_w, out_h


def _sanitize_stem(raw: str) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", raw.strip()).strip("_")
    return cleaned or "frame"


def _unique_dest_path(out_dir: Path, stem: str, ext: str) -> Path:
    candidate = out_dir / f"{stem}.{ext}"
    idx = 2
    while candidate.exists():
        candidate = out_dir / f"{stem}_{idx}.{ext}"
        idx += 1
    return candidate


def extract_frames_at_timestamps(
    video_path: Path,
    timestamp_specs: list[str],
    out_dir: Path,
    label: str = "",
    ext: str = "jpg",
    ffmpeg_bin: str = "ffmpeg",
) -> list[Path]:
    """按指定时间点列表（支持 '01:15' 或 '01:15=slide_intro'）精准截取高清视频帧。"""
    if not video_path.is_file():
        raise FileNotFoundError(f"未找到源视频文件: {video_path}")
    if not timestamp_specs:
        raise ValueError("timestamps 不能为空")

    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{_sanitize_stem(label)}_" if label.strip() else ""
    clean_ext = ext.lstrip(".").lower() or "jpg"
    outputs: list[Path] = []

    for spec in timestamp_specs:
        item = spec.strip()
        if not item:
            continue
        if "=" in item:
            ts_str, custom_name = item.split("=", 1)
            ts_str = ts_str.strip()
            stem = f"{prefix}{_sanitize_stem(custom_name)}"
        else:
            ts_str = item
            stem = f"{prefix}{format_seconds_slug(parse_timestamp_seconds(ts_str))}"

        # 校验时间格式合法性
        parse_timestamp_seconds(ts_str)
        dest = _unique_dest_path(out_dir, stem, clean_ext)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-ss",
            ts_str,
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-q:v",
            "2",
            str(dest),
        ]
        subprocess.run(cmd, check=True)
        if not dest.is_file():
            raise RuntimeError(f"时间戳 {ts_str} 未导出帧文件（可能超出视频总时长）")
        outputs.append(dest)
    return outputs


def extract_frames_by_scan(
    video_path: Path,
    out_dir: Path,
    scene_threshold: float | None = None,
    every_sec: float | None = None,
    start: str = "",
    end: str = "",
    min_gap_sec: float = 5.0,
    max_frames: int = 30,
    label: str = "",
    ext: str = "jpg",
    ffmpeg_bin: str = "ffmpeg",
) -> list[Path]:
    """按场景切变检测（--scene）或等间隔（--every）扫描视频关键帧/PPT 画面并按真实时间戳命名导出。"""
    if not video_path.is_file():
        raise FileNotFoundError(f"未找到源视频文件: {video_path}")
    if (scene_threshold is None) == (every_sec is None):
        raise ValueError("scene_threshold 与 every_sec 必须二选一")
    if scene_threshold is not None and not (0.0 < scene_threshold < 1.0):
        raise ValueError("scene_threshold 必须在 (0, 1) 之间，推荐 0.25~0.45")
    if every_sec is not None and every_sec <= 0:
        raise ValueError("every_sec 必须大于 0")

    out_dir.mkdir(parents=True, exist_ok=True)
    clean_ext = ext.lstrip(".").lower() or "jpg"
    start_offset = parse_timestamp_seconds(start) if start.strip() else 0.0

    if scene_threshold is not None:
        gap = max(0.5, float(min_gap_sec))
        vf_expr = (
            f"select='gt(scene,{scene_threshold})*(isnan(prev_selected_t)+gte(t-prev_selected_t,{gap}))',"
            f"showinfo"
        )
        default_tag = "scene"
    else:
        vf_expr = f"fps=1/{every_sec},showinfo"
        default_tag = "shot"

    prefix = f"{_sanitize_stem(label)}_" if label.strip() else f"{default_tag}_"
    outputs: list[Path] = []

    with tempfile.TemporaryDirectory(prefix="v2w_frames_") as tmp:
        tmp_dir = Path(tmp)
        pattern = str(tmp_dir / f"raw_%04d.{clean_ext}")
        cmd = [ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "info"]
        if start.strip():
            cmd.extend(["-ss", start.strip()])
        if end.strip():
            if start.strip():
                end_sec = parse_timestamp_seconds(end)
                if end_sec <= start_offset:
                    raise ValueError(f"end ({end}) 必须大于 start ({start})")
                cmd.extend(["-t", f"{end_sec - start_offset:.3f}"])
            else:
                cmd.extend(["-to", end.strip()])
        cmd.extend([
            "-i",
            str(video_path),
            "-vf",
            vf_expr,
            "-fps_mode",
            "vfr",
            "-frames:v",
            str(max(1, int(max_frames))),
            "-q:v",
            "2",
            pattern,
        ])
        proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
        pts_list = [
            float(m.group(1))
            for m in re.finditer(r"Parsed_showinfo_[^\n]*pts_time:([0-9]+(?:\.[0-9]+)?)", proc.stderr)
        ]

        raw_files = sorted(tmp_dir.glob(f"raw_*.{clean_ext}"))
        for idx, src in enumerate(raw_files):
            rel_t = pts_list[idx] if idx < len(pts_list) else (idx * (every_sec or min_gap_sec))
            abs_t = start_offset + rel_t
            stem = f"{prefix}{format_seconds_slug(abs_t)}"
            dest = _unique_dest_path(out_dir, stem, clean_ext)
            shutil.move(str(src), str(dest))
            outputs.append(dest)

    return outputs
