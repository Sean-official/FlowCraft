"""Exercise only FlowCraft's synthetic control host on its private Windows desktop."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile
import time
import uuid

from flowcraft.computer.input_observation import InputIsolationMonitor
from flowcraft.computer.private_desktop import native_runtime_available
from flowcraft.computer.records import read_record
from flowcraft.computer.task_service import BASE, run_file
from flowcraft.records import durable_json


SAMPLE = "FlowCraft 合成订单"
# The multiline edit is exposed as "document" or "edit" depending on the
# accessibility provider. The fixture policy also checks the exact control HWND.
EDIT = {"capability": "type_text.replace"}
CHECK = {"role": "checkbox", "label": "Enable option"}
STEPS = [
    {"action": "type_text", "target": EDIT, "mode": "replace", "text": SAMPLE},
    {"action": "click", "target": CHECK},
]


def scenario(count):
    return {"steps": STEPS[:count], "expect": [
        {"target": EDIT, "value": SAMPLE if count else ""},
        {"target": CHECK, "toggle_state": "on" if count == 2 else "off"},
    ]}


def measurements(monitor):
    summary = {key: monitor.get(key) for key in (
        "sample_count", "sample_errors", "observed_change_counts", "no_input_changes_observed",
        "first_change_ms", "max_cursor_distance_px", "elapsed_seconds",
    )}
    for key in ("pointer_motion", "isolation_diagnostics"):
        if key in monitor:
            summary[key] = monitor[key]
    return summary


def summarize(result, evidence, monitor, count=2):
    ledger = result.get("session_ledger") or {}
    text = SAMPLE if count else ""
    effects = (evidence.get("text_sha256") == hashlib.sha256(text.encode()).hexdigest()
               and evidence.get("checkbox_checked") is (count == 2))
    cleanup = all(value is True for value in (
        result.get("desktop_released"), result.get("worker_released"),
        (result.get("cleanup") or {}).get("confirmed"), evidence.get("cleanup_confirmed"),
    ))
    verified = ledger.get("state") == "CLEAR" and ledger.get("verified_count") == count
    isolation = monitor.get("no_input_changes_observed") is True and not monitor.get("running")
    return {
        "passed": bool(result.get("passed") and effects and cleanup and verified and isolation),
        "task_verified": bool(result.get("passed") and effects and cleanup and verified),
        "task": result["task"]["state"], "effects_verified": effects, "cleanup_confirmed": cleanup,
        "release": {"launcher": evidence.get("launcher_released"), "target": evidence.get("target_released"),
                    "worker": result.get("worker_released"), "desktop": result.get("desktop_released")},
        "ledger": ledger.get("state"), "verified_count": ledger.get("verified_count"),
        "input_monitor": measurements(monitor),
    }


def run_case(count, seconds=0, *, correlate_pointer_motion=False):
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        path = Path(folder) / "task.json"
        path.write_text(json.dumps(scenario(count)), encoding="utf-8")
        with InputIsolationMonitor(correlate_pointer_motion=correlate_pointer_motion) as monitor:
            started = time.monotonic()
            result = run_file(path, "native-fixture")
            if result.get("passed"):
                time.sleep(max(0, seconds - (time.monotonic() - started)))
    directory = BASE / "runs" / result["run_id"]
    evidence_path = directory / "fixture-evidence.json"
    evidence = read_record(evidence_path) if evidence_path.is_file() else {}
    summary = summarize(result, evidence, monitor.report(), count)
    durable_json(directory / "acceptance.json", summary)
    return {"directory": str(directory), **summary}


def diagnose(seconds, *, correlate_pointer_motion=False):
    phases = {}
    overall = (InputIsolationMonitor(correlate_pointer_motion=True)
               if correlate_pointer_motion else InputIsolationMonitor())
    with overall:
        with InputIsolationMonitor() as idle:
            time.sleep(seconds)
        phases["idle"] = {"input_monitor": measurements(idle.report())}
        for count, name in enumerate(("observe", "replace", "full")):
            phases[name] = run_case(count, seconds)
            if not phases[name]["task_verified"]:
                break
    readings = [phase["input_monitor"] for phase in phases.values()]
    matched = len(readings) == 4 and all(abs(row["elapsed_seconds"] - seconds) <= .25 for row in readings)
    observation = measurements(overall.report())
    verified = all(item.get("task_verified", True) for item in phases.values())
    passed = (matched and verified and observation["no_input_changes_observed"]
              and all(row["no_input_changes_observed"] for row in readings))
    report = {"passed": passed, "matched_windows": matched, "target_seconds": seconds,
              "input_monitor": observation, "phases": phases}
    path = BASE / ("diagnosis-" + str(uuid.uuid4()) + ".json")
    durable_json(path, report)
    return {"report": str(path), **report}


def observe_pointer(seconds):
    """Test the mouse timing signal only. Do not launch a CU worker or persist this reading."""
    with InputIsolationMonitor(correlate_pointer_motion=True) as monitor:
        time.sleep(seconds)
    result = measurements(monitor.report())
    motion = result['pointer_motion']
    available = motion['status'] == 'available' and motion.get('release_confirmed') is True
    if not available or result['sample_errors']:
        note = '采样不可用或不完整，本次无法判断鼠标变化来源。'
    elif not result['observed_change_counts']['cursor']:
        note = '本次未观察到指针移动，无法检验移动时的关联效果。'
    else:
        count = result['observed_change_counts']['cursor']
        matched = motion['device_correlated_changes']
        note = (f'观察到 {count} 次指针位置变化，{matched} 次与鼠标设备的相对移动信号同时出现，'
                f'{count-matched} 次来源不明。时间重合不能确定操作者。')
    return {'mode':'observation_only', 'sampling_ok': available and not result['sample_errors'],
            'message':note, 'input_monitor':result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--diagnose", action="store_true", help="Compare idle, observe, replace and full input.")
    mode.add_argument("--observe-pointer", action="store_true", help="Check pointer motion correlation without launching an application")
    mode.add_argument("--check", action="store_true", help="Check Windows driver imports without launching any window.")
    parser.add_argument("--seconds", type=int, choices=range(1, 121), metavar="N", default=12)
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    args = parser.parse_args()
    if args.observe_pointer:
        if args.no_pointer_motion:
            parser.error('--observe-pointer needs device timing correlation')
        print(f'仅观察鼠标移动 {args.seconds} 秒。可以正常移动鼠标，不会启动应用或发送输入。', flush=True)
        sample = observe_pointer(args.seconds)
        print(json.dumps(sample, ensure_ascii=False))
        return 0 if sample['sampling_ok'] else 2
    ready = native_runtime_available()
    if args.check or not ready:
        print(json.dumps({"runtime_available": ready, "started": False,
                          "message": "本机后台组件可加载，尚未验证实际窗口。" if ready else
                          "请在 Windows 上运行 scripts/bootstrap.ps1 安装后台组件，再重新检查。"}, ensure_ascii=False))
        return 0 if ready else 2
    BASE.mkdir(parents=True, exist_ok=True)
    summary = (diagnose(args.seconds, correlate_pointer_motion=not args.no_pointer_motion) if args.diagnose
               else run_case(2, correlate_pointer_motion=not args.no_pointer_motion))
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
