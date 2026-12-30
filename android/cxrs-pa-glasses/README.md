# PA 眼镜端联调应用

应用包名为 `io.rokidpa.glasses`，入口为 `io.rokidpa.glasses.MainActivity`。构建时从已获授权的 Rokid CXR-S Android 示例复制 Gradle Wrapper、版本目录及构建配置到外置盘的独立目录，再合入这里的 `app/`。使用示例实测的 JDK 21、Android API 36.1 和 CXR-S Bridge 依赖执行 `bash gradlew --offline assembleDebug`。已有本地依赖缓存时可离线构建。

0.6 眼镜应用在收到手机为当前卡片发出的临时指令后监听实体操作。接收器要求广播发送方持有 `DEVICE_POWER`。在卡片有效期内，中止实体键按下、松开和语义手势的有序广播，避免触发系统相机。按键序列归并后，每组按下事件最多产生一次语义回执。卡片到期或场景退出会清除序列并交还系统按键。

手机通过 `rk_custom_client` 发送 `pa.key.arm`、操作 ID、手势和卡片标题。眼镜通过 `rk_custom_key` 回传就绪和按键确认，回执包含当前操作 ID，手机只接受自己发起的对应操作。眼镜不持有 PA 账号或后端凭据。目标包为 `io.rokidpa.glasses`，启动入口为 `.MainActivity`。

当前操作标签供验收。接日程确认和录音前，要在目标固件确认发送方身份、双击是否夹带单击、长按是否被系统助手抢占，以及退出眼镜应用后事件是否停止。由手机确认当前卡片及版本号后，才允许修改日程。

在授权的手机示例工程里配置此包名和启动入口，并把本地构建的眼镜 APK 加入该工程的安装流程。PA 后台转发需要 Android 桥接端的对应相机组件。
