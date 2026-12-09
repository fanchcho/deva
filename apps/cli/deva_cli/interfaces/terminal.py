"""Terminal question rendering and input."""
import re
import sys

def terminal_ask(items, owner=None):
    if not sys.stdin.isatty():
        return None
    if owner:
        print(f"[成员 {owner}]", file=sys.stderr)
    answers = []
    try:
        for item in items:
            print(item["question"], file=sys.stderr)
            options = item.get("options", [])
            for number, option in enumerate(options, 1):
                print(f"  {number}. {option['label']}" + (" — " + option["description"] if option.get("description") else ""), file=sys.stderr)
            while True:
                print("输入选项编号（多选用逗号分隔）或文字；/cancel 取消，/text 内容按原文回答：", end=" ", file=sys.stderr, flush=True)
                answer = input().strip()
                if answer == "/cancel":
                    return None
                literal = answer.startswith("/text ")
                if literal:
                    answer = answer[6:].strip()
                if not answer and item.get("required", True):
                    print("此题必答；也可输入 /cancel 取消。", file=sys.stderr)
                    continue
                if options and not literal and re.fullmatch(r"\d+(?:\s*[,，]\s*\d+)*", answer):
                    indexes = list(dict.fromkeys(int(n) for n in re.split(r"[,，]", answer)))
                    if any(not 1 <= n <= len(options) for n in indexes) or (len(indexes) > 1 and not item.get("multiSelect", False)):
                        print("编号超出范围或此题不允许多选。", file=sys.stderr)
                        continue
                    answer = "、".join(options[n - 1]["label"] for n in indexes)
                answers.append(answer)
                break
    except EOFError:
        return None
    return answers
