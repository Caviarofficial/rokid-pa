# PA HTTPS 部署

1. 参照根目录的 `.env.example`，为独立环境准备数据库、持久化存储及私有凭据。设置 `PA_PROFILE=live`、`PA_QUERY_MODE=live` 和 `PA_AUTH_TOKENS`。API 和 Worker 共用存储与数据库，并单独备份通用运行密钥和对话加密密钥。
2. 为 API 配置 HTTPS。若 API 在同一主机回环端口运行，用 [Caddyfile](Caddyfile) 并设置 `PA_PUBLIC_HOST`，需要时通过 `PA_PRIVATE_API` 更改代理目标。使用 [容器部署示例](compose.hk.yaml) 时，准备同一目录下忽略的 `private/` 配置文件，构建镜像并令 Caddy 加入 `PA_EDGE_NETWORK`。
3. 运行 `python deployment/preflight.py --token-file /path/to/smoke-token` 检查入口及认证。分别验证 Worker 到点投递和客户端掉线恢复。
4. 在 AIUI 窗口和手机桥接配置自己的 HTTPS 地址。Android 构建可用 `PA_DEMO_PUBLIC_HOST` 传入域名。手机与眼镜需要用各自的账号绑定及相机、通知授权流程。
