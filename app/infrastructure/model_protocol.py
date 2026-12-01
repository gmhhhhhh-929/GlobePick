"""产品特定工具重核策略；协议执行由可编辑 agent-core 提供。"""
from agent_core.model_protocol import ModelProtocolViolation, ValidatedStream
from agent_core.model_protocol import ResponseContract as CoreResponseContract


class ResponseContract(CoreResponseContract):
    def __init__(self, request, observe):
        super().__init__(request, observe, strict_required=lambda name: name == 'product_search_tool')
