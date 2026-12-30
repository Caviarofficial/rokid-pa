package io.rokidpa.glasses

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.hardware.camera2.CameraAccessException
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.CaptureRequest
import android.media.Image
import android.media.ImageReader
import android.os.Handler
import android.os.HandlerThread
import android.os.SystemClock
import android.util.Size
import java.io.ByteArrayOutputStream
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import java.util.concurrent.atomic.AtomicReference

/** Saves one frame from the glasses sensor after exposure has settled. Warm-up frames are discarded. */
internal class GlassInspectionCamera(context: Context) {
    private val cameras = context.getSystemService(CameraManager::class.java)

    data class Result(val photo: ByteArray?, val stage: String)

    @SuppressLint("MissingPermission") // Called only by the camera foreground service.
    @Suppress("DEPRECATION")
    fun takeOne(): Result {
        val lens = try {
            val ids = cameras.cameraIdList
            ids.firstOrNull {
                cameras.getCameraCharacteristics(it).get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
            } ?: ids.firstOrNull()
        } catch (error: Exception) {
            return Result(null, failure("enumerate", error))
        } ?: return Result(null, "no_camera")
        val formats = cameras.getCameraCharacteristics(lens)
            .get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP) ?: return Result(null, "no_stream_map")
        val sizes = formats.getOutputSizes(ImageFormat.YUV_420_888).orEmpty()
            .filter { it.width >= 320 && it.height >= 240 && pixels(it) <= 3_200_000 }
        val size = (sizes.filter { pixels(it) <= 1_228_800 }.maxByOrNull(::pixels)
            ?: sizes.minByOrNull(::pixels)) ?: return Result(null, "no_yuv_size")
        val frame = ImageReader.newInstance(size.width, size.height, ImageFormat.YUV_420_888, 2)
        val worker = HandlerThread("pa-eye-camera").apply { start() }
        val handler = Handler(worker.looper)
        val done = CountDownLatch(1)
        val cancelled = AtomicBoolean(false)
        val result = AtomicReference<Result>()
        val stage = AtomicReference("opening")
        var device: CameraDevice? = null
        var session: CameraCaptureSession? = null
        var firstFrameAt = 0L

        fun complete(value: Result) {
            if (result.compareAndSet(null, value)) done.countDown()
        }

        return try {
            frame.setOnImageAvailableListener({ reader ->
                if (cancelled.get() || result.get() != null) return@setOnImageAvailableListener
                try {
                    reader.acquireLatestImage()?.use { image ->
                        val now = SystemClock.elapsedRealtime()
                        if (firstFrameAt == 0L) {
                            firstFrameAt = now
                            stage.set("warming_yuv")
                        }
                        if (now - firstFrameAt >= 1200L) {
                            stage.set("encoding_yuv")
                            val jpeg = encode(image)
                            complete(Result(jpeg, if (jpeg != null) "frame_ready" else "yuv_encode_failed"))
                        }
                    }
                } catch (error: Exception) {
                    complete(Result(null, failure(stage.get(), error)))
                }
            }, handler)
            cameras.openCamera(lens, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    if (cancelled.get()) { camera.close(); return }
                    device = camera
                    stage.set("configuring_yuv")
                    try {
                        camera.createCaptureSession(listOf(frame.surface), object : CameraCaptureSession.StateCallback() {
                            override fun onConfigureFailed(s: CameraCaptureSession) {
                                complete(Result(null, "yuv_session_rejected"))
                            }
                            override fun onConfigured(s: CameraCaptureSession) {
                                if (cancelled.get()) { s.close(); return }
                                session = s
                                stage.set("waiting_yuv")
                                try {
                                    val preview = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply {
                                        addTarget(frame.surface)
                                    }.build()
                                    s.setRepeatingRequest(preview, null, handler)
                                } catch (error: Exception) {
                                    complete(Result(null, failure("preview", error)))
                                }
                            }
                        }, handler)
                    } catch (error: Exception) {
                        complete(Result(null, failure(stage.get(), error)))
                    }
                }
                override fun onDisconnected(camera: CameraDevice) {
                    camera.close()
                    complete(Result(null, "disconnected"))
                }
                override fun onError(camera: CameraDevice, error: Int) {
                    camera.close()
                    complete(Result(null, "device_error_$error"))
                }
            }, handler)
            if (done.await(9, TimeUnit.SECONDS)) result.get() else Result(null, "timeout_${stage.get()}")
        } catch (_: InterruptedException) {
            Thread.currentThread().interrupt()
            Result(null, "interrupted")
        } catch (error: Exception) {
            Result(null, failure(stage.get(), error))
        } finally {
            cancelled.set(true)
            handler.removeCallbacksAndMessages(null)
            handler.post {
                runCatching { session?.close() }
                runCatching { device?.close() }
                frame.close()
                worker.quitSafely()
            }
        }
    }

    private fun encode(image: Image): ByteArray? {
        val crop = image.cropRect
        val width = crop.width() and -2
        val height = crop.height() and -2
        if (width <= 0 || height <= 0 || crop.left % 2 != 0 || crop.top % 2 != 0) return null
        val pixels = width * height
        val data = ByteArray(pixels * 3 / 2)
        val (y, u, v) = image.planes
        val luma = y.buffer.duplicate()
        val lumaBase = luma.position()
        for (row in 0 until height) {
            val source = lumaBase + (crop.top + row) * y.rowStride + crop.left * y.pixelStride
            val target = row * width
            if (y.pixelStride == 1) {
                luma.position(source)
                luma.get(data, target, width)
            } else for (column in 0 until width) {
                data[target + column] = luma.get(source + column * y.pixelStride)
            }
        }
        val cb = u.buffer
        val cr = v.buffer
        for (row in 0 until height / 2) {
            val cbStart = cb.position() + (crop.top / 2 + row) * u.rowStride + crop.left / 2 * u.pixelStride
            val crStart = cr.position() + (crop.top / 2 + row) * v.rowStride + crop.left / 2 * v.pixelStride
            val target = pixels + row * width
            for (column in 0 until width / 2) {
                data[target + column * 2] = cr.get(crStart + column * v.pixelStride)
                data[target + column * 2 + 1] = cb.get(cbStart + column * u.pixelStride)
            }
        }
        val output = ByteArrayOutputStream()
        val yuv = YuvImage(data, ImageFormat.NV21, width, height, null)
        return if (yuv.compressToJpeg(Rect(0, 0, width, height), 82, output)) output.toByteArray() else null
    }

    private fun failure(stage: String, error: Exception) = when (error) {
        is SecurityException -> "${stage}_permission"
        is CameraAccessException -> "${stage}_access_${error.reason}"
        else -> "${stage}_exception"
    }

    private fun pixels(size: Size): Long = size.width.toLong() * size.height
}
