package ai.purrcy.companion.webview

import android.content.ClipData
import android.content.Intent
import android.net.Uri
import android.provider.MediaStore
import android.webkit.MimeTypeMap
import android.webkit.WebChromeClient
import java.io.File

data class FileChooserSpec(
    val acceptTypes: List<String>,
    val allowMultiple: Boolean,
    val captureEnabled: Boolean,
)

sealed interface FileChooserPlan {
    data object CameraCapture : FileChooserPlan

    data class DocumentPicker(
        val primaryMimeType: String,
        val extraMimeTypes: List<String>,
        val allowMultiple: Boolean,
    ) : FileChooserPlan
}

/**
 * Tracks a single in-flight WebView file chooser callback so every `<input type="file">`
 * invocation is guaranteed to receive exactly one result (or `null` on cancel/error/destroy).
 * Failing to invoke the callback permanently wedges file inputs in Chromium WebView.
 */
class FileChooserCoordinator<U> {
    private var pendingCallback: ((List<U>?) -> Unit)? = null
    private var pendingCameraOutput: U? = null

    val hasPending: Boolean
        get() = pendingCallback != null

    fun begin(callback: (List<U>?) -> Unit) {
        pendingCallback?.invoke(null)
        pendingCallback = callback
        pendingCameraOutput = null
    }

    fun setPendingCameraOutput(uri: U?) {
        pendingCameraOutput = uri
    }

    fun completePickerResult(
        resultOk: Boolean,
        singleUri: U?,
        clipUris: List<U>,
    ) {
        val callback = pendingCallback ?: return
        pendingCallback = null
        pendingCameraOutput = null

        if (!resultOk) {
            callback(null)
            return
        }

        val resolved = when {
            clipUris.isNotEmpty() -> clipUris
            singleUri != null -> listOf(singleUri)
            else -> null
        }
        callback(resolved)
    }

    fun completeCameraResult(
        resultOk: Boolean,
        fileHasContent: Boolean,
    ) {
        val callback = pendingCallback ?: return
        val output = pendingCameraOutput
        pendingCallback = null
        pendingCameraOutput = null

        if (resultOk && fileHasContent && output != null) {
            callback(listOf(output))
        } else {
            callback(null)
        }
    }

    fun cancel() {
        val callback = pendingCallback ?: return
        pendingCallback = null
        pendingCameraOutput = null
        callback(null)
    }
}

object WebViewFileChooser {

    const val CAMERA_CAPTURES_DIR = "camera_captures"

    fun specFromParams(params: WebChromeClient.FileChooserParams?): FileChooserSpec {
        if (params == null) {
            return FileChooserSpec(
                acceptTypes = emptyList(),
                allowMultiple = false,
                captureEnabled = false,
            )
        }
        return FileChooserSpec(
            acceptTypes = params.acceptTypes?.toList().orEmpty(),
            allowMultiple = params.mode == WebChromeClient.FileChooserParams.MODE_OPEN_MULTIPLE,
            captureEnabled = params.isCaptureEnabled,
        )
    }

    fun plan(
        spec: FileChooserSpec,
        extensionToMime: (String) -> String? = ::defaultExtensionToMime,
    ): FileChooserPlan {
        val normalized = normalizeAcceptTypes(spec.acceptTypes, extensionToMime)

        val acceptsImages = normalized.isEmpty() ||
            normalized.any { it == "*/*" || it.startsWith("image/") }
        if (spec.captureEnabled && acceptsImages) {
            return FileChooserPlan.CameraCapture
        }

        return when {
            normalized.isEmpty() || "*/*" in normalized -> FileChooserPlan.DocumentPicker(
                primaryMimeType = "*/*",
                extraMimeTypes = emptyList(),
                allowMultiple = spec.allowMultiple,
            )
            normalized.size == 1 -> FileChooserPlan.DocumentPicker(
                primaryMimeType = normalized.first(),
                extraMimeTypes = emptyList(),
                allowMultiple = spec.allowMultiple,
            )
            else -> FileChooserPlan.DocumentPicker(
                primaryMimeType = "*/*",
                extraMimeTypes = normalized,
                allowMultiple = spec.allowMultiple,
            )
        }
    }

    fun normalizeAcceptTypes(
        rawTypes: List<String>,
        extensionToMime: (String) -> String? = ::defaultExtensionToMime,
    ): List<String> {
        val result = linkedSetOf<String>()
        for (raw in rawTypes) {
            for (token in raw.split(',')) {
                val trimmed = token.trim().lowercase()
                if (trimmed.isEmpty()) continue
                if (trimmed.startsWith(".")) {
                    val ext = trimmed.removePrefix(".")
                    val mapped = extensionToMime(ext)
                    if (!mapped.isNullOrBlank()) {
                        result.add(mapped.lowercase())
                    } else {
                        result.add("*/*")
                    }
                } else if (trimmed.contains('/')) {
                    result.add(trimmed)
                }
            }
        }
        return result.toList()
    }

    fun buildDocumentPickerIntent(plan: FileChooserPlan.DocumentPicker): Intent {
        val contentIntent = Intent(Intent.ACTION_GET_CONTENT).apply {
            addCategory(Intent.CATEGORY_OPENABLE)
            type = plan.primaryMimeType
            if (plan.extraMimeTypes.isNotEmpty()) {
                putExtra(Intent.EXTRA_MIME_TYPES, plan.extraMimeTypes.toTypedArray())
            }
            if (plan.allowMultiple) {
                putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
            }
        }
        return Intent.createChooser(contentIntent, null)
    }

    fun buildCameraCaptureIntent(outputUri: Uri): Intent =
        Intent(MediaStore.ACTION_IMAGE_CAPTURE).apply {
            putExtra(MediaStore.EXTRA_OUTPUT, outputUri)
            addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION or Intent.FLAG_GRANT_READ_URI_PERMISSION)
            clipData = ClipData.newRawUri("", outputUri)
        }

    fun extractClipUris(data: Intent?): List<Uri> {
        val clip = data?.clipData ?: return emptyList()
        return buildList(clip.itemCount) {
            for (i in 0 until clip.itemCount) {
                clip.getItemAt(i)?.uri?.let(::add)
            }
        }
    }

    fun createCameraCaptureFile(cacheDir: File): File {
        val dir = File(cacheDir, CAMERA_CAPTURES_DIR).apply { mkdirs() }
        return File.createTempFile("purrcy_capture_", ".jpg", dir)
    }

    private fun defaultExtensionToMime(extension: String): String? =
        MimeTypeMap.getSingleton().getMimeTypeFromExtension(extension)
}
