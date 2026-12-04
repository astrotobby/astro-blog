#!/usr/bin/env python3
"""Read-only hardware readiness check for an experimental LTX-2.5 trial.

This script does not install packages, download model weights, or start inference.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path
from typing import Any

OFFICIAL_MIN_GPU_GIB = 32.0
MIN_SYSTEM_RAM_GIB = 32.0
MIN_FREE_DISK_GIB = 100.0
DUAL_GPU_MIN_DEVICE_GIB = 14.0


def assess_hardware(
    gpu_vram_gib: list[float],
    system_ram_gib: float,
    free_disk_gib: float,
) -> dict[str, Any]:
    """Classify official readiness vs an unverified dual-GPU trial profile.

    Aggregate VRAM is reported but is not treated as equivalent to one 32-GiB
    GPU. The dual-GPU classification is only a candidate for manual testing with
    a separately audited tensor-parallel notebook.
    """
    values = [max(0.0, float(value)) for value in gpu_vram_gib]
    ram = max(0.0, float(system_ram_gib))
    disk = max(0.0, float(free_disk_gib))
    total_vram = sum(values)
    max_single = max(values, default=0.0)
    ram_ok = ram >= MIN_SYSTEM_RAM_GIB
    disk_ok = disk >= MIN_FREE_DISK_GIB
    official_gpu_ok = max_single >= OFFICIAL_MIN_GPU_GIB
    official_ready = official_gpu_ok and ram_ok and disk_ok

    dual_gpu_candidate = (
        len(values) >= 2
        and min(values) >= DUAL_GPU_MIN_DEVICE_GIB
        and total_vram >= 2 * DUAL_GPU_MIN_DEVICE_GIB
        and ram_ok
        and disk_ok
    )

    blockers: list[str] = []
    if not values:
        blockers.append("No NVIDIA CUDA GPU is visible.")
    elif not official_gpu_ok:
        blockers.append(
            f"No single GPU meets the official {OFFICIAL_MIN_GPU_GIB:.0f}-GiB VRAM minimum."
        )
    if not ram_ok:
        blockers.append(f"System RAM is below {MIN_SYSTEM_RAM_GIB:.0f} GiB.")
    if not disk_ok:
        blockers.append(f"Free disk is below {MIN_FREE_DISK_GIB:.0f} GiB.")

    if official_ready:
        classification = "official_minimum_met"
    elif dual_gpu_candidate:
        classification = "community_dual_gpu_trial_candidate"
        blockers.append(
            "Dual-GPU aggregate memory is not official compatibility proof; "
            "only try a reviewed community tensor-parallel notebook manually."
        )
    else:
        classification = "not_ready"

    return {
        "classification": classification,
        "gpu_count": len(values),
        "gpu_vram_gib": values,
        "total_gpu_vram_gib": round(total_vram, 2),
        "max_single_gpu_vram_gib": round(max_single, 2),
        "system_ram_gib": round(ram, 2),
        "free_disk_gib": round(disk, 2),
        "official_minimum_met": official_ready,
        "community_dual_gpu_trial_candidate": dual_gpu_candidate,
        "blockers": blockers,
        "production_enabled": False,
        "publishing_enabled": False,
    }


def _system_ram_gib() -> float:
    try:
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
        page_count = int(os.sysconf("SC_PHYS_PAGES"))
        return page_size * page_count / (1024**3)
    except (AttributeError, OSError, ValueError):
        try:
            import psutil  # type: ignore
            return float(psutil.virtual_memory().total) / (1024**3)
        except ImportError:
            return 0.0


def collect_hardware(path: Path) -> dict[str, Any]:
    gpu_vram: list[float] = []
    gpu_probe_error = None
    try:
        import torch  # type: ignore
        if torch.cuda.is_available():
            for index in range(torch.cuda.device_count()):
                props = torch.cuda.get_device_properties(index)
                gpu_vram.append(float(props.total_memory) / (1024**3))
    except Exception as exc:
        gpu_probe_error = type(exc).__name__

    try:
        free_disk = shutil.disk_usage(path).free / (1024**3)
    except OSError:
        free_disk = 0.0

    report = assess_hardware(gpu_vram, _system_ram_gib(), free_disk)
    report["probe_error"] = gpu_probe_error
    report["checked_path"] = str(path)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--path", type=Path, default=Path.cwd(),
                        help="Filesystem location whose free disk should be measured.")
    parser.add_argument("--json", action="store_true", help="Print the complete JSON report.")
    args = parser.parse_args()
    report = collect_hardware(args.path)

    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"LTX-2.5 readiness: {report['classification']}")
        print(f"GPUs: {report['gpu_count']} | VRAM: {report['gpu_vram_gib']} GiB")
        print(f"System RAM: {report['system_ram_gib']} GiB")
        print(f"Free disk: {report['free_disk_gib']} GiB")
        print(f"Official minimum met: {report['official_minimum_met']}")
        print(f"Community dual-GPU trial candidate: {report['community_dual_gpu_trial_candidate']}")
        for blocker in report["blockers"]:
            print(f"- {blocker}")
        print("Production and YouTube publishing remain disabled.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
