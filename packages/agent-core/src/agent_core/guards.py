"""循环进展、失败重试与工具输出保护；业务错误/忽略字段由产品注入。"""
from dataclasses import dataclass, field
import hashlib
import json
from typing import Any


class GuardViolation(RuntimeError):
    def __init__(self, code, message, status=429):
        self.code, self.status = code, status
        super().__init__(code + ': ' + message)


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), default=str)


def digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def _stable_result(value: Any, ignored=frozenset()) -> Any:
    """观察时间和追踪 ID 不构成业务进展；业务版本与资料仍参与指纹。"""
    if isinstance(value, dict):
        return {key:_stable_result(item, ignored) for key,item in value.items() if key not in ignored}
    if isinstance(value,list):return [_stable_result(item, ignored) for item in value]
    return value


@dataclass
class ProgressGuard:
    error_type = GuardViolation
    ignored_fields: frozenset[str] = field(default_factory=frozenset)
    repeat_limit: int = 3
    max_output_chars: int = 48000
    max_tool_calls: int = 60
    _last: dict = field(default_factory=dict)
    _results: dict = field(default_factory=dict)
    _attempts: dict = field(default_factory=dict)
    _calls: int = 0

    def before_tool(self,name: str,args: dict) -> None:
        if self._calls>=self.max_tool_calls:
            raise self.error_type('TOOL_BUDGET_EXCEEDED','工具调用次数已达到本轮上限，请缩小问题范围',429)
        key=digest({'name':name,'args':args})
        if self._last.get(key,0)>=self.repeat_limit-1 or self._attempts.get(key,0)>=self.repeat_limit-1:
            raise self.error_type('AGENT_LOOP_DETECTED','相同查询连续未取得新证据，已停止重复调用',429)
        self._calls+=1
        self._attempts[key]=self._attempts.get(key,0)+1

    def after_tool(self,name: str,args: dict,result: Any) -> None:
        key=digest({'name':name,'args':args});fingerprint=digest(_stable_result(result, self.ignored_fields))
        prior=self._results.get(key)
        self._last[key]=self._last.get(key,0)+1 if prior==fingerprint else 1
        self._results[key]=fingerprint
        self._attempts[key]=0

    def check_output(self,text: str) -> str:
        if len(text)>self.max_output_chars:
            raise self.error_type('TOOL_OUTPUT_BUDGET_EXCEEDED','工具结果超过本轮输出上限，请使用更精确的查询条件',413)
        return text

    def snapshot(self) -> dict:
        return {'toolCalls':self._calls,'repeatedQueries':max(self._last.values(),default=0),'maxToolCalls':self.max_tool_calls,'maxOutputChars':self.max_output_chars,'repeatLimit':self.repeat_limit}

