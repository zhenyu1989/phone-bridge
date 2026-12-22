# phone-bridge

豆包「手机操控」插件的云端桥接服务。

豆包通过 MCP 调工具 → 这里把指令排进队列 → 手机（Termux）自己来取 → 手机用 adb 执行 → 结果和截图回传。

手机全程只往外发请求，所以不需要公网 IP、不需要内网穿透。

## 接口

| 路径 | 用途 |
| --- | --- |
| `POST /mcp` | MCP（streamable HTTP），给豆包用，8 个工具 |
| `GET /bridge/poll` | 手机来取指令，header `x-bridge-token` |
| `POST /bridge/report` | 手机交结果（含截图 base64） |
| `GET /health` | 探活 |

## 部署

Docker 部署（Render / 任意服务器）：

```bash
docker build -t phone-bridge .
docker run -d -p 8000:8000 -e BRIDGE_TOKEN=你的token phone-bridge
```

Render 免费实例：把这个仓库连上去即可，`render.yaml` 已声明，`BRIDGE_TOKEN` 会自动生成。

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `BRIDGE_TOKEN` | 手机端鉴权 token，不填会自动生成并写到 `.bridge_token` |
| `PORT` | 监听端口，默认 8000 |

## 工具

`phone_status`、`phone_screenshot`、`phone_tap`、`phone_swipe`、`phone_input`、`phone_key`、`phone_open_app`、`phone_shell`

坐标为 0–1000 相对比例，服务端换算成像素。
