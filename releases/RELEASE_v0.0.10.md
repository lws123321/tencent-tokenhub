# 腾讯 TokenHub Dify 插件 v0.0.10 发布

> 让 Dify 通过兼容 OpenAI 协议的接口接入腾讯 TokenHub，支持语言、向量、语音合成和语音识别模型。

**发布日期：** 2026-12-24 ｜ **版本：** 0.0.10 ｜ **类型：** 模型 Provider

---

## 本次亮点

- 修复多模态向量模型（`kinfra-vl-embedding-2b`、`kinfra-vl-embedding-8b`）在 Dify 文本向量化场景下误调 `/v1/embeddings` 导致 `400 Bad Request` 的问题（关联 [#3](https://github.com/lws123321/tencent-tokenhub/issues/3)）。
- 透传 TokenHub 接口返回的 HTTP 错误详情，避免只显示裸状态码错误，便于快速排查问题。
- 补充 `kinfra-vl-embedding-*` 模型的 `features: [vision]` 声明与向量模型单元测试。

## 修复

- **多模态向量接口路由**：在 `_invoke()` 和 `_request_credentials_validation()` 中自动识别 `kinfra-vl-embedding-2b`、`kinfra-vl-embedding-8b`（含 `kinfra-vl-embedding*` 前缀及开启 `support_vision` 的自定义向量模型），改走 `POST /v1/embeddings/multimodal` 并按 `[{"type": "text", "text": ...}]` 格式发送请求，不再携带该接口未定义的 `user` 字段。
- **文本向量排序**：`POST /v1/embeddings` 返回结果按 `index` 排序后再拼接，避免顺序错乱。
- **错误信息透传**：新增 `_extract_error_detail()` 与 `_raise_for_status()`，在非 2xx 响应时提取并保留 TokenHub 返回的 `error.code` / `error.message`（截断至 500 字符），并按 401 / 429 / 5xx / 4xx 映射到对应的 Dify 异常类型。
- **自定义向量模型 schema**：补充 `get_customizable_model_schema()`，兼容空 `context_size` 默认值 `32000`，并在开启视觉能力时标记 `ModelFeature.VISION`。

## 补充说明（自 v0.0.8 以来累计变更）

因 `v0.0.9` 未单独创建 GitHub Release，本次发布同时包含 `v0.0.9` 的全部更新：

- 新增 Hy4、DeepSeek V4.1 Flash 1017、Kimi K3.1 Pro / HighSpeed、MiniMax M3.1 Flash。
- 为 DeepSeek V4 Flash 0731 厂商直供 ID 开启图片输入能力。
- Provider 凭据校验改为调用模型列表接口（`models.list()`），不再依赖固定模型（修复 [#2](https://github.com/lws123321/tencent-tokenhub/issues/2)）。
- 移除已计划于 2026-11-17 下线的 MiniMax M2.7。
- 在 `manifest.yaml` 中补充 Dify Marketplace 合规 `tags: [utilities]`。

## 安装 / 升级

1. 在 [腾讯 TokenHub 控制台](https://console.cloud.tencent.com/tokenhub) 创建 **API Key**。
2. 下载本 Release 附件 `tencent-tokenhub.difypkg`，通过 Dify 本地插件入口安装或升级至 **0.0.10**（或等待 Dify 插件市场同步）。
3. 配置：
   - `API Key`（必填）
   - `API Base URL`（可选，默认 `https://tokenhub.tencentmaas.com/v1`；国际站为 `https://tokenhub-intl.tencentcloudmaas.com/v1`）
4. 选择模型类型和模型即可使用。

## 相关链接

- 源码仓库：https://github.com/lws123321/tencent-tokenhub
- 向量模型文档：https://cloud.tencent.com/document/product/1823/133515
- 问题反馈：1073900600@qq.com
