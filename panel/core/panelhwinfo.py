"""显存 / 内存探测与估算、GPU 进程占用（从 app.py 抽出）。

只依赖 subprocess/nvidia-smi 与 panelpaths 里的常量，不反向依赖进程管理。
"""
from __future__ import annotations

import ctypes
import json
import subprocess
import time
from pathlib import Path

from config import PANEL_DIR, cfg_get
from core import atomicfile
from core.panelpaths import CREATE_NO_WINDOW, IS_WIN

def decode_bytes(b: bytes) -> str:
    for enc in ("utf-8", "gbk"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            continue
    return b.decode("utf-8", "replace")


VRAM_CACHE = PANEL_DIR / "data" / "pool-vram.json"


def _cpu_moe(values: dict, role: str) -> bool:
    section = "gpu" if role == "base" else role
    extra = cfg_get(values, section, "extra_args", "")
    return "--cpu-moe" in extra or "--override-tensor" in extra


def estimate_vram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少显存。

    q4_0 KV 的经验系数是 0.45 MiB /（1024 ctx × 1 层）——用本机 9B
    ctx 65536 / ngl 35 实测约 1.0 GB 反推出来的。
    ``--cpu-moe``（或 override-tensor 把专家放 CPU）时权重不在显存里，
    只算 KV；否则权重按文件大小算（保守）。
    """
    ctx = float(info.get("ctx") or 0)
    ngl = float(info.get("ngl") or 0)
    kv_mb = (ctx / 1024.0) * ngl * 0.45
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    if _cpu_moe(values, role):
        # --cpu-moe 只把「专家」放内存；注意力/输出层仍在显存，
        # 实测约占文件体积的 5%（20.6 GB 的 3.6 实测约 1.1 GB）
        weights_mb = size_mb * 0.05
    else:
        weights_mb = size_mb
    return int(weights_mb + kv_mb)


def estimate_ram_mb(values: dict, role: str, info: dict) -> int:
    """粗估某个实例占多少系统内存。

    - ``--cpu-moe``：专家权重整块放在内存里，约占文件 90%
    - 普通模型：权重走 mmap（页面缓存，可回收），只按 10% 计工作集
    - 两层 KV：cpu-moe 时没上显存的那部分层 KV 也在内存里（按 48 层估）
    """
    size_mb = (info.get("size") or 0) / (1024 * 1024)
    ctx = float(info.get("ctx") or 0)
    ngl = float(info.get("ngl") or 0)
    if _cpu_moe(values, role):
        weights = size_mb * 0.9
        kv = (ctx / 1024.0) * max(0.0, 48.0 - ngl) * 0.45
    else:
        weights = size_mb * 0.1
        kv = 0.0
    return int(weights + kv)


def load_vram_cache() -> dict:
    try:
        data = json.loads(VRAM_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def vram_cache_measured(port: int) -> dict:
    """兼容旧版纯整数缓存 {port: mb} 与新版 {port: {vram, ram}}。"""
    entry = load_vram_cache().get(str(port))
    if isinstance(entry, dict):
        return {"vram": int(entry.get("vram") or 0), "ram": int(entry.get("ram") or 0)}
    if isinstance(entry, (int, float)):
        return {"vram": int(entry), "ram": 0}
    return {"vram": 0, "ram": 0}


def save_vram_cache(data: dict) -> None:
    try:
        atomicfile.write_json(VRAM_CACHE, data)
    except OSError:
        pass


def gpu_process_mem(force: bool = False) -> dict:
    """每个 PID 的显存占用（MiB）。取不到就返回空字典。同样缓存，避免轮询时反复拉 nvidia-smi。"""
    now = time.time()
    if not force and _GPUP_CACHE["at"] and (now - _GPUP_CACHE["at"]) < GPU_TTL:
        return _GPUP_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
            capture_output=True, timeout=6, creationflags=CREATE_NO_WINDOW)
    except Exception:  # noqa: BLE001
        out = None
    mem = {}
    if out is not None:
        for line in decode_bytes(out.stdout).splitlines():
            parts = [x.strip() for x in line.split(",")]
            if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
                mem[int(parts[0])] = int(parts[1])
    _GPUP_CACHE["at"] = now
    _GPUP_CACHE["data"] = mem
    return mem


_CH_CACHE = {"at": 0.0, "data": None}


def memory_channels(force: bool = False) -> dict:
    """内存通道数与理论带宽（GB/s）。

    MoE 把专家放 CPU 时，真正的瓶颈是内存带宽：单通道和双通道能差一倍，
    所以估算必须知道这个数。探不到就返回 count=0，调用方回退到保守系数。

    返回 {count, speed_mts, bandwidth_gbs, source}
    """
    import subprocess
    import time as _t

    if not force and _CH_CACHE["data"] and _t.time() - _CH_CACHE["at"] < 600:
        return dict(_CH_CACHE["data"])
    out = {"count": 0, "speed_mts": 0, "bandwidth_gbs": 0.0, "source": "unknown"}
    try:
        if IS_WIN:
            ps = ("Get-CimInstance Win32_PhysicalMemory | "
                  "Select-Object Capacity,Speed | ConvertTo-Json -Compress")
            done = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                                  capture_output=True, text=True, timeout=8)
            import json as _json
            raw = (done.stdout or "").strip() or "[]"
            rows = _json.loads(raw)
            if isinstance(rows, dict):
                rows = [rows]
            rows = [r for r in rows if int(r.get("Capacity") or 0) > 0]
            if rows:
                out["count"] = len(rows)
                speeds = [int(r.get("Speed") or 0) for r in rows if int(r.get("Speed") or 0) > 0]
                out["speed_mts"] = max(speeds) if speeds else 0
                out["source"] = "Win32_PhysicalMemory"
        else:
            done = subprocess.run(["dmidecode", "-t", "memory"],
                                  capture_output=True, text=True, timeout=6)
            if done.returncode == 0:
                size = speed = 0
                cnt = 0
                for line in done.stdout.splitlines():
                    s = line.strip()
                    if s.startswith("Size:") and "No Module" not in s and "Unknown" not in s:
                        cnt += 1
                    elif s.startswith("Speed:") and "MT/s" in s:
                        try:
                            speed = max(speed, int(s.split()[1]))
                        except (IndexError, ValueError):
                            pass
                size = cnt
                if size:
                    out.update(count=size, speed_mts=speed, source="dmidecode")
    except Exception:  # noqa: BLE001
        pass
    if out["count"] and out["speed_mts"]:
        # DDR: 带宽 = MT/s × 8 Byte × 通道数 / 1000
        out["bandwidth_gbs"] = round(out["speed_mts"] * 8 * out["count"] / 1000.0, 1)
    _CH_CACHE["at"] = _t.time()
    _CH_CACHE["data"] = dict(out)
    return out


def memory_info(pid: int = 0):
    """系统内存占用（GB）+ llama-server 进程工作集，用于面板的内存条。"""
    info = {"total_gb": 0.0, "used_gb": 0.0, "percent": 0, "proc_gb": 0.0}
    gb = 1024.0 ** 3
    if not IS_WIN:
        try:
            vals = {}
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, rest = line.partition(":")
                vals[k.strip()] = int(rest.strip().split()[0]) * 1024
            total = vals.get("MemTotal", 0)
            avail = vals.get("MemAvailable", vals.get("MemFree", 0))
            if total:
                info["total_gb"] = round(total / gb, 1)
                info["used_gb"] = round((total - avail) / gb, 1)
                info["percent"] = int(round((total - avail) * 100.0 / total))
            if pid:
                for line in Path(f"/proc/{int(pid)}/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        info["proc_gb"] = round(int(line.split()[1]) * 1024 / gb, 1)
                        break
        except Exception:
            pass
        return info
    try:
        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        st = MEMORYSTATUSEX()
        st.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
            info["total_gb"] = round(st.ullTotalPhys / gb, 1)
            info["used_gb"] = round((st.ullTotalPhys - st.ullAvailPhys) / gb, 1)
            info["percent"] = int(st.dwMemoryLoad)
    except Exception:
        pass

    if pid:
        try:
            class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
                _fields_ = [
                    ("cb", ctypes.c_ulong),
                    ("PageFaultCount", ctypes.c_ulong),
                    ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t),
                    ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                    ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t),
                ]

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if handle:
                try:
                    counters = PROCESS_MEMORY_COUNTERS()
                    counters.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                    if ctypes.windll.psapi.GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
                        info["proc_gb"] = round(counters.WorkingSetSize / gb, 2)
                finally:
                    ctypes.windll.kernel32.CloseHandle(handle)
        except Exception:
            pass
    return info

def gpu_info(force: bool = False):
    """GPU 名称/总显存/已用显存。缓存 2.5s：面板每 2.5s 轮询，不缓存等于一直拉 nvidia-smi。

    需要精确读数的地方（测显存增量、一键推荐）传 force=True。
    """
    now = time.time()
    if not force and _GPU_CACHE["at"] and (now - _GPU_CACHE["at"]) < GPU_TTL:
        return _GPU_CACHE["data"]
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=4, creationflags=CREATE_NO_WINDOW,
        )
        line = out.stdout.strip().splitlines()[0]
        parts = [p.strip() for p in line.split(",")]
        data = {"name": parts[0], "total_mb": int(float(parts[1])), "used_mb": int(float(parts[2]))}
    except Exception:
        data = None
    _GPU_CACHE["at"] = now
    _GPU_CACHE["data"] = data
    return data

_GPU_CACHE = {"at": 0.0, "data": None}
_GPUP_CACHE = {"at": 0.0, "data": {}}
GPU_TTL = 2.5
