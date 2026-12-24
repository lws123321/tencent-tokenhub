import json
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import dify_plugin
import yaml
from dify_plugin.entities.model import AIModelEntity, ModelFeature, ModelPropertyKey
from dify_plugin.entities.model.message import UserPromptMessage
from dify_plugin.entities.model.text_embedding import MultiModalContent, MultiModalContentType
from dify_plugin.errors.model import (
    CredentialsValidateFailedError,
    InvokeAuthorizationError,
    InvokeBadRequestError,
    InvokeRateLimitError,
    InvokeServerUnavailableError,
)
from openai.types.chat import ChatCompletionChunk

from models.llm.llm import TokenHubLargeLanguageModel
from models.text_embedding.text_embedding import TokenHubEmbeddingModel
from provider.tokenhub import TokenHubModelProvider


ROOT = Path(__file__).resolve().parents[1]


class ModelConfigurationTests(unittest.TestCase):
    def test_provider_validation_uses_model_list(self):
        provider = TokenHubModelProvider.__new__(TokenHubModelProvider)
        with patch("provider.tokenhub.OpenAI") as client_class:
            provider.validate_provider_credentials({"api_key": "test-key", "api_base": "https://example.test/v1"})
            client_class.assert_called_once_with(api_key="test-key", base_url="https://example.test/v1", timeout=120)
            client_class.return_value.models.list.assert_called_once_with()
            client_class.return_value.chat.completions.create.assert_not_called()

    def test_provider_validation_rejects_api_errors(self):
        provider = TokenHubModelProvider.__new__(TokenHubModelProvider)
        for error in (RuntimeError("401 Unauthorized"), RuntimeError("503 Service Unavailable")):
            with self.subTest(error=str(error)), patch("provider.tokenhub.OpenAI") as client_class:
                client_class.return_value.models.list.side_effect = error
                with self.assertRaises(CredentialsValidateFailedError):
                    provider.validate_provider_credentials({"api_key": "test-key"})

    @classmethod
    def setUpClass(cls):
        cls.schemas = [
            AIModelEntity(**yaml.safe_load(path.read_text(encoding="utf-8")))
            for path in (ROOT / "models/llm").glob("*.yaml")
            if path.name != "_position.yaml"
        ]
        cls.adapter = TokenHubLargeLanguageModel(cls.schemas)

    def test_all_llm_limits_defaults_and_prices(self):
        for schema in self.schemas:
            with self.subTest(model=schema.model):
                rules = {rule.name: rule for rule in schema.parameter_rules}
                limit_name = "max_completion_tokens" if schema.model in {"kimi-k3", "kimi-k3.1-pro", "kimi-k3.1-pro-highspeed"} else "max_tokens"
                self.assertIn(limit_name, rules)
                self.assertGreater(rules[limit_name].max, 0)
                self.assertIsNotNone(schema.pricing)
                for rule in rules.values():
                    if rule.min is not None:
                        self.assertGreaterEqual(rule.default, rule.min)
                    if rule.max is not None:
                        self.assertLessEqual(rule.default, rule.max)
                    if rule.options:
                        self.assertIn(rule.default, rule.options)

    def test_all_declared_parameters_are_forwarded(self):
        for schema in self.schemas:
            with self.subTest(model=schema.model):
                defaults = {rule.name: rule.default for rule in schema.parameter_rules}
                result = self.adapter._build_extra_kwargs(schema.model, {}, defaults)
                forwarded = {**result, **result.get("extra_body", {})}
                for name in defaults:
                    if schema.model in {"mimo-v2.5-pro", "mimo-v2.6-pro", "mimo-v2.6-flash"} and name in {"temperature", "top_p"}:
                        self.assertNotIn(name, forwarded)
                    elif name == "json_mode":
                        self.assertNotIn("response_format", forwarded)
                    else:
                        self.assertIn(name, forwarded)
                if "thinking" in defaults:
                    disabled = self.adapter._build_extra_kwargs(schema.model, {}, {"thinking": False})
                    self.assertEqual(disabled["extra_body"]["thinking"], {"type": "disabled"})

    def test_kimi_preview_uses_its_own_token_parameter(self):
        result = self.adapter._build_extra_kwargs(
            "kimi-k2.8-preview", {},
            {"max_tokens": 32768, "reasoning_effort": "low", "thinking": False,
             "temperature": 0.7, "top_p": 0.8},
        )
        self.assertEqual(result, {"max_tokens": 32768, "reasoning_effort": "low"})

    def test_new_kimi_models_use_documented_parameters(self):
        for model in ("kimi-k3.1-pro", "kimi-k3.1-pro-highspeed"):
            with self.subTest(model=model):
                result = self.adapter._build_extra_kwargs(model, {}, {
                    "max_completion_tokens": 131072,
                    "reasoning_effort": "low",
                    "thinking": False,
                    "temperature": 0.7,
                    "top_p": 0.8,
                })
                self.assertEqual(result, {"max_completion_tokens": 131072, "reasoning_effort": "low"})

    def test_new_deepseek_and_hy4_thinking(self):
        for model in ("hy4", "deepseek-v4.1-flash-1017"):
            with self.subTest(model=model):
                result = self.adapter._build_extra_kwargs(model, {}, {
                    "thinking": False,
                    "reasoning_effort": "high",
                })
                self.assertEqual(result["extra_body"]["thinking"], {"type": "disabled"})
                self.assertEqual(result["extra_body"]["reasoning_effort"], "high")

    def test_mimo_non_thinking_sampling_and_json_mode(self):
        result = self.adapter._build_extra_kwargs(
            "mimo-v2.6-flash", {},
            {"thinking": False, "temperature": 0.4, "top_p": 0.9, "json_mode": True},
        )
        self.assertEqual(result["temperature"], 0.4)
        self.assertEqual(result["top_p"], 0.9)
        self.assertEqual(result["response_format"], {"type": "json_object"})

    def test_flashx_cannot_disable_thinking(self):
        result = self.adapter._build_extra_kwargs(
            "glm-5.3-flashx", {"support_thinking": "true"},
            {"thinking": False, "reasoning_effort": "max"},
        )
        self.assertEqual(result, {"extra_body": {"reasoning_effort": "max"}})

    def test_non_stream_reasoning_content_is_preserved(self):
        class Message:
            content = "最终答案"
            reasoning_content = "推理过程"
            tool_calls = None

        class Choice:
            message = Message()

        class Response:
            choices = [Choice()]
            usage = None

        result = self.adapter._handle_response("deepseek-v4-pro-202606", {}, [], Response())
        self.assertEqual(result.message.content, "<think>\n推理过程\n</think>最终答案")

    def test_stream_completion_and_usage_serialization(self):
        for schema in self.schemas:
            for separate_usage in (True, False):
                with self.subTest(model=schema.model, separate_usage=separate_usage):
                    chunk_fields = {
                        "id": "test-completion",
                        "created": 0,
                        "model": schema.model,
                        "object": "chat.completion.chunk",
                    }
                    usage = {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}
                    chunks = [
                        ChatCompletionChunk(
                            **chunk_fields,
                            choices=[{"index": 0, "delta": {"content": "answer"}, "finish_reason": None}],
                        ),
                        ChatCompletionChunk(
                            **chunk_fields,
                            choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}],
                            usage=None if separate_usage else usage,
                        ),
                    ]
                    if separate_usage:
                        chunks.append(ChatCompletionChunk(**chunk_fields, choices=[], usage=usage))
                    client = MagicMock()
                    client.chat.completions.create.return_value = iter(chunks)
                    adapter = TokenHubLargeLanguageModel(self.schemas)
                    with patch.object(adapter, "_get_client", return_value=client):
                        results = list(adapter.invoke(
                            model=schema.model,
                            credentials={"api_key": "test-key"},
                            prompt_messages=[UserPromptMessage(content="hello")],
                            model_parameters={},
                            stream=True,
                        ))
                    self.assertEqual("".join(result.delta.message.content or "" for result in results), "answer")
                    self.assertEqual(results[-1].delta.finish_reason, "stop")
                    self.assertEqual(results[-1].delta.usage.total_tokens, 15)
                    self.assertGreaterEqual(results[-1].delta.usage.latency, 0)
                    self.assertLess(results[-1].delta.usage.latency, 60)
                    self.assertEqual(client.chat.completions.create.call_args.kwargs["model"], schema.model)
                    for result in results:
                        self.assertTrue(result.model_dump_json())

    def test_stream_without_finish_reason_gets_synthetic_stop_chunk(self):
        schema = self.schemas[0]
        chunk_fields = {
            "id": "test-completion",
            "created": 0,
            "model": schema.model,
            "object": "chat.completion.chunk",
        }
        chunks = [
            ChatCompletionChunk(
                **chunk_fields,
                choices=[{"index": 0, "delta": {"content": "answer"}, "finish_reason": None}],
            ),
            ChatCompletionChunk(**chunk_fields, choices=[], usage={
                "prompt_tokens": 12,
                "completion_tokens": 3,
                "total_tokens": 15,
            }),
        ]
        client = MagicMock()
        client.chat.completions.create.return_value = iter(chunks)
        with patch.object(self.adapter, "_get_client", return_value=client):
            results = list(self.adapter.invoke(
                model=schema.model,
                credentials={"api_key": "test-key"},
                prompt_messages=[UserPromptMessage(content="hello")],
                model_parameters={},
                stream=True,
            ))
        self.assertEqual(results[-1].delta.finish_reason, "stop")
        self.assertEqual(results[-1].delta.usage.total_tokens, 15)


class EmbeddingModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.schemas = [
            AIModelEntity(**yaml.safe_load(path.read_text(encoding="utf-8")))
            for path in sorted((ROOT / "models/text_embedding").glob("*.yaml"))
            if path.name != "_position.yaml"
        ]
        cls.adapter = TokenHubEmbeddingModel(cls.schemas)

    @staticmethod
    def _mock_response(status_code=200, json_data=None, text="", reason="OK", url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings"):
        response = MagicMock()
        response.status_code = status_code
        response.reason = reason
        response.url = url
        response.text = text
        if json_data is None:
            response.json.side_effect = ValueError("No JSON")
        else:
            response.json.return_value = json_data
        return response

    def test_predefined_embedding_schemas(self):
        schema_map = {schema.model: schema for schema in self.schemas}
        self.assertEqual(
            set(schema_map),
            {
                "kinfra-text-embedding-0.6b",
                "kinfra-text-embedding-4b",
                "kinfra-vl-embedding-2b",
                "kinfra-vl-embedding-8b",
            },
        )
        for model in ("kinfra-vl-embedding-2b", "kinfra-vl-embedding-8b"):
            self.assertIn(ModelFeature.VISION, schema_map[model].features or [])
            self.assertEqual(schema_map[model].model_properties[ModelPropertyKey.MAX_CHUNKS], 1)
        for model in ("kinfra-text-embedding-0.6b", "kinfra-text-embedding-4b"):
            self.assertEqual(schema_map[model].model_properties[ModelPropertyKey.MAX_CHUNKS], 128)

    def test_vl_embedding_invoke_routes_to_multimodal_endpoint(self):
        credentials = {
            "api_key": "test-key",
            "api_base": "https://tokenhub-intl.tencentcloudmaas.com/v1",
        }
        responses = [
            self._mock_response(
                json_data={
                    "model": "kinfra-vl-embedding-8b",
                    "data": [{"index": 0, "embedding": [0.1, 0.2]}],
                    "usage": {"total_tokens": 5},
                },
                url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings/multimodal",
            ),
            self._mock_response(
                json_data={
                    "model": "kinfra-vl-embedding-8b",
                    "data": [{"index": 0, "embedding": [0.3, 0.4]}],
                    "usage": {"total_tokens": 7},
                },
                url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings/multimodal",
            ),
        ]
        with patch("models.text_embedding.text_embedding.requests.post", side_effect=responses) as mock_post:
            result = self.adapter.invoke(
                model="kinfra-vl-embedding-8b",
                credentials=credentials,
                texts=["first chunk", "second chunk"],
                user="user-1",
            )

        self.assertEqual(result.embeddings, [[0.1, 0.2], [0.3, 0.4]])
        self.assertEqual(result.usage.total_tokens, 12)
        self.assertEqual(mock_post.call_count, 2)
        for call_args, expected_text in zip(mock_post.call_args_list, ["first chunk", "second chunk"]):
            self.assertEqual(
                call_args.args[0],
                "https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings/multimodal",
            )
            payload = json.loads(call_args.kwargs["data"])
            self.assertEqual(
                payload,
                {
                    "model": "kinfra-vl-embedding-8b",
                    "input": [{"type": "text", "text": expected_text}],
                    "encoding_format": "float",
                },
            )

    def test_text_embedding_invoke_routes_to_embeddings_and_sorts_by_index(self):
        credentials = {
            "api_key": "test-key",
            "api_base": "https://tokenhub-intl.tencentcloudmaas.com/v1",
        }
        response = self._mock_response(
            json_data={
                "model": "kinfra-text-embedding-4b",
                "data": [
                    {"index": 1, "embedding": [0.3, 0.4]},
                    {"index": 0, "embedding": [0.1, 0.2]},
                ],
                "usage": {"total_tokens": 9},
            }
        )
        with patch("models.text_embedding.text_embedding.requests.post", return_value=response) as mock_post:
            result = self.adapter.invoke(
                model="kinfra-text-embedding-4b",
                credentials=credentials,
                texts=["a", "b"],
                user="user-1",
            )

        self.assertEqual(result.embeddings, [[0.1, 0.2], [0.3, 0.4]])
        self.assertEqual(result.usage.total_tokens, 9)
        mock_post.assert_called_once()
        self.assertEqual(
            mock_post.call_args.args[0],
            "https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings",
        )
        self.assertEqual(
            json.loads(mock_post.call_args.kwargs["data"]),
            {
                "model": "kinfra-text-embedding-4b",
                "input": ["a", "b"],
                "encoding_format": "float",
                "user": "user-1",
            },
        )

    def test_customizable_vision_embedding_model_routes_to_multimodal(self):
        credentials = {"api_key": "test-key", "support_vision": "true", "context_size": ""}
        schema = self.adapter.get_customizable_model_schema("ep-vl-custom", credentials)
        self.assertIn(ModelFeature.VISION, schema.features or [])
        self.assertEqual(schema.model_properties[ModelPropertyKey.CONTEXT_SIZE], 32000)

        response = self._mock_response(
            json_data={
                "model": "ep-vl-custom",
                "data": [{"index": 0, "embedding": [0.5, 0.6]}],
                "usage": {"total_tokens": 4},
            },
            url="https://tokenhub.tencentmaas.com/v1/embeddings/multimodal",
        )
        with patch("models.text_embedding.text_embedding.requests.post", return_value=response) as mock_post:
            result = self.adapter.invoke(
                model="ep-vl-custom",
                credentials=credentials,
                texts=["hello"],
            )

        self.assertEqual(result.embeddings, [[0.5, 0.6]])
        self.assertEqual(
            mock_post.call_args.args[0],
            "https://tokenhub.tencentmaas.com/v1/embeddings/multimodal",
        )

    def test_invoke_multimodal_supports_text_and_image(self):
        responses = [
            self._mock_response(
                json_data={
                    "model": "kinfra-vl-embedding-8b",
                    "data": [{"index": 0, "embedding": [0.1]}],
                    "usage": {"total_tokens": 3},
                }
            ),
            self._mock_response(
                json_data={
                    "model": "kinfra-vl-embedding-8b",
                    "data": [{"index": 0, "embedding": [0.2]}],
                    "usage": {"total_tokens": 8},
                }
            ),
        ]
        documents = [
            MultiModalContent(content="cat", content_type=MultiModalContentType.TEXT),
            MultiModalContent(content="YWJj", content_type=MultiModalContentType.IMAGE),
        ]
        with patch("models.text_embedding.text_embedding.requests.post", side_effect=responses) as mock_post:
            result = self.adapter.invoke_multimodal(
                model="kinfra-vl-embedding-8b",
                credentials={"api_key": "test-key"},
                documents=documents,
                user="user-1",
            )

        self.assertEqual(result.embeddings, [[0.1], [0.2]])
        self.assertEqual(result.usage.total_tokens, 11)
        self.assertEqual(
            json.loads(mock_post.call_args_list[0].kwargs["data"]),
            {
                "model": "kinfra-vl-embedding-8b",
                "input": [{"type": "text", "text": "cat"}],
                "encoding_format": "float",
            },
        )
        self.assertEqual(
            json.loads(mock_post.call_args_list[1].kwargs["data"]),
            {
                "model": "kinfra-vl-embedding-8b",
                "input": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}}],
                "encoding_format": "float",
            },
        )

    def test_embedding_http_errors_surface_response_details(self):
        cases = [
            (
                400,
                "Bad Request",
                {"error": {"code": "invalid_request_error", "message": "model only supports multimodal endpoint"}},
                InvokeBadRequestError,
                "invalid_request_error: model only supports multimodal endpoint",
            ),
            (
                401,
                "Unauthorized",
                {"error": {"message": "invalid api key"}},
                InvokeAuthorizationError,
                "Incorrect model credentials provided",
            ),
            (
                429,
                "Too Many Requests",
                {"error": {"message": "rate limit exceeded"}},
                InvokeRateLimitError,
                "rate limit exceeded",
            ),
            (
                503,
                "Service Unavailable",
                {"message": "upstream overloaded"},
                InvokeServerUnavailableError,
                "upstream overloaded",
            ),
        ]
        for status_code, reason, body, expected_error, expected_text in cases:
            with self.subTest(status_code=status_code):
                response = self._mock_response(
                    status_code=status_code,
                    reason=reason,
                    json_data=body,
                    url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings",
                )
                with patch("models.text_embedding.text_embedding.requests.post", return_value=response):
                    with self.assertRaises(expected_error) as ctx:
                        self.adapter.invoke(
                            model="kinfra-text-embedding-4b",
                            credentials={
                                "api_key": "test-key",
                                "api_base": "https://tokenhub-intl.tencentcloudmaas.com/v1",
                            },
                            texts=["hello"],
                        )
                self.assertIn(expected_text, str(ctx.exception))

    def test_validate_credentials_routes_vl_and_text_models_and_surfaces_error(self):
        vl_ok = self._mock_response(
            json_data={"model": "kinfra-vl-embedding-8b", "data": [{"embedding": [0.1]}]},
            url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings/multimodal",
        )
        with patch("models.text_embedding.text_embedding.requests.post", return_value=vl_ok) as mock_post:
            self.adapter.validate_credentials(
                "kinfra-vl-embedding-8b",
                {"api_key": "test-key", "api_base": "https://tokenhub-intl.tencentcloudmaas.com/v1"},
            )
        self.assertEqual(
            mock_post.call_args.args[0],
            "https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings/multimodal",
        )
        self.assertEqual(
            json.loads(mock_post.call_args.kwargs["data"]),
            {
                "model": "kinfra-vl-embedding-8b",
                "input": [{"type": "text", "text": "ping"}],
                "encoding_format": "float",
            },
        )
        vl_ok.close.assert_called_once()

        text_err = self._mock_response(
            status_code=400,
            reason="Bad Request",
            json_data={"error": {"message": "unsupported model"}},
            url="https://tokenhub-intl.tencentcloudmaas.com/v1/embeddings",
        )
        with patch("models.text_embedding.text_embedding.requests.post", return_value=text_err):
            with self.assertRaises(CredentialsValidateFailedError) as ctx:
                self.adapter.validate_credentials(
                    "kinfra-text-embedding-4b",
                    {"api_key": "test-key", "api_base": "https://tokenhub-intl.tencentcloudmaas.com/v1"},
                )
        self.assertIn("unsupported model", str(ctx.exception))
        text_err.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()