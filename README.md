# Codex 聚合渠道网关

一个运行在本机的 Responses API 聚合网关：Codex / ChatGPT 桌面端只连接一个本地供应商，模型选择器里则显示来自不同上游渠道、使用不同密钥的模型。

> 仅支持 Windows 10/11：上游密钥使用当前 Windows 用户的 DPAPI 加密，接入流程读写 `%USERPROFILE%\.codex\config.toml`。本项目不是 OpenAI 官方产品。

```text
ChatGPT / Codex desktop
          │  http://127.0.0.1:8787/v1  + 本地令牌
          ▼
  Codex 聚合渠道网关
          ├── model1 ──► 上游 A / 密钥 A / 真实模型 ID
          ├── model2 ──► 上游 B / 密钥 B / 真实模型 ID
          └── model3 ──► 上游 C / 密钥 C / 真实模型 ID
```

## 功能

- **一个本地供应商，多模型别名**：每个别名路由到一个上游渠道和一个真实模型 ID，响应中的模型名会改写回别名。
- **Responses API 转发**：支持普通 JSON 与 SSE 流式响应，保留工具定义、对话正文等字段，只改写 `model`。
- **Web 配置面板**：添加渠道、只读探测上游模型列表、搜索勾选导入、编辑模型映射与能力、删除、启动自检。
- **模型能力编辑**：上下文窗口、最大上下文窗口、输入类型、推理档位和默认档位，带字段级校验。
- **接入 Codex / ChatGPT 桌面端**：修改 `model_provider`、`model_catalog_json` 和供应商配置，写入前备份原 `config.toml`，同步桌面端推理档位白名单。
- **本地密钥保护**：上游 API Key 可只用当前 Windows 用户的 DPAPI 密文保存，也可从环境变量读取；面板 API 只返回是否已配置，不回显明文。
- **不硬编码任何上游**：所有渠道、模型别名、协议档位都以本地配置和已安装的 Codex 模板为准。

## 环境要求

- Windows 10/11
- Python 3.11 或更高版本
- `httpx` 0.28 或更高版本
- 已安装并至少启动过一次 Codex / ChatGPT 桌面端（用于从本机缓存导出模型模板）

仓库不包含 API Key、密钥库、私有上游地址，也不包含从某台电脑的 Codex 导出的模型模板；这些都在首次运行时于本机生成，并被 `.gitignore` 排除。

## 快速开始

在 PowerShell 中执行：

```powershell
git clone https://github.com/AzureHalcyon/codex-channel-gateway.git
cd codex-gateway

py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -e .

# 从本机 %USERPROFILE%\.codex\models_cache.json 导出运行所需的元数据。
# 输出 data\bundled-models.json 属于本机运行数据，不要提交。
.\.venv\Scripts\python scripts\export_bundled_catalog.py

.\.venv\Scripts\python -m codex_gateway
```

也可以直接运行 `scripts\start_gateway.cmd`：它会优先使用 `.venv\Scripts\python.exe`，否则使用 PATH 中的 `python`。脚本只读取相对自身位置的路径。

启动后：

1. 网关监听 `127.0.0.1:8787`，并用默认浏览器打开带管理令牌的本地 Web 面板。
2. 首次启动若没有 `data\gateway.toml`，会尝试从当前 Codex 配置的活动供应商导入一个上游和一个模型；不会把密钥明文复制到 `gateway.toml`。
3. 若当前 Codex 没有可用的上游配置，直接在面板点击“添加渠道”，填写 Base URL、模型 ID 和密钥。
4. 在面板点击“应用到 ChatGPT 配置”，然后**完全退出并重新打开** Codex / ChatGPT 桌面端。建议新建对话，避免旧对话保留旧档位或旧模型目录。

不自动打开浏览器可加 `--no-browser`；指定其他配置文件可加 `--config <path>`。安装为包后也可以使用 `codex-gateway` 命令。

## 本机模型模板

Codex 的模型目录包含厂商提供的提示词和按账号缓存的模型元数据，不适合随第三方仓库分发。因此仓库里只有源码；运行前需要从自己的 Codex 导出一次：

```powershell
python scripts\export_bundled_catalog.py
# 也可指定其他缓存文件
python scripts\export_bundled_catalog.py --source C:\path\to\models_cache.json
```

默认读取 `$CODEX_HOME/models_cache.json`（通常是 `%USERPROFILE%\.codex\models_cache.json`），输出到被忽略的 `data\bundled-models.json`。Codex 更新模型后重新导出即可。

## 配置

推荐通过 Web 面板编辑。若要手写，可从 [`examples/gateway.toml`](examples/gateway.toml) 复制到 `data\gateway.toml`。

```toml
[gateway]
host = "127.0.0.1"
port = 8787

[[upstreams]]
id = "provider-a"
name = "上游 A"
base_url = "https://api.example.com/v1"
api_key_env = "EXAMPLE_PROVIDER_A_API_KEY"
wire_api = "responses"
responses_path = "/responses"

[[models]]
alias = "model1"
upstream = "provider-a"
upstream_model = "provider-model-1"
context_window = 128000
max_context_window = 128000
default_reasoning_level = "high"
reasoning_levels = ["low", "high"]
input_modalities = ["text", "image"]
```

上游要求：

- 必须支持 OpenAI Responses API（`/responses`）和流式 SSE；只支持 Chat Completions 的服务不能直接作为上游。
- `base_url` 可以带或不带 `/v1`；若本身以 `/responses` 结尾则直接使用。
- `wire_api` 当前固定为 `responses`。

运行时文件全部位于 `data/`，说明见 [`data/README.md`](data/README.md)。

## 模型目录与工具调用兼容性

`data/models.generated.json` 由 `data/gateway.toml` 和本机导出的模板生成，ChatGPT / Codex 通过 `model_catalog_json` 读取。

- **能匹配到 Codex 内置模板的模型**：沿用安装版 Codex 的模板，再叠加面板里填写的能力覆盖。
- **模板里没有的模型**：改用一份保守的标准 Responses 配置档，而不是直接继承模板里的实验性协议开关。具体是 `use_responses_lite = false`、`shell_type = "shell_command"`，默认支持 `low / medium / high / xhigh / max` 推理档位（默认 `medium`）；不支持图像细节原图策略、搜索工具、OpenAI 专有服务档位等扩展。容量、输入类型和推理档位仍在编辑模型时覆盖。

为什么对未知模型关闭 Responses Lite：Lite 把工具声明放进 `input[].additional_tools`，而不是顶层 `tools`。有些第三方 Responses 实现会接受请求却忽略这个字段，模型看不到工具定义，只能把工具调用意图当普通文本输出（例如原始标记），客户端随后既不会执行工具，又会把这段标记显示在回答里。标准 Responses 用顶层 `tools`，兼容面更广；如果某个上游确实只支持 Lite，可在该模型的配置档对应字段单独放开。

Codex 桌面端显示的推理档位还会与 `[desktop] enabled-reasoning-efforts` 取交集。只写模型目录时可能只看到默认的少量档位，因此“应用到 ChatGPT 配置”会合并该白名单。档位菜单是否即时刷新由 Codex 客户端决定，完全重启 App 后再新建对话最稳妥。

## 安全边界

- 网关拒绝绑定非回环地址，只允许 `127.0.0.1`、`localhost`、`::1`。
- 网关请求与管理 API 使用两枚不同的随机令牌，均保存在当前用户的 DPAPI 密钥库中。
- 打开面板的 URL 仅在 fragment 中携带管理令牌，不随 HTTP 请求进入服务器日志。
- `gateway.toml`、日志和面板 API 不包含明文上游 Key；面板不会回显已保存的密钥。
- 请求日志只记录模型别名、上游、状态码、耗时和错误类型，不记录对话正文。
- 这是单用户本机工具，不是多租户或公网反向代理。

漏洞报告方式见 [`SECURITY.md`](SECURITY.md)。贴日志或配置前请自行脱敏。

## 恢复 Codex 配置

每次点击“应用到 ChatGPT 配置”都会在 `%USERPROFILE%\.codex\` 生成 `config.toml.bak-gateway-<时间>` 备份。先完全退出 App，再用需要的备份覆盖 `config.toml`。不再使用网关时，可删除当前用户环境变量 `CODEX_GATEWAY_TOKEN`。

## 目录

```text
codex-gateway/
├─ codex_gateway/                Python 包与内置面板
│  ├─ __main__.py                命令行入口与服务启动
│  ├─ config.py                  配置校验与原子写入
│  ├─ catalog.py                 模型目录生成与能力覆盖
│  ├─ profiles.py                未知模型的标准 Responses 协议档
│  ├─ service.py                 状态、自检与请求日志
│  ├─ server.py                  HTTP/SSE 转发与面板 API
│  ├─ integration.py             接入 Codex 配置与白名单
│  ├─ secrets.py                 Windows DPAPI 密钥库
│  └─ static/index.html          零依赖 Web 面板
├─ scripts/
│  ├─ export_bundled_catalog.py  从本机 Codex 导出运行模板
│  └─ start_gateway.cmd          Windows 启动脚本
├─ examples/gateway.toml         无真实地址的配置示例
├─ data/README.md                运行时文件说明（真实数据不入库）
├─ CONTRIBUTING.md
├─ SECURITY.md
├─ CHANGELOG.md
└─ LICENSE
```

## 开发

代码只依赖 Python 标准库与 `httpx`。修改后至少运行语法检查：

```powershell
.\.venv\Scripts\python -m compileall -q codex_gateway scripts
```

再在本机用实际配置启动网关并检查面板自检结果；提交前确认 `git status` 里没有 `data/` 下的真实文件。贡献说明见 [`CONTRIBUTING.md`](CONTRIBUTING.md)。仓库不附带自动化测试套件，也没有 CI 配置。

## 许可

源码以 [MIT License](LICENSE) 发布。该许可证保留标准英文法律原文。项目与 OpenAI 及其他上游服务商无隶属或背书关系；名称与商标归各自权利人所有。
