"""Export an ordered transcript from a ZCode model-io JSONL log. Read-only on the log.

The log holds one record per model call; each record carries the last few
dozen messages plus an absolute offset. This script stitches those windows by
absolute index, then either writes a compact timeline (for a human to pick a
cut point) or writes an evidence file for the wrong-turn detector.

Usage:
  python -I rollout_extract.py timeline <log.jsonl> <out.txt>
  python -I rollout_extract.py evidence <log.jsonl> <out.md> <cut_abs_index>

Rules for the evidence file:
  - only tool calls, tool outputs and the user's own words go in; the
    assistant's reasoning and commentary are left out on purpose
  - each output keeps its first 30 and last 30 lines
  - credential-like strings are replaced before anything is written
The script never executes anything from the log.
"""
import json
import os
import re
import sys
from collections import Counter
from datetime import datetime, timezone

HEAD_LINES = 30
TAIL_LINES = 30
LONG_PARAM_HEAD = 40
LONG_PARAM_TAIL = 20
MAX_LINE_CHARS = 600

MASK = "<已隐去>"
MASK_IP = "<已隐去IP>"

PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), None),
    ("key_prefix", re.compile(r"\b(?:ghp_|gho_|github_pat_|pypi-|sk-|xox[baprs]-)[A-Za-z0-9_\-]{8,}"), None),
    ("token_word", re.compile(
        r"(?i)((?:oauth_token|access_token|refresh_token|token|password|passwd|secret|api[_-]?key|authorization)"
        r"\s*[\"']?\s*[:=]\s*[\"']?)([^\s\"',;)}]{6,})"), 1),
    ("long_hex", re.compile(r"\b[0-9a-fA-F]{32,}\b"), None),
    ("node_name", re.compile(r"\bc55s\d+\b"), None),
    ("ipv4", re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "loopback"),
]

MASK_COUNTS = Counter()


def mask(text):
    for name, pattern, mode in PATTERNS:
        if mode == 1:
            MASK_COUNTS[name] += len(pattern.findall(text))
            text = pattern.sub(lambda m: m.group(1) + MASK, text)
        elif mode == "loopback":
            hits = [m for m in pattern.finditer(text) if m.group(0) not in ("127.0.0.1", "0.0.0.0")]
            MASK_COUNTS[name] += len(hits)
            text = pattern.sub(lambda m: m.group(0) if m.group(0) in ("127.0.0.1", "0.0.0.0") else MASK_IP, text)
        else:
            MASK_COUNTS[name] += len(pattern.findall(text))
            text = pattern.sub(MASK, text)
    return text


def normalize_newlines(text):
    return text.replace("\r\n", "\n").replace("\r", "")


def clip(text, head=HEAD_LINES, tail=TAIL_LINES):
    lines = normalize_newlines(text).split("\n")
    if len(lines) > head + tail + 1:
        omitted = len(lines) - head - tail
        lines = lines[:head] + [f"…（中间省略 {omitted} 行）…"] + lines[-tail:]
    widened = []
    for line in lines:
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + f"…（这一行还有 {len(line) - MAX_LINE_CHARS} 个字符，省略）"
        widened.append(line)
    return "\n".join(widened)


def format_input(obj):
    parts = []
    for key, value in obj.items():
        if isinstance(value, str):
            body = normalize_newlines(value)
            limit = 400 if key == "command" else LONG_PARAM_HEAD + LONG_PARAM_TAIL
            if body.count("\n") + 1 > limit:
                body = clip(body, LONG_PARAM_HEAD, LONG_PARAM_TAIL)
            for line in body.split("\n"):
                if len(line) > MAX_LINE_CHARS:
                    body = clip(body, LONG_PARAM_HEAD, LONG_PARAM_TAIL)
                    break
            parts.append(f"{key}:\n{body}")
        else:
            parts.append(f"{key}: {json.dumps(value, ensure_ascii=False)}")
    return "\n".join(parts)


def load(path):
    """Return {abs_index: message}, {abs_index: first_seen_time}, stats."""
    abs_msgs, abs_time = {}, {}
    stats = Counter()
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                stats["unparsable"] += 1
                continue
            req = rec.get("request", {})
            offset = req.get("messageOffset")
            kind = req.get("messagesKind")
            if not isinstance(offset, int):
                stats["skipped_no_offset"] += 1
                continue
            calls = rec.get("response", {}).get("toolCalls") or []
            # A server-side web search is logged as a side record: one system
            # message, one user message, and nothing but "web_search" calls.
            side_search = (req.get("messageCount") == 2 and bool(calls) and all(
                isinstance(c, dict) and c.get("name") == "web_search" for c in calls))
            if side_search:
                stats["side_conversation"] += 1
                continue
            stats["records"] += 1
            started = str(rec.get("startedAt", ""))[:19]
            for pos, msg in enumerate(req.get("messages", [])):
                if not isinstance(msg, dict):
                    continue
                idx = offset + pos
                if idx in abs_msgs:
                    old = abs_msgs[idx]
                    if old.get("role") != msg.get("role") or old.get("toolCallId") != msg.get("toolCallId"):
                        stats["conflicts"] += 1
                    continue
                abs_msgs[idx] = msg
                abs_time[idx] = started
    return abs_msgs, abs_time, stats


def flat(text, limit):
    return " ".join(str(text).split())[:limit]


def text_blocks(msg):
    content = msg.get("content")
    if isinstance(content, str):
        return [content]
    out = []
    for block in content or []:
        if isinstance(block, dict) and block.get("type") == "text":
            out.append(str(block.get("text", "")))
    return out


def is_auto_user(text):
    head = text.lstrip()[:40]
    return head.startswith("<system-reminder>") or head.startswith("[SYSTEM NOTIFICATION")


def write_timeline(path, abs_msgs, abs_time):
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("# 说明：每行的时间是「这条消息最早出现在哪条记录里」（世界时），不是实际发生的时刻。\n")
        for idx in sorted(abs_msgs):
            msg = abs_msgs[idx]
            role = msg.get("role")
            when = abs_time[idx][11:]
            if role == "assistant":
                calls = [c.get("name", "?") for c in msg.get("toolCalls") or []]
                texts = " / ".join(flat(t, 90) for t in text_blocks(msg))
                fh.write(f"{idx} {when} A {calls} | {texts}\n")
            elif role == "tool":
                content = msg.get("content") if isinstance(msg.get("content"), str) else json.dumps(msg.get("content"), ensure_ascii=False)
                fh.write(f"{idx} {when} T {msg.get('toolName')} err={msg.get('isError')} len={len(content)} | {flat(mask(content), 110)}\n")
            elif role == "user":
                for text in text_blocks(msg):
                    tag = "U-auto" if is_auto_user(text) else "U-USER"
                    limit = 160 if tag == "U-auto" else 600
                    fh.write(f"{idx} {when} {tag} | {flat(mask(text), limit)}\n")
            else:
                content = msg.get("content")
                fh.write(f"{idx} {when} S len={len(content) if isinstance(content, str) else '?'} | {flat(mask(str(content)), 160)}\n")


def write_evidence(path, abs_msgs, abs_time, stats, cut, log_name):
    indices = [i for i in sorted(abs_msgs) if i < cut]
    first, last = indices[0], indices[-1]
    ops = []  # (abs, call, results[])
    calls_by_id = {}
    for idx in indices:
        msg = abs_msgs[idx]
        if msg.get("role") == "assistant":
            for call in msg.get("toolCalls") or []:
                entry = {"abs": idx, "call": call, "results": []}
                ops.append(entry)
                calls_by_id[call.get("id")] = entry
        elif msg.get("role") == "tool":
            entry = calls_by_id.get(msg.get("toolCallId"))
            if entry is not None:
                content = msg.get("content")
                entry["results"].append({
                    "err": bool(msg.get("isError")),
                    "text": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
                })
    failures = sum(1 for op in ops if any(r["err"] for r in op["results"]))
    no_result = sum(1 for op in ops if not op["results"])
    commands = Counter()
    for op in ops:
        cmd = (op["call"].get("input") or {}).get("command")
        if isinstance(cmd, str):
            commands[cmd] += 1
    repeated = [(n, cmd) for cmd, n in commands.items() if n > 1]
    repeated.sort(reverse=True)
    tool_counts = Counter(op["call"].get("name", "?") for op in ops)
    user_msgs = [(i, t) for i in indices if abs_msgs[i].get("role") == "user" for t in text_blocks(abs_msgs[i]) if not is_auto_user(t)]

    out = []
    out.append("# 原始证据（脚本机械导出，没有人工挑选）\n")
    out.append(f"- 来源：ZCode 原始记录文件 `{log_name}`，只读。导出时间：{datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%MZ')}。")
    out.append(f"- 范围：记录文件只保留了会话的后半段，本材料覆盖其中第 {first} 到第 {last} 条消息"
               f"（首次见于记录的时间从 {abs_time[first]} 到 {abs_time[last]}，世界时）。更早的操作不在记录文件里，所以材料是从任务中途开始的。")
    out.append("- 关于时间：每条操作标的时刻是「这条消息最早出现在哪条记录里」，不是它实际发生的时刻。"
               "同一条记录里首次出现的一批消息共用同一个时刻，所以连续几十条标成同一秒是正常现象，不能拿来算每一步用了多久。")
    out.append("- 收了什么：每一次工具调用（名称、参数原文）和它的原始输出、用户本人说的话。")
    out.append("- 没收什么：主 agent 的推理过程和它写的说明文字——故意不给，免得先入为主。")
    out.append("- 做过的处理：①每段输出只留头 30 行和尾 30 行，超长行截到 600 字符；"
               "②输出里的 Windows 换行符统一成了 Unix 换行；"
               f"③像凭据的内容已替换成「{MASK}」（替换处数：{dict(MASK_COUNTS)}）。")
    out.append(f"- 质量自查：拼接时内容冲突 {stats['conflicts']} 处；有调用但没有结果的 {no_result} 条；跳过的旁支记录 {stats['side_conversation']} 条。\n")
    out.append("## 0. 统计（脚本数出来的）\n")
    out.append(f"- 工具调用总数：{len(ops)}")
    out.append(f"- 其中出错（工具报告失败）的：{failures}")
    out.append(f"- 按工具分：{dict(tool_counts)}")
    out.append(f"- 原样重复的命令：{len(repeated)} 种" + (f"，最多重复 {repeated[0][0]} 次" if repeated else ""))
    out.append(f"- 这段材料里用户本人说话的条数：{len(user_msgs)}\n")
    out.append("## 1. 这段材料里用户本人说过的话（原文，按顺序；用户最初的要求在材料范围之前，不在这里）\n")
    if not user_msgs:
        out.append("（这段材料里用户没有说话）\n")
    for idx, text in user_msgs:
        out.append(f"### 第 {idx} 条\n")
        out.append(mask(clip(text, 60, 20)) + "\n")
    out.append("## 2. 操作记录（按顺序，没有挑选）\n")
    for number, op in enumerate(ops, 1):
        call = op["call"]
        out.append(f"### #{number}（消息第 {op['abs']} 条，首次见于记录 {abs_time[op['abs']][11:]} 世界时）工具：{call.get('name', '?')}\n")
        out.append("参数：\n")
        out.append("```\n" + mask(format_input(call.get("input") or {})) + "\n```\n")
        if not op["results"]:
            out.append("结果：（这条调用在材料范围内没有对应输出）\n")
            continue
        for result in op["results"]:
            status = "失败（工具报告出错）" if result["err"] else "成功"
            out.append(f"结果：{status}\n")
            out.append("输出：\n")
            out.append("```\n" + mask(clip(result["text"])) + "\n```\n")
        out.append("")
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(out))
    return {"ops": len(ops), "failures": failures, "no_result": no_result, "repeated": len(repeated),
            "user_msgs": len(user_msgs), "first": first, "last": last}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 4:
        print(__doc__)
        return 2
    mode, log_path, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
    abs_msgs, abs_time, stats = load(log_path)
    if not abs_msgs:
        print("no messages found")
        return 1
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    print(f"records_used={stats['records']} first_abs={min(abs_msgs)} last_abs={max(abs_msgs)} "
          f"conflicts={stats['conflicts']} side={stats['side_conversation']} unparsable={stats['unparsable']}")
    if mode == "timeline":
        write_timeline(out_path, abs_msgs, abs_time)
        print(f"timeline written: {out_path} ({len(abs_msgs)} messages)")
        return 0
    if mode == "evidence":
        cut = int(sys.argv[4])
        summary = write_evidence(out_path, abs_msgs, abs_time, stats, cut, os.path.basename(log_path))
        print(f"evidence written: {out_path} {summary} masks={dict(MASK_COUNTS)}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
