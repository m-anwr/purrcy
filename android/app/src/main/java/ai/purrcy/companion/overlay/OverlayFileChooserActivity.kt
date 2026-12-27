package ai.purrcy.companion.overlay

import ai.purrcy.companion.webview.FileChooserPlan
import ai.purrcy.companion.webview.WebViewFileChooser
import android.Manifest
import android.content.ActivityNotFoundException
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.util.Log
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.core.content.FileProvider
import java.io.File

/**
 * Lightweight translucent proxy Activity that hosts ActivityResultLaunchers for
 * `<input type="file">` and camera capture triggered inside the Floating Bubble's
 * Service-hosted WebView (ADR-0022).
 */
class OverlayFileChooserActivity : AppCompatActivity() {

    private var requestId: Long = INVALID_REQUEST_ID
    private var completed: Boolean = false
    private var pendingCameraFile: File? = null
    private var pendingCameraUri: Uri? = null

    private val filePickerLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val uris = if (result.resultCode == RESULT_OK) {
            val clip = WebViewFileChooser.extractClipUris(result.data)
            when {
                clip.isNotEmpty() -> clip
                result.data?.data != null -> listOf(result.data!!.data!!)
                else -> null
            }
        } else {
            null
        }
        deliverAndFinish(uris)
    }

    private val cameraCaptureLauncher = registerForActivityResult(
        ActivityResultContracts.StartActivityForResult(),
    ) { result ->
        val file = pendingCameraFile
        val uri = pendingCameraUri
        pendingCameraFile = null
        pendingCameraUri = null
        val ok = result.resultCode == RESULT_OK && file != null && file.exists() && file.length() > 0L
        if (!ok) {
            runCatching { file?.delete() }
        }
        deliverAndFinish(if (ok && uri != null) listOf(uri) else null)
    }

    private val cameraPermissionLauncher = registerForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            launchCameraCapture()
        } else {
            deliverAndFinish(null)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        if (savedInstanceState != null) {
            requestId = savedInstanceState.getLong(STATE_REQUEST_ID, INVALID_REQUEST_ID)
            val cameraPath = savedInstanceState.getString(STATE_CAMERA_FILE)
            pendingCameraFile = cameraPath?.let(::File)
            val cameraUriStr = savedInstanceState.getString(STATE_CAMERA_URI)
            pendingCameraUri = cameraUriStr?.let(Uri::parse)
            if (requestId == INVALID_REQUEST_ID) {
                finish()
            }
            return
        }

        requestId = intent.getLongExtra(EXTRA_REQUEST_ID, INVALID_REQUEST_ID)
        if (requestId == INVALID_REQUEST_ID) {
            finish()
            return
        }

        val plan = OverlayFileChooserBroker.shared.consumePlan(requestId)
        if (plan == null) {
            finish()
            return
        }

        when (plan) {
            FileChooserPlan.CameraCapture -> startCameraCaptureFlow()
            is FileChooserPlan.DocumentPicker -> launchDocumentPicker(plan)
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putLong(STATE_REQUEST_ID, requestId)
        pendingCameraFile?.absolutePath?.let { outState.putString(STATE_CAMERA_FILE, it) }
        pendingCameraUri?.toString()?.let { outState.putString(STATE_CAMERA_URI, it) }
    }

    override fun onDestroy() {
        if (!isChangingConfigurations && !completed && requestId != INVALID_REQUEST_ID) {
            runCatching { pendingCameraFile?.delete() }
            pendingCameraFile = null
            pendingCameraUri = null
            OverlayFileChooserBroker.shared.cancel(requestId)
        }
        super.onDestroy()
    }

    private fun launchDocumentPicker(plan: FileChooserPlan.DocumentPicker) {
        try {
            filePickerLauncher.launch(WebViewFileChooser.buildDocumentPickerIntent(plan))
        } catch (err: ActivityNotFoundException) {
            Log.e(TAG, "No activity available to handle overlay document picker", err)
            deliverAndFinish(null)
        }
    }

    private fun startCameraCaptureFlow() {
        val granted = ContextCompat.checkSelfPermission(
            this,
            Manifest.permission.CAMERA,
        ) == PackageManager.PERMISSION_GRANTED
        if (granted) {
            launchCameraCapture()
        } else {
            cameraPermissionLauncher.launch(Manifest.permission.CAMERA)
        }
    }

    private fun launchCameraCapture() {
        val file = runCatching {
            WebViewFileChooser.createCameraCaptureFile(cacheDir)
        }.onFailure { err ->
            Log.e(TAG, "Failed to create temp file for overlay camera capture", err)
        }.getOrNull()
        if (file == null) {
            deliverAndFinish(null)
            return
        }

        val outputUri = runCatching {
            FileProvider.getUriForFile(this, "$packageName.fileprovider", file)
        }.onFailure { err ->
            Log.e(TAG, "Failed to resolve FileProvider URI for overlay camera capture", err)
            runCatching { file.delete() }
        }.getOrNull()
        if (outputUri == null) {
            deliverAndFinish(null)
            return
        }

        pendingCameraFile = file
        pendingCameraUri = outputUri
        try {
            cameraCaptureLauncher.launch(WebViewFileChooser.buildCameraCaptureIntent(outputUri))
        } catch (err: ActivityNotFoundException) {
            Log.e(TAG, "No camera app available for overlay capture", err)
            runCatching { file.delete() }
            pendingCameraFile = null
            pendingCameraUri = null
            deliverAndFinish(null)
        }
    }

    private fun deliverAndFinish(uris: List<Uri>?) {
        if (completed) return
        completed = true
        OverlayFileChooserBroker.shared.complete(requestId, uris)
        finish()
    }

    companion object {
        private const val TAG = "OverlayFileChooser"
        private const val EXTRA_REQUEST_ID = "ai.purrcy.companion.extra.OVERLAY_FILE_REQUEST_ID"
        private const val STATE_REQUEST_ID = "state_request_id"
        private const val STATE_CAMERA_FILE = "state_camera_file"
        private const val STATE_CAMERA_URI = "state_camera_uri"
        private const val INVALID_REQUEST_ID = -1L

        fun createIntent(context: Context, requestId: Long): Intent {
            return Intent(context, OverlayFileChooserActivity::class.java).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                putExtra(EXTRA_REQUEST_ID, requestId)
            }
        }
    }
}
