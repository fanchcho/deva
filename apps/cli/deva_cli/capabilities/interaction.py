"""Desktop-compatible questions rendered on the terminal's diagnostic stream."""
import json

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


def ask(callback, arguments):
    items = questions(arguments)
    answers = callback(items)
    if answers is None:
        return "用户取消了本次询问，或当前没有交互输入。未取得回答或批准，请勿自行推断用户决定。"
    return "用户回答如下：\n" + "\n".join(
        f"{i + 1}. {item['question']} → {answer or '（用户未作答，请用合理默认继续，勿再追问此项）'}"
        for i, (item, answer) in enumerate(zip(items, answers)))
