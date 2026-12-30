#!/usr/bin/env bash
# Assemble a LAN demo from the provisioned CXR-L SDK project and this repository's overlays.
set -euo pipefail
if [[ $# != 1 || ! -d "$1/android-sdk" ]]; then
    echo "Usage: $0 /absolute/path/to/provisioned/cxrl-sdk-workspace" >&2
    exit 2
fi
sdk_workspace="$(realpath "$1")"
overlay="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
stage="$sdk_workspace/artifacts/bridge22-lan"
public_host="${PA_DEMO_PUBLIC_HOST:-}"
project="$stage/customer-demo-src"
if [[ -n "$public_host" ]]; then project="$stage/public-demo-src"; fi
origin_template="$stage/build-src"
mountpoint="$(findmnt -n -o TARGET -T "$sdk_workspace")"
if [[ "$mountpoint" == / || "$mountpoint" == /home || ! -w "$sdk_workspace" ]]; then
    echo "The provisioned external workspace must be mounted and writable." >&2
    exit 1
fi
mkdir -p "$project" "$sdk_workspace/tmp"
rsync -a --exclude=.gradle --exclude=.kotlin --exclude=build "$origin_template/" "$project/"
printf 'sdk.dir=%s\n' "$sdk_workspace/android-sdk" > "$project/local.properties"
rsync -a "$overlay/app/src/main/java/" "$project/app/src/main/java/"
rsync -a "$overlay/app/src/test/java/" "$project/app/src/test/java/"
install -D "$overlay/../cxrs-pa-glasses/app/src/main/java/io/rokidpa/camera/PaCameraWire.kt" \
    "$project/app/src/main/java/io/rokidpa/camera/PaCameraWire.kt"
install -D "$overlay/app/src/main/res/drawable/pa_demo_icon.xml" "$project/app/src/main/res/drawable/pa_demo_icon.xml"
install -D "$overlay/app/src/main/res/values/pa_demo.xml" "$project/app/src/main/res/values/pa_demo.xml"
if [[ -n "${PA_NATIVE_GLASSES_APK:-}" ]]; then
    install -m 0600 "$PA_NATIVE_GLASSES_APK" "$project/app/src/main/assets/pa-glasses-probe.apk"
fi
python3 - "$project/app" "$public_host" "${PA_NATIVE_GLASSES_APK:+1}" <<'PY'
import re
import sys
from pathlib import Path

app = Path(sys.argv[1])
public_endpoint = sys.argv[2]
native_camera = sys.argv[3] == "1"
host, _, route = public_endpoint.partition("/")
if route and route != "rokid-pa":
    raise SystemExit("Unsupported public path")
if host:
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?\.[a-z]{2,63}", host) or ".." in host:
        raise SystemExit("Invalid public HTTPS host")
    resources = app / "src/main/res"
    (resources / "values/pa_backend.xml").write_text(
        f'<resources><string name="pa_backend_origin" translatable="false">https://{public_endpoint}</string></resources>\n'
    )
    (resources / "xml/pa_network_security.xml").write_text(
        '<network-security-config><base-config cleartextTrafficPermitted="false"/></network-security-config>\n'
    )
    (resources / "raw/pa_lab_cert.pem").unlink(missing_ok=True)

manifest = app / "src/main/AndroidManifest.xml"
xml = manifest.read_text()
xml = xml.replace('<action android:name="android.intent.action.BOOT_COMPLETED" />',
                  '<action android:name="android.intent.action.BOOT_COMPLETED" />'
                  '<action android:name="android.intent.action.MY_PACKAGE_REPLACED" />')
if native_camera:
    xml = xml.replace('</application>', '''<activity android:name=".activities.pa.NativeComponentInstallerActivity"
            android:exported="true" android:permission="android.permission.DUMP"/>
        </application>''', 1)
for before, after in [
    ('@string/app_name', '@string/pa_demo_name'),
    ('@string/screen_title_main', '@string/pa_demo_name'),
    ('@mipmap/ic_launcher"', '@drawable/pa_demo_icon"'),
    ('@mipmap/ic_launcher_round"', '@drawable/pa_demo_icon"'),
    ('@string/screen_title_custom_app', '@string/pa_demo_name'),
]:
    xml = xml.replace(before, after)
manifest.write_text(xml)

gradle = app / "build.gradle.kts"
settings = gradle.read_text()
settings = re.sub(r'versionCode = \d+', f'versionCode = {10049 if native_camera else 10036 if route else 10031 if host else 10030}', settings, count=1)
version_name = "1.0.4-public-demo" if route else f'1.0.0-{"public" if host else "lan"}-demo'
settings = re.sub(r'versionName = "[^"]+"', f'versionName = "{version_name}"', settings, count=1)
settings = settings.replace('    defaultConfig {', '''    buildTypes.named("debug") {
        isDebuggable = providers.gradleProperty("paDemoInspectable").orNull == "true"
    }

    defaultConfig {''', 1)
gradle.write_text(settings)

# The vendor helper can return a cached grant synchronously without an Activity callback.
main_vm = app / "src/main/java/com/rokid/cxrlsample/activities/main/MainViewModel.kt"
source = main_vm.read_text()
old = "fun requestAuthorization(act: Activity, requestCode: Int) {"
if old not in source or 'Log.d("PAAuth", "authorization delegated to activity callback")' not in source:
    raise SystemExit("The provisioned Rokid authorization helper differs from the supported overlay.")
source = source.replace(old, "fun requestAuthorization(act: Activity, requestCode: Int): Boolean {", 1)
source = source.replace(
    'Log.d("PAAuth", "authorization delegated to activity callback")\n        }',
    'Log.d("PAAuth", "authorization delegated to activity callback")\n        }\n        return immediateResult != null',
    1,
)
main_vm.write_text(source)

values = app / "src/main/res/values/pa_native_component.xml"
relay_key = ""
if native_camera:
    import os
    key_file = os.environ.get("PA_CAMERA_RELAY_KEY_FILE", "")
    if not key_file:
        raise SystemExit("The glasses relay needs its private, matching key file")
    relay_key = Path(key_file).read_text().strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,80}", relay_key):
        raise SystemExit("Invalid relay key file")
values.write_text(f'<resources><bool name="pa_native_component">{str(native_camera).lower()}</bool>'
    f'<string name="pa_camera_relay_key" translatable="false">{relay_key}</string></resources>\n')
values.chmod(0o600 if native_camera else 0o644)
component_vm = app / "src/main/java/com/rokid/cxrlsample/activities/customAppType/CustomAppTypeViewModel.kt"
source = component_vm.read_text()
old = 'fun openApp() {\n        cxrLink.appStart("${CONSTANT.APP_PACKAGE_NAME}${CONSTANT.MAIN_PAGE}", appCallback)'
new = 'fun openApp(page: String = "${CONSTANT.APP_PACKAGE_NAME}${CONSTANT.MAIN_PAGE}") {\n        cxrLink.appStart(page, appCallback)'
if old not in source:
    raise SystemExit("The provisioned Rokid component launcher differs from the supported overlay.")
source = source.replace(old, new, 1)
if native_camera:
    source = source.replace('"pa.glasses.ready","pa.key.route"', '"pa.glasses.ready","pa.key.route","pa.debug.wireless","pa.debug.camera"', 1)
component_vm.write_text(source)
PY
export JAVA_HOME="$(find "$sdk_workspace/java" -maxdepth 1 -type d -name 'jdk-21*' -print -quit)"
export ANDROID_HOME="$sdk_workspace/android-sdk"
export ANDROID_USER_HOME="$sdk_workspace/android-user-home"
export GRADLE_USER_HOME="$sdk_workspace/gradle-home"
export TMPDIR="$sdk_workspace/tmp"
cd "$project"
args=()
apk="$stage/乐奇PA-局域网演示版.apk"
if [[ "${PA_DEMO_INSPECTABLE:-0}" == 1 ]]; then
    args+=(-PpaDemoInspectable=true)
    apk="$stage/lan-demo-qa.apk"
fi
if [[ -n "$public_host" ]]; then
    apk="$stage/乐奇PA-公网演示版.apk"
    if [[ "${PA_DEMO_INSPECTABLE:-0}" == 1 ]]; then apk="$stage/public-demo-qa.apk"; fi
fi
mode=0644
if [[ -n "${PA_NATIVE_GLASSES_APK:-}" ]]; then
    apk="$stage/乐奇PA-眼镜组件验收版.apk"
    mode=0600
fi
bash gradlew --offline --project-cache-dir "$sdk_workspace/gradle-project-cache/${project##*/}" "${args[@]}" :app:assembleDebug :app:testDebugUnitTest
install -m "$mode" app/build/outputs/apk/debug/app-debug.apk "$apk"
printf '%s\n' "$apk"
