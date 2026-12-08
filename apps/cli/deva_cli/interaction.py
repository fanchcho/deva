"""Desktop-compatible questions rendered on the terminal's diagnostic stream."""
import json
import re
import sys

SPEC = {"type": "function", "function": {
    "name": "ask_user", "description": "Ask only for missing decisions that materially affect the task. "
    "Prefer reasonable defaults and inspecting available facts. Cancellation is not approval.",
    "parameters": {"type": "object", "properties": {"questions": {"type": "array", "minItems": 1,
        "items": {"type": "object", "properties": {
            "question": {"type": "string"}, "multiSelect": {"type": "boolean"}, "required": {"type": "boolean"},
            "options": {"type": "array", "items": {"type": "object", "properties": {
                "label": {"type": "string"}, "description": {"type": "string"}}, "required": ["label"],
                "additionalProperties": False}}}, "required": ["question"], "additionalProperties": False}}},
        "required": ["questions"], "additionalProperties": False}}}


def questions(arguments):
    args = json.loads(arguments)
    if not isinstance(args, dict) or set(args) != {"questions"} or not isinstance(args["questions"], list) or not args["questions"]:
        raise ValueError("ask_user requires a nonempty questions array")
    for question in args["questions"]:
        if not isinstance(question, dict) or set(question) - {"question", "multiSelect", "required", "options"}:
            raise ValueError("invalid question fields")
        if not isinstance(question.get("question"), str) or not question["question"].strip():
            raise ValueError("question text must be nonempty")
        for key in ("required", "multiSelect"):
            if key in question and type(question[key]) is not bool:
                raise ValueError("question flags must be booleans")
        options = question.get("options", [])
        if not isinstance(options, list):
            raise ValueError("options must be an array")
        for option in options:
            if (not isinstance(option, dict) or set(option) - {"label", "description"}
                    or not isinstance(option.get("label"), str) or not option["label"].strip()
                    or ("description" in option and not isinstance(option["description"], str))):
                raise ValueError("invalid question option")
    return args["questions"]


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


def ask(callback, arguments):
    items = questions(arguments)
    answers = callback(items)
    if answers is None:
        return "用户取消了本次询问，或当前没有交互输入。未取得回答或批准，请勿自行推断用户决定。"
    return "用户回答如下：\n" + "\n".join(
        f"{i + 1}. {item['question']} → {answer or '（用户未作答，请用合理默认继续，勿再追问此项）'}"
        for i, (item, answer) in enumerate(zip(items, answers)))
