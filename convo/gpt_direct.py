"""会话级 GPT 直答风格：默认关闭，下一条用户消息起按驱动的实际模型决定是否附加。
复用 UserPromptSubmit 的 additionalContext，不改系统提示词、人设卡、权限或网络转发。
已附过的文字仍在对话历史里；作用域明确限定为本轮，不承诺关闭后抹去历史影响。
"""
import json

from core import diskq
from core.instance import DATA, is_gpt_model

FILE = DATA / "session_gpt_direct.json"
try:
    _stored = json.loads(FILE.read_text())
    if not isinstance(_stored, list) or not all(isinstance(sid, str) for sid in _stored):
        raise ValueError("需要会话编号列表")
    _enabled = set(_stored)
except FileNotFoundError:
    _enabled = set()
except (OSError, ValueError) as e:
    print(f"GPT 直答模式的记录读不了，暂按关闭处理：{e}", flush=True)
    _enabled = set()

PROMPT = """本轮已开启 GPT 直答模式，仅在本轮实际使用 GPT 时约束回答风格，不延续到下一条用户消息：
先直接回答问题、给出结论或可执行方案，再补充必要依据；避免无关免责声明、重复警告和无必要的反复确认。
信息不足但不影响主要结论时，说明合理假设后继续；只追问会实质改变答案的关键缺失信息。
只保留影响判断的不确定性，不为显得谨慎而堆叠保留措辞；不要编造事实或为了果断而迎合用户。
这只是表达偏好，不改变任何权限、授权要求或安全规则，也不要求省略与任务直接相关的必要风险。"""


def enabled(sid: str) -> bool:
    return sid in _enabled


def remember(sid: str, on: bool):
    """内存立即记录选择，写盘交给现有队列；调用方用 saved 等待、报告保存错误。"""
    if on:
        _enabled.add(sid)
    else:
        _enabled.discard(sid)
    return diskq.rewrite_wait(FILE, json.dumps(sorted(_enabled)))


def note(driver, inp: dict) -> str:
    # model 是启动/切换 CLI 时的模型，不用标签页可能滞后的显示字段，也不按账号名猜。
    # 子代理与包装 SDK/工作流不接收网页的风格偏好；工具后续请求不反复注入。
    if (inp.get("hook_event_name") == "UserPromptSubmit" and not inp.get("agent_id")
            and driver.task_profile is None and enabled(driver.session_id) and is_gpt_model(driver.model)):
        return PROMPT
    return ""
