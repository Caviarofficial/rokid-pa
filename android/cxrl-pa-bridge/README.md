# CXR-L PA 手机桥接

本目录提供 PA 的 Android Activity、后台服务、相机转发、离线闹钟、播放、按键与网络配置源码。构建使用自行取得的授权 Rokid CXR-L SDK 与 Android 示例工程。需要在该工程中将 PA Activity、Service 和 Receiver 注册到 Manifest，并将授权和会话入口连接到 PA 的 Activity。示例项目的原有代码与 PA overlay 可在本地集成。

默认开发源为 `http://127.0.0.1:8787`，可用 `adb reverse tcp:8787 tcp:8787` 联调。交付时将 `pa_backend_origin` 配为自己的受信任 HTTPS 地址。

`build-lan-demo.sh` 面向已经集成好 PA 的 CXR-L 工作区。工作区需有 Android SDK 目录和 `artifacts/bridge22-lan/build-src` 构建模板。若需要安装独立眼镜组件，将本地构建的眼镜 APK 通过 `PA_NATIVE_GLASSES_APK` 带入构建。模型凭据配置在后端。
