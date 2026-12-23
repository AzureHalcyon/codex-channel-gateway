# 参与贡献

这是一个小型 Python 本机服务，仅依赖标准库与 `httpx`，面向 Windows 和 Python 3.11+。

## 准备环境

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python -m pip install -e .
.\.venv\Scripts\python scripts\export_bundled_catalog.py
```

## 公开仓库的硬性要求

- 不要提交真实 API Key、令牌、DPAPI 密钥库、Codex 配置，或从本机导出的 `data/bundled-models.json`。
- 测试、文档、示例和 Issue 里只使用保留域名（如 `example.com`、`example.invalid`）、回环地址、`provider-a` / `model1` 这类占位名和明显的假密钥。不要写入真实上游、真实模型 ID、私有域名、本机路径或用户名。
- 不要复制安装版 Codex 的完整厂商提示词或其他随客户端分发的数据到仓库。
- 不要新增依赖具体厂商模型的硬编码分支。模板里没有的模型统一走标准 Responses 回退；个别能力差异由配置覆盖或本地配置解决。
- 保持网关只监听回环地址；不接受放开任意绑定或弱化管理/网关令牌校验的改动。

## 修改流程

1. 修复或功能改动尽量聚焦，不夹带无关重构。
2. 若改动配置结构，同步更新 `README.md` 和 `examples/gateway.toml`。
3. 提交前做最低限度的本机验证：

   ```powershell
   .\.venv\Scripts\python -m compileall -q codex_gateway scripts
   ```

   然后用本机配置启动网关，检查启动自检与面板操作。需要验证转发时，可临时指向本地模拟的 Responses 服务，不要用付费上游做自动验证。仓库不附带自动化测试套件，也不设置 CI。
4. 提交前检查 `git status`，确认 `data/` 下真实运行文件没有被加入暂存区；检查 `git diff --cached` 没有密钥、私有地址或个人信息。

## 代码约定

- 使用 Python 3.11+ 类型注解，能不用第三方库就不引入。
- 配置和模型目录先完整校验再原子写入；校验失败不能改动现有文件。
- 不记录请求正文、工具参数、Authorization 头或密钥。
- 面板保持为 `codex_gateway/static/` 下的单个无外部依赖 HTML 文件。
- 面向用户的提示保持简体中文；代码标识符和注释使用英文。

提交贡献即表示同意以本仓库的 MIT 许可证发布你的贡献。
