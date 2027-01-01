"""本机实机复验入口。python -m tools.acceptance --status 仅核对匿名试听文件。
python -m tools.acceptance --export FILE 只读复验导出并汇总缺项。
无参数时选择操作。只有主动选择试听才播放，分数保留在私有目录。
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from hashlib import sha256

from aisounds.paths import CHECKS, REPO, load_json
from tools.audit_device_export import audit_file
from tools.review import CODES, listen, ratings

# Fixed order shared with the first-round anonymous evaluation.
RUN = "regression-20270101-000212-8cb3"


def check_samples(folder):
    mapping = load_json(folder / "reveal.json")
    saved = ratings(folder, "human")
    if set(mapping) != set(CODES) or saved["source"] != "human" or saved["run"] != RUN:
        raise ValueError("invalid run")
    if not saved["records"].keys() <= set(CODES) or saved["frozen"] != (
        len(saved["records"]) == len(CODES)
    ):
        raise ValueError("invalid ratings")
    for code in CODES:
        path = folder / "blind" / (code + ".wav")
        if path.resolve() != path or sha256(path.read_bytes()).hexdigest() != mapping[code]["sha256"]:
            raise ValueError("file mismatch")
        if code in saved["records"] and saved["records"][code]["sha256"] != mapping[code]["sha256"]:
            raise ValueError("old file mismatch")
    return len(saved["records"])


def show_review(folder):
    done = check_samples(folder)
    print(f"一期匿名音频已核对 30 条，真人已评 {done}/30 条。助手的评分另存。")


def yes(flag):
    return "是" if flag else "否"


def show_keys(label, keys):
    if keys:
        print(f"    {label}　" + "、".join(keys))


def timing(label, scores, total):
    n = scores["n"]
    if not n:
        return f"{label} 0/{total}，暂无计时"
    return f"{label} {n}/{total}，P50 {scores['p50']:g} 毫秒，P95 {scores['p95']:g} 毫秒"


def show_call(key, session):
    if not session.get("attempts") and not session.get("has_stats"):
        return
    info = f"第 {session['call_number']} 次连接" if session["call_number"] else "未关联通话"
    if key == "headset":
        info += f"　连续收发 15 分钟有记录 {yes(session['linked_15min'])}"
    if not session["consistent"]:
        info += "　通话统计需要复核"
    print(f"  {info}　场景 {session.get('scenes_seen', 0)}/60")
    if session["has_stats"]:
        tx = f"{session['max_tx_gap_ms']:g} 毫秒" if session["tx_gap_recorded"] else "未记录"
        print(
            f"    最长接收间隔 {session['max_rx_gap_ms']:g} 毫秒，最长发送间隔 {tx}，"
            f"发送调度延迟超过 80 毫秒 {session.get('sender_stalls', '未记录')} 次"
        )
    if session["long_gap_review"]:
        print("    检测到至少 1 秒的音频帧间隔。请复核连接后重新测量连续收发。")
    if not session.get("attempts"):
        return
    show_keys("本次待测", session["missing"])
    for which, label in (("first", "首测"), ("latest", "各题最近一次")):
        if which == "latest" and not session["retested_required"]:
            break
        row = session[which]
        if row["mixed_attempt_numbers"]:
            label += "（含不同轮次，不能计为整组重测）"
        print(f"    {label}　必测资料齐全 {yes(row['all_required_measurements'])}")
        if key == "headset":
            print("    " + timing("问答首音", row["latency"], 30))
        print("    " + timing("打断静音", row["silence"], 20))
        if session["scenes_seen"] == 60:
            print(
                f"    漏停 {row['misses']}/20，附和误停 {row['false_stops']}/20，"
                f"停顿误截或失败 {row['early_or_failed']}/10，回声误触 {row['echo_triggers']}/10"
            )
        show_keys("提交未通过", row["failed"])
        show_keys("测量缺口", row["measurement_gaps"])
        checks = []
        if key == "headset" and row["questions_with_15min"]:
            checks.append(f"问答数值达标 {yes(row['questions_met'])}")
        if row["scene_measurements_complete"]:
            checks.append(f"场景数值达标 {yes(row['scenes_met'])}")
            checks.append(f"静音和续播附加检查达标 {yes(row['scenes_strict_met'])}")
        if checks and session["consistent"]:
            print("    " + "，".join(checks))


def display(raw):
    result = audit_file(raw.strip().strip('"'))
    if not result["supported_schema"]:
        print("无法识别文件版本。请在「设备复验」里重新导出。")
        return
    if result["synthetic_hint"]:
        print("这是模拟导出，不能用来确认实物。")
    if not result["call_links_in_schema"]:
        print("导出格式缺少通话关联，请用当前工作台重新导出。")
    if not all(result[f] for f in ("summary_matches", "limits_match", "header_matches", "in_call_order")):
        print("导出头、顺序、阈值或汇总与本地核对结果有出入，请复查原始文件。")
    if (
        result["invalid_record_count"]
        or result["invalid_session_count"]
        or result["identical_record_copies"]
    ):
        print("发现不完整或重复记录，不能据此判断全部通过。")
    for key, label in (("headset", "耳麦"), ("speaker", "扬声器")):
        m = result["modes"][key]
        if not m["attempts"]:
            print(f"{label}　这份导出没有相应记录。")
            continue
        print(
            f"{label}　已记录 {m['required_seen']}/{m['required']} 题，"
            f"重测 {m['retest_attempts']} 次，计时不全 {m['attempts_with_measurement_gaps']} 次。"
        )
        if m["unlinked_attempts"]:
            print(f"  缺少有效通话编号的记录有 {m['unlinked_attempts']} 条。")
            show_keys("待测编号", m["missing"])
        for session in m["sessions"]:
            show_call(key, session)
    print("本文件两种模式的资料均齐全　" + yes(result["export_complete"]))
    print("以上按同一连接分别核对首测和各题最近一次。请保留原件并人工确认设备、听感和重测原因。")


def menu():
    folder = CHECKS / RUN
    print("\n清禾  ·  实机复验\n")
    print("  1　打开对话工作台。若原来仅开朗读，会结束当前朗读服务。")
    print("  2　真人试听。选择后会实际播放，在输入分数时用 q 暂停，下次从未评的题目继续。")
    print("  3　核对工作台导出的本地 JSON 文件，查看漏测项目。")
    print("  4　仅核对匿名试听文件和评分进度。")
    print("  Q　退出，不影响已经打开的工作台。\n")
    while True:
        choice = input("请选择 1–4 或 Q  > ").strip().lower()
        if not choice or choice == "q":
            return 0
        if choice == "1":
            print("接好耳麦后点「开始对话」，接通再点「设备复验」。耳麦需显示已记录 15 分钟连续收发。")
            print("测完请先导出记录，再点「返回对话」和「结束」。换好设备后重新接通。")
            subprocess.run([sys.executable, "-m", "aisounds.launch", "--phase", "2"], cwd=REPO, check=True)
        elif choice == "2":
            show_review(folder)
            listen(folder)
        elif choice == "3":
            filename = input("把导出的 JSON 文件拖到这里或粘贴路径后按回车  > ")
            if filename.strip():
                display(filename)
        elif choice == "4":
            show_review(folder)
        else:
            print("没有执行操作。")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--status", action="store_true")
    g.add_argument("--export")
    args = ap.parse_args()
    try:
        if args.status:
            show_review(CHECKS / RUN)
        elif args.export is not None:
            display(args.export)
        else:
            return menu()
        return 0
    except (EOFError, KeyboardInterrupt):
        return 0
    except (OSError, LookupError, TypeError, ValueError, RuntimeError, subprocess.CalledProcessError):
        print("无法完成核对。请检查运行目录、音频原件和导出格式，详见 docs/10-run.md。")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
