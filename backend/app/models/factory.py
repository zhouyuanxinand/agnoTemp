"""模型实例与生产启动连通性检查，供应商凭据只取自 Settings。"""

import httpx
from agno.models.base import Model
from agno.models.openai import OpenAILike

from app.core.config import Settings
from app.core.observability import external_api

from .azure import StructuredAzureOpenAI
from .local import LocalModel
from .observed import ObservedChat


class CompatibleChat(ObservedChat, OpenAILike):
    """使用 OpenAI 兼容的 Chat Completions 协议。"""


def build_model(settings: Settings, local_type: type[LocalModel]) -> Model:
    if settings.model_provider == "local":
        return local_type()
    client_params = {
        "timeout": settings.model_timeout_seconds,
        "max_retries": settings.model_max_retries,
    }
    if settings.model_provider == "openai":
        return CompatibleChat(
            id=settings.openai_model,
            base_url=str(settings.openai_base_url),
            api_key=settings.openai_api_key.get_secret_value(),
            # 兼容模型未必支持严格 Schema。Agno 将字段说明加入系统消息并请求 JSON 对象。
            supports_native_structured_outputs=False,
            temperature=settings.temperature,
            max_tokens=settings.max_tokens,
            client_params=client_params,
        )
    return StructuredAzureOpenAI(
        id=settings.azure_deployment,
        strict_output=True,
        azure_deployment=settings.azure_deployment,
        azure_endpoint=str(settings.azure_endpoint),
        api_version=settings.azure_api_version,
        api_key=settings.azure_api_key.get_secret_value(),
        temperature=settings.temperature,
        max_tokens=settings.max_tokens,
        client_params=client_params,
    )


async def check_model_access(settings: Settings) -> None:
    """生产启动时验证资源连通性和鉴权，不发送推理请求。"""
    if settings.model_provider == "openai":
        url = f"{str(settings.openai_base_url).rstrip('/')}/models"
        headers = {"Authorization": f"Bearer {settings.openai_api_key.get_secret_value()}"}
        params = None
    else:
        url = f"{str(settings.azure_endpoint).rstrip('/')}/openai/models"
        headers = {"api-key": settings.azure_api_key.get_secret_value()}
        params = {"api-version": settings.azure_api_version}
    async with httpx.AsyncClient(timeout=10) as client:
        try:
            with external_api(settings.model_provider) as correlation:
                response = await client.get(url, params=params, headers=headers | correlation)
                response.raise_for_status()
        except httpx.HTTPError:
            raise RuntimeError(
                f"{settings.model_provider} 连通性检查失败，请核对网络、资源和权限"
            ) from None
