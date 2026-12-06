"""Read-only v2: compare the system prompt a sub-agent actually received with an agent definition file.

Usage: python -I loaded_definition_v2.py <log.jsonl> <definition.md>

The first record of a model-io JSONL log carries the system messages the sub-agent
was started with. The script finds the system message that starts with
「你是「弯路检查员」」 and compares it, line by line, with the definition file's
body (the text after the front matter). Line endings are normalised to LF on both
sides before comparing.

Verdict (the line `verdict: ...`, decided by direction):
  PREFIX_OK  the definition body is the beginning of the loaded prompt — the
             expected shape when the host only appends
  TRUNCATED  the loaded prompt is the beginning of the definition body — rules
             were dropped
  DIVERGED   neither is the beginning of the other; the first differing line is
             printed with both sides

Exit code: 0 PREFIX_OK, 3 TRUNCATED, 4 DIVERGED, 1 marker not found, 2 usage
error. The exit code only helps other scripts; grading reads the verdict line.

Report-only lines (never a pass/fail condition): the definition file's sha256
(whole file, front matter included), the front matter's thoughtLevel / tools /
model lines (or 「none」 when the file has no front matter), sizes before and
after stripping, and the block the loaded prompt has beyond the definition
body — computed from the character-level remainder so appends on the same line
as the body's last line are included; exactly one leading newline is stripped
(never lstrip) (lines, characters with and without newlines, sha256 of the
block with LF line endings).
Nothing from the log is executed.
"""
import hashlib
import json
import re
import sys

MARK = "你是「弯路检查员」"
LIMIT = re.compile(r"最多 (\d+) 个问题")
SENTENCES = ("不许把本机信息带出去", "材料外查证", "需要用户同意才能查", "清单外工具：无")
FRONT_KEYS = ("thoughtLevel:", "tools:", "model:")


def norm(text):
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_definition(path):
    with open(path, "rb") as fh:
        data = fh.read()
    bom = data.startswith(b"\xef\xbb\xbf")
    return data, bom, norm(data.decode("utf-8-sig" if bom else "utf-8"))


def split_front_matter(text):
    """Return (front matter lines, body text with leading newlines removed)."""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            close = text.find("\n", end + 1)
            front = text[4:end]
            body = "" if close == -1 else text[close + 1:]
            return front.split("\n"), body.lstrip("\n")
    return [], text


def system_prompts(rec):
    req = rec.get("request") if isinstance(rec, dict) else None
    for msg in (req or {}).get("messages") or []:
        if not isinstance(msg, dict) or msg.get("role") != "system":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            yield content
        elif isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    yield str(block.get("text", ""))


def loaded_prompt(path):
    got = None
    with open(path, "r", encoding="utf-8") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except json.JSONDecodeError:
                continue
            for text in system_prompts(rec):
                if text.lstrip().startswith(MARK):
                    got = norm(text).strip()
            if got is not None:
                break
    return got


def count_lines(text):
    return text.count("\n") + 1


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) != 3:
        print(__doc__)
        return 2
    log_path, def_path = sys.argv[1], sys.argv[2]
    data, bom, text = read_definition(def_path)
    front, body = split_front_matter(text)
    print(f"definition file: {def_path} | {len(data)} bytes | {data.count(10)} lines"
          f" | CR bytes {data.count(13)} | BOM {bom} | sha256 {hashlib.sha256(data).hexdigest()} (whole file, front matter included)")
    shown = [line.strip() for line in front if line.strip().startswith(FRONT_KEYS)]
    if front:
        print(f"definition front matter: {len(front) + 2} lines including the two --- lines | "
              + (" | ".join(shown) if shown else "(no thoughtLevel / tools / model lines)"))
    else:
        print("definition front matter: none (no --- block at the top of the file)")
    got = loaded_prompt(log_path)
    if got is None:
        print("NOT FOUND: no system prompt starting with", MARK)
        return 1
    want = body.strip()
    print(f"definition body: {len(body)} chars / {count_lines(body)} lines before stripping, "
          f"{len(want)} chars / {count_lines(want)} lines after | "
          f"loaded prompt: {len(got)} chars / {count_lines(got)} lines after stripping")
    begins = got.startswith(want)
    print("character for character, the definition body is the beginning of the loaded prompt:", begins)
    if begins:
        verdict = "PREFIX_OK"
    elif want.startswith(got):
        verdict = "TRUNCATED"
    else:
        verdict = "DIVERGED"
    print(f"verdict: {verdict}")
    want_lines, got_lines = want.split("\n"), got.split("\n")
    if verdict == "DIVERGED":
        # body line 1 is definition file line len(front) + 3 when there is a front matter
        offset = len(front) + 2 if front else 0
        for n, (a, b) in enumerate(zip(want_lines, got_lines), 1):
            if a != b:
                print(f"first differing line {n} of the definition body (definition file line {n + offset}):")
                print("  definition:", a[:300])
                print("  loaded:    ", b[:300])
                break
        else:
            print("all compared lines match; the texts differ only beyond the shorter one's last line")
    elif verdict == "TRUNCATED":
        print(f"the loaded prompt stops after definition body line {len(got_lines)} "
              f"of {len(want_lines)} (numbering after stripping); "
              f"lines {len(got_lines) + 1}-{len(want_lines)} are missing from the loaded prompt")
    else:
        rest = got[len(want):]
        block = rest[1:] if rest.startswith("\n") else rest
        extra = block.split("\n") if block else []
        digest = hashlib.sha256(block.encode("utf-8")).hexdigest()
        print(f"extra block beyond the definition body: {len(extra)} lines | "
              f"{sum(len(line) for line in extra)} chars without newlines | {len(block)} with newlines | "
              f"sha256 {digest} (report only)")
    sentences = [LIMIT.search(want).group(0)] if LIMIT.search(want) else []
    sentences += [s for s in SENTENCES if s in want]
    for sentence in sentences:
        print(f"loaded prompt contains {sentence!r}: {sentence in got}")
    print("note: the 'contains' lines only say which sentence is missing; the verdict line alone decides.")
    return {"PREFIX_OK": 0, "TRUNCATED": 3, "DIVERGED": 4}[verdict]


if __name__ == "__main__":
    sys.exit(main())
