import json
from decimal import Decimal

import requests

from dify_plugin.entities import I18nObject
from dify_plugin.entities.model import (
    AIModelEntity,
    EmbeddingInputType,
    FetchFrom,
    ModelFeature,
    ModelPropertyKey,
    ModelType,
    PriceConfig,
)
from dify_plugin.entities.model.text_embedding import (
    MultiModalContent,
    MultiModalContentType,
    MultiModalEmbeddingResult,
    TextEmbeddingResult,
)
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeConnectionError,
    InvokeError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from dify_plugin.interfaces.model.openai_compatible.text_embedding import (
    OAICompatEmbeddingModel,
)


TOKENHUB_DEFAULT_BASE_URL = "https://tokenhub.tencentmaas.com/v1"
MULTIMODAL_EMBEDDING_MODELS = {
    "kinfra-vl-embedding-2b",
    "kinfra-vl-embedding-8b",
}
MAX_ERROR_DETAIL_LENGTH = 500


class TokenHubEmbeddingModel(OAICompatEmbeddingModel):
    """TokenHub text and multimodal embedding model implementation."""

    @property
    def _invoke_error_mapping(self) -> dict[type[InvokeError], list[type[Exception]]]:
        return {
            InvokeAuthorizationError: [
                InvokeAuthorizationError,
                requests.exceptions.InvalidHeader,
            ],
            InvokeBadRequestError: [
                InvokeBadRequestError,
                requests.exceptions.HTTPError,
                requests.exceptions.InvalidURL,
            ],
            InvokeRateLimitError: [
                InvokeRateLimitError,
                requests.exceptions.RetryError,
            ],
            InvokeServerUnavailableError: [
                InvokeServerUnavailableError,
                requests.exceptions.ConnectionError,
            ],
            InvokeConnectionError: [
                InvokeConnectionError,
                requests.exceptions.ConnectTimeout,
                requests.exceptions.ReadTimeout,
            ],
        }

    def _endpoint(self, credentials: dict, path: str) -> str:
        base_url = (credentials.get("api_base") or "").strip() or TOKENHUB_DEFAULT_BASE_URL
        return f"{base_url.rstrip('/')}/{path.lstrip('/')}"

    def _is_multimodal_model(self, model: str, credentials: dict) -> bool:
        normalized_model = model.strip().lower()
        if (
            normalized_model in MULTIMODAL_EMBEDDING_MODELS
            or normalized_model.startswith("kinfra-vl-embedding")
        ):
            return True
        return str(credentials.get("support_vision") or "").strip().lower() == "true"

    @staticmethod
    def _extract_error_detail(response: requests.Response) -> str:
        detail = ""
        try:
            body = response.json()
        except ValueError:
            body = None

        if isinstance(body, dict):
            error = body.get("error")
            if isinstance(error, dict):
                code = error.get("code") or error.get("type")
                message = error.get("message")
                if code and message:
                    detail = f"{code}: {message}"
                elif message:
                    detail = str(message)
                elif code:
                    detail = str(code)
            elif isinstance(error, str) and error.strip():
                detail = error.strip()
            else:
                message = body.get("message") or body.get("msg")
                if message:
                    detail = str(message)
                else:
                    detail = json.dumps(body, ensure_ascii=False)
        elif body is not None:
            detail = json.dumps(body, ensure_ascii=False)

        if not detail:
            detail = (response.text or "").strip()

        if len(detail) > MAX_ERROR_DETAIL_LENGTH:
            return f"{detail[:MAX_ERROR_DETAIL_LENGTH]}..."
        return detail

    def _raise_for_status(self, response: requests.Response) -> None:
        status_code = response.status_code
        if status_code < 400:
            return
        reason = response.reason or "HTTP Error"
        url = getattr(response, "url", "")
        prefix = f"{status_code} {reason} for url: {url}" if url else f"{status_code} {reason}"
        detail = self._extract_error_detail(response)
        message = f"{prefix} - {detail}" if detail else prefix

        if status_code == 401:
            raise InvokeAuthorizationError(message)
        if status_code == 429:
            raise InvokeRateLimitError(message)
        if status_code >= 500:
            raise InvokeServerUnavailableError(message)
        raise InvokeBadRequestError(message)

    def _post(self, credentials: dict, path: str, payload: dict) -> dict:
        headers = {"Content-Type": "application/json"}
        if api_key := credentials.get("api_key"):
            headers["Authorization"] = f"Bearer {api_key}"
        response = requests.post(
            self._endpoint(credentials, path),
            headers=headers,
            data=json.dumps(payload),
            timeout=(10, 300),
        )
        self._raise_for_status(response)
        return response.json()

    def _invoke(
        self,
        model: str,
        credentials: dict,
        texts: list[str],
        user: str | None = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> TextEmbeddingResult:
        del input_type
        embeddings: list[list[float]] = []
        used_tokens = 0

        if self._is_multimodal_model(model, credentials):
            for text in texts:
                payload = {
                    "model": model,
                    "input": [{"type": "text", "text": text}],
                    "encoding_format": "float",
                }
                response = self._post(credentials, "embeddings/multimodal", payload)
                embeddings.append(response["data"][0]["embedding"])
                used_tokens += response.get("usage", {}).get("total_tokens", 0)
        else:
            max_chunks = self._get_max_chunks(model, credentials)
            for offset in range(0, len(texts), max_chunks):
                payload: dict = {
                    "model": model,
                    "input": texts[offset : offset + max_chunks],
                    "encoding_format": "float",
                }
                if user:
                    payload["user"] = user
                response = self._post(credentials, "embeddings", payload)
                items = sorted(response["data"], key=lambda item: item.get("index", 0))
                embeddings.extend(item["embedding"] for item in items)
                used_tokens += response.get("usage", {}).get("total_tokens", 0)

        return TextEmbeddingResult(
            model=model,
            embeddings=embeddings,
            usage=self._calc_response_usage(model, credentials, used_tokens),
        )

    def _invoke_multimodal(
        self,
        model: str,
        credentials: dict,
        documents: list[MultiModalContent],
        user: str | None = None,
        input_type: EmbeddingInputType = EmbeddingInputType.DOCUMENT,
    ) -> MultiModalEmbeddingResult:
        del input_type, user
        embeddings: list[list[float]] = []
        used_tokens = 0
        for document in documents:
            if document.content_type == MultiModalContentType.TEXT:
                item = {"type": "text", "text": document.content}
            else:
                image_url = document.content
                if not image_url.startswith(("http://", "https://", "data:")):
                    image_url = f"data:image/png;base64,{image_url}"
                item = {"type": "image_url", "image_url": {"url": image_url}}
            payload = {"model": model, "input": [item], "encoding_format": "float"}
            response = self._post(credentials, "embeddings/multimodal", payload)
            embeddings.append(response["data"][0]["embedding"])
            used_tokens += response.get("usage", {}).get("total_tokens", 0)

        return MultiModalEmbeddingResult(
            model=model,
            embeddings=embeddings,
            usage=self._calc_response_usage(model, credentials, used_tokens),
        )

    def _request_credentials_validation(self, model: str, credentials: dict):
        headers = {"Content-Type": "application/json"}
        if api_key := credentials.get("api_key"):
            headers["Authorization"] = f"Bearer {api_key}"

        if self._is_multimodal_model(model, credentials):
            path = "embeddings/multimodal"
            payload = {
                "model": model,
                "input": [{"type": "text", "text": "ping"}],
                "encoding_format": "float",
            }
        else:
            path = "embeddings"
            payload = {
                "model": model,
                "input": ["ping"],
                "encoding_format": "float",
            }

        return requests.post(
            self._endpoint(credentials, path),
            headers=headers,
            data=json.dumps(payload),
            timeout=(10, 300),
        )

    def validate_credentials(self, model: str, credentials: dict) -> None:
        try:
            response = self._request_credentials_validation(model, credentials)
        except CredentialsValidateFailedError:
            raise
        except Exception as ex:
            raise CredentialsValidateFailedError(str(ex)) from ex

        try:
            if response.status_code != 200:
                detail = self._extract_error_detail(response)
                msg = f"Credentials validation failed with status code {response.status_code}"
                if detail:
                    msg = f"{msg}: {detail}"
                raise CredentialsValidateFailedError(msg)

            json_result = response.json()
            if not isinstance(json_result, dict) or (
                "model" not in json_result and "data" not in json_result
            ):
                raise CredentialsValidateFailedError(
                    "Credentials validation failed: invalid response"
                )
        except CredentialsValidateFailedError:
            raise
        except Exception as ex:
            raise CredentialsValidateFailedError(
                f"Credentials validation failed: {ex}"
            ) from ex
        finally:
            response.close()

    def get_customizable_model_schema(
        self, model: str, credentials: dict
    ) -> AIModelEntity:
        raw_context_size = str(credentials.get("context_size") or "").strip()
        try:
            context_size = int(raw_context_size) if raw_context_size else 32000
        except ValueError:
            context_size = 32000

        is_multimodal = self._is_multimodal_model(model, credentials)
        features = [ModelFeature.VISION] if is_multimodal else []
        return AIModelEntity(
            model=model,
            label=I18nObject(en_us=model),
            model_type=ModelType.TEXT_EMBEDDING,
            fetch_from=FetchFrom.CUSTOMIZABLE_MODEL,
            features=features,
            model_properties={
                ModelPropertyKey.CONTEXT_SIZE: context_size,
                ModelPropertyKey.MAX_CHUNKS: 1,
            },
            parameter_rules=[],
            pricing=PriceConfig(
                input=Decimal("0"),
                unit=Decimal("0.000001"),
                currency="RMB",
            ),
        )