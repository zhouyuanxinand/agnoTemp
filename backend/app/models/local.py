import json
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, replace

from agno.models.base import Model
from agno.models.message import Message
from agno.models.response import ModelResponse
from pydantic import AliasChoices, BaseModel

from app.core.tracing import finish_model_turn, start_model_turn
from app.harness.execution import error_code

from .observed import ObservedModel


def _input_keys(value, data):
    """本地响应先交给 Agno 按输入契约解析，公开别名由执行器在最后一步生成。"""
    if isinstance(value, BaseModel) and isinstance(data, dict):
        fields = type(value).model_fields
        mapped = {}
        for name, item in data.items():
            field = fields.get(name)
            alias = field.validation_alias if field else None
            if isinstance(alias, AliasChoices):
                alias = next((key for key in alias.choices if isinstance(key, str)), None)
            key = name
            if isinstance(alias, str) and value.model_config.get("validate_by_alias", True):
                key = alias
            mapped[key] = _input_keys(getattr(value, name, None), item) if field else item
        return mapped
    if isinstance(value, (list, tuple)) and isinstance(data, list):
        return [_input_keys(child, item) for child, item in zip(value, data, strict=True)]
    if isinstance(value, dict) and isinstance(data, dict):
        return {key: _input_keys(value.get(key), item) for key, item in data.items()}
    return data


@dataclass
class LocalModel(ObservedModel, Model):
    provider: str = "local"
    supports_native_structured_outputs: bool = True

    def render(self, text: str) -> BaseModel:
        raise NotImplementedError

    def invoke(self, messages: list[Message], **kwargs) -> ModelResponse:
        text = next((m.get_content_string() for m in reversed(messages) if m.role == "user"), "")
        result = self.render(text)
        data = result.model_dump(mode="json", by_alias=False, round_trip=True)
        content = json.dumps(_input_keys(result, data), ensure_ascii=False, separators=(",", ":"))
        return ModelResponse(role="assistant", content=content)

    def _invoke_turn(self, **kwargs) -> ModelResponse:
        # 这一轮由 Agno 执行工具，附带的说明不能作为结构化最终结果。
        response = self.invoke(**kwargs)
        return replace(response, content=None) if response.tool_calls else response

    async def ainvoke(self, **kwargs) -> ModelResponse:
        # 本地模型不经过供应商客户端，Agno 插桩看不到它。在每一轮真正被调用的地方生成模型环节，
        # 工具调用之后的下一轮才会带上工具结果。与云模型适配一致，每轮单独计时，不估算 Token。
        turn = start_model_turn(self, kwargs.get("messages", ()))
        response = None
        failure = None
        try:
            message = kwargs.get("assistant_message")
            if message is not None:
                message.metrics.start_timer()
            try:
                response = self._invoke_turn(**kwargs)
            finally:
                if message is not None:
                    message.metrics.stop_timer()
            return response
        except BaseException as exc:
            # 取消不是 Exception。这里只记录稳定的失败类别，不记录异常原文。
            failure = error_code(exc) if isinstance(exc, Exception) else "RUN_CANCELLED"
            raise
        finally:
            finish_model_turn(turn, response, failure)

    def invoke_stream(self, **kwargs) -> Iterator[ModelResponse]:
        turn = start_model_turn(self, kwargs.get("messages", ()))
        response = None
        failure = None
        try:
            response = self._invoke_turn(**kwargs)
            if response.tool_calls:
                yield response
                return
            result = response.content
            for offset in range(0, len(result), 16):
                # 整轮用量只随最后一片交付。未提供用量时仍为空。
                yield ModelResponse(
                    role="assistant",
                    content=result[offset : offset + 16],
                    response_usage=response.response_usage if offset + 16 >= len(result) else None,
                )
        except BaseException as exc:
            failure = error_code(exc) if isinstance(exc, Exception) else "RUN_CANCELLED"
            raise
        finally:
            finish_model_turn(turn, response, failure)

    async def ainvoke_stream(self, **kwargs) -> AsyncIterator[ModelResponse]:
        for chunk in self.invoke_stream(**kwargs):
            yield chunk

    # 本地模型直接生成 Agno 原生响应，无需转换供应商字段。
    def _parse_provider_response(self, response: ModelResponse, **kwargs) -> ModelResponse:
        return response

    def _parse_provider_response_delta(self, response: ModelResponse) -> ModelResponse:
        return response
