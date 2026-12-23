# 运行时数据

新检出的仓库里，除了本说明以外，这个目录应为空。以下文件只属于某一台电脑或某一个用户，已被 Git 忽略：

| 文件 | 用途 | 是否可公开 |
| --- | --- | --- |
| `gateway.toml` | 本地渠道与模型映射 | 否，可能含私有端点 |
| `secrets.json` | DPAPI 加密的上游密钥、本地令牌 | 绝不 |
| `bundled-models.json` | 从本机安装的 Codex 导出的模型模板 | 否，含厂商提示词与账号相关缓存 |
| `models.generated.json` | 为本地 ChatGPT / Codex 生成的模型目录 | 否，启动时自动生成 |

## 第一次运行

先在项目根目录导出本机模板，再启动：

```powershell
python scripts\export_bundled_catalog.py
python -m codex_gateway
```

若 `gateway.toml` 不存在，首次启动会尝试从当前 Codex 配置的活动供应商导入一个渠道和一个模型，不会把密钥明文写进 `gateway.toml`。也可以把 [`examples/gateway.toml`](../examples/gateway.toml) 复制为 `data/gateway.toml`，把占位地址换成自己的实际值，或在面板里编辑。

不要把本目录下的真实文件附到 Issue 或日志里。复现问题时请用脱敏后的配置片段。
