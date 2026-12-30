# 乐奇 PA

面向 Rokid 眼镜的语音个人助手。眼镜上的 PA 对话窗口、Android 手机桥接和网页工作台共用后端。后端提供聊天、识图、天气和路线查询、提醒、清单及个人记忆。有写入动作的语音请求先生成草稿，用户按编号确认后保存。独立 Worker 负责到点提醒。

## 当前版本

**PA 1.0.34b**。取快递支持用地名查路线。时间改动导致赶不上时，可作废出发提醒草稿并保留清单。同一轮的提醒与清单分别有确认编号，重复确认只保存一次。查不到餐厅记忆时会询问店名或分店。

## 本地开发

准备 Linux、Docker Compose、uv、Make，确认用于数据库、依赖和模型的卷已挂载并有足够空间。准备 `python:3.14-slim` 和 `pgvector/pgvector:pg18-trixie` 镜像。以下示例使用 `/mnt/pa-data/rokid-pa`，请换成自己的可写存储位置。

```bash
export PA_STORAGE_ROOT=/mnt/pa-data/rokid-pa
make bootstrap
# 编辑生成的 .env，接入自己的模型和查询服务
make up PROFILE=replay
make seed-demo
make status
```

打开 [网页工作台](http://127.0.0.1:8787/) 或 [眼镜窗口模拟器](http://127.0.0.1:8787/?role=glasses)。回放模式的固定查询样例可用于开发。真实对话需配置自己的模型凭据，`live` 还需自行配置认证和外部查询服务。

## 眼镜与手机

- [AIUI 窗口源码](aiui/pa)可用 Rokid AIX CLI 检查和打包。打包前把 `pages/home/index.ink` 中的示例 HTTPS 地址换成自己的 PA 后端，再通过自己的 AIUI Studio 项目分发。
- [Android 手机桥接](android/cxrl-pa-bridge)与[眼镜组件](android/cxrs-pa-glasses)是 PA 的集成源码。构建需自行取得授权的 CXR-L 或 CXR-S SDK、示例工程及设备调试条件。
- [HTTPS 部署说明](deployment/README.md)列出可公开复用的配置。

## 验证

```bash
node --test tests/aiui-voice.test.mjs
make test-e2e
```

依赖和来源见[第三方清单](docs/第三方组件与数据来源.md)。公开仓库没有为本项目另行指定开源许可证。
