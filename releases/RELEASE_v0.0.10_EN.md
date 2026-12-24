# Tencent TokenHub Dify Plugin v0.0.10 Release

> Connect Dify to Tencent TokenHub through OpenAI-compatible LLM, embedding, TTS, and speech-to-text interfaces.

**Release Date:** 2026-12-24 | **Version:** 0.0.10 | **Type:** Model Provider

---

## Highlights

- Fixed `400 Bad Request` errors when calling multimodal embedding models (`kinfra-vl-embedding-2b`, `kinfra-vl-embedding-8b`) during Dify text embedding (refs [#3](https://github.com/lws123321/tencent-tokenhub/issues/3)).
- Surfaced TokenHub HTTP error response details instead of bare status errors for easier debugging.
- Added `features: [vision]` declarations for `kinfra-vl-embedding-*` models and unit tests covering `TokenHubEmbeddingModel`.

## Fixed

- **Multimodal embedding routing**: Automatically detect `kinfra-vl-embedding-2b`, `kinfra-vl-embedding-8b` (plus any `kinfra-vl-embedding*` prefix or customizable models with `support_vision: "true"`) in `_invoke()` and `_request_credentials_validation()`, routing them to `POST /v1/embeddings/multimodal` with `[{"type": "text", "text": ...}]` payloads and omitting the unsupported `user` field.
- **Text embedding ordering**: Sort `POST /v1/embeddings` response entries by `index` before flattening vectors.
- **Error detail surfacing**: Added `_extract_error_detail()` and `_raise_for_status()` to include TokenHub's `error.code` / `error.message` (truncated to 500 characters) on non-2xx responses and map 401 / 429 / 5xx / 4xx to the corresponding Dify error types.
- **Customizable embedding schema**: Implemented `get_customizable_model_schema()` with a safe `32000` default for blank `context_size` and `ModelFeature.VISION` when `support_vision` is enabled.

## Also Included Since v0.0.8

Since `v0.0.9` did not have a separate GitHub Release, this release also includes all `v0.0.9` changes:

- Added Hy4, DeepSeek V4.1 Flash 1017, Kimi K3.1 Pro / HighSpeed, and MiniMax M3.1 Flash.
- Enabled image input for the DeepSeek V4 Flash 0731 factory-direct IDs.
- Switched provider credential validation to `models.list()` instead of a fixed model (fixes [#2](https://github.com/lws123321/tencent-tokenhub/issues/2)).
- Removed MiniMax M2.7 ahead of its announced retirement on 2026-11-17.
- Added `tags: [utilities]` in `manifest.yaml` for Dify Marketplace compliance.

## Installation / Upgrade

1. Create an **API Key** in the [Tencent TokenHub Console](https://console.cloud.tencent.com/tokenhub).
2. Download `tencent-tokenhub.difypkg` from this release and install or upgrade to **0.0.10** via Dify's local plugin upload (or wait for the Dify Marketplace sync).
3. Configure:
   - `API Key` (required)
   - `API Base URL` (optional, default `https://tokenhub.tencentmaas.com/v1`; international endpoint `https://tokenhub-intl.tencentcloudmaas.com/v1`)
4. Select a supported model type and model.

## Links

- Source repository: https://github.com/lws123321/tencent-tokenhub
- Embedding models docs: https://cloud.tencent.com/document/product/1823/133515
- Contact: 1073900600@qq.com
