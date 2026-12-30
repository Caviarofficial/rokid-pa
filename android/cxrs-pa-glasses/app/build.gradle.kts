plugins {
    alias(libs.plugins.android.application)
}
android {
    namespace = "io.rokidpa.glasses"
    compileSdk { version = release(36) { minorApiLevel = 1 } }
    defaultConfig {
        applicationId = "io.rokidpa.glasses"
        minSdk = 31
        targetSdk = 36
        versionCode = 19
        versionName = "0.19"
        resValue("string", "pa_native_inspection_key", providers.environmentVariable("PA_NATIVE_INSPECTION_BUILD_KEY")
            .orNull?.takeIf { it.matches(Regex("[A-Za-z0-9_-]{32,80}")) } ?: "")
    }
    buildFeatures { resValues = true }
}
dependencies {
    implementation("com.rokid.cxr:cxr-service-bridge:1.0-20260212.103714-88")
    testImplementation("junit:junit:4.13.2")
}
