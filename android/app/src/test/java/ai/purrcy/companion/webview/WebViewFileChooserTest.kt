package ai.purrcy.companion.webview

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.file.Files

class WebViewFileChooserTest {

    private val testExtensionMap = mapOf(
        "jpg" to "image/jpeg",
        "png" to "image/png",
        "pdf" to "application/pdf",
    )

    @Test
    fun `plans image picker for composer photo input`() {
        val plan = WebViewFileChooser.plan(
            FileChooserSpec(
                acceptTypes = listOf("image/*"),
                allowMultiple = true,
                captureEnabled = false,
            ),
            extensionToMime = testExtensionMap::get,
        )

        assertEquals(
            FileChooserPlan.DocumentPicker(
                primaryMimeType = "image/*",
                extraMimeTypes = emptyList(),
                allowMultiple = true,
            ),
            plan,
        )
    }

    @Test
    fun `plans wildcard document picker for composer general file input`() {
        val plan = WebViewFileChooser.plan(
            FileChooserSpec(
                acceptTypes = listOf(""),
                allowMultiple = true,
                captureEnabled = false,
            ),
            extensionToMime = testExtensionMap::get,
        )

        assertEquals(
            FileChooserPlan.DocumentPicker(
                primaryMimeType = "*/*",
                extraMimeTypes = emptyList(),
                allowMultiple = true,
            ),
            plan,
        )
    }

    @Test
    fun `plans camera capture for composer camera input`() {
        val plan = WebViewFileChooser.plan(
            FileChooserSpec(
                acceptTypes = listOf("image/*"),
                allowMultiple = false,
                captureEnabled = true,
            ),
            extensionToMime = testExtensionMap::get,
        )

        assertEquals(FileChooserPlan.CameraCapture, plan)
    }

    @Test
    fun `normalizes extensions and multiple MIME types into EXTRA_MIME_TYPES`() {
        val plan = WebViewFileChooser.plan(
            FileChooserSpec(
                acceptTypes = listOf(".pdf, .png", "image/webp"),
                allowMultiple = false,
                captureEnabled = false,
            ),
            extensionToMime = testExtensionMap::get,
        )

        assertEquals(
            FileChooserPlan.DocumentPicker(
                primaryMimeType = "*/*",
                extraMimeTypes = listOf("application/pdf", "image/png", "image/webp"),
                allowMultiple = false,
            ),
            plan,
        )
    }

    @Test
    fun `falls back to wildcard when an unknown file extension is requested`() {
        val plan = WebViewFileChooser.plan(
            FileChooserSpec(
                acceptTypes = listOf(".pdf", ".unknownext"),
                allowMultiple = true,
                captureEnabled = false,
            ),
            extensionToMime = testExtensionMap::get,
        )

        assertEquals(
            FileChooserPlan.DocumentPicker(
                primaryMimeType = "*/*",
                extraMimeTypes = emptyList(),
                allowMultiple = true,
            ),
            plan,
        )
    }

    @Test
    fun `coordinator delivers multiple clipData URIs when selected`() {
        val coordinator = FileChooserCoordinator<String>()
        var received: List<String>? = emptyList()
        coordinator.begin { received = it }

        coordinator.completePickerResult(
            resultOk = true,
            singleUri = null,
            clipUris = listOf("content://img/1", "content://img/2"),
        )

        assertEquals(listOf("content://img/1", "content://img/2"), received)
        assertFalse(coordinator.hasPending)
    }

    @Test
    fun `coordinator delivers single URI when clipData is absent`() {
        val coordinator = FileChooserCoordinator<String>()
        var received: List<String>? = emptyList()
        coordinator.begin { received = it }

        coordinator.completePickerResult(
            resultOk = true,
            singleUri = "content://doc/42",
            clipUris = emptyList(),
        )

        assertEquals(listOf("content://doc/42"), received)
        assertFalse(coordinator.hasPending)
    }

    @Test
    fun `coordinator delivers null on picker cancellation`() {
        val coordinator = FileChooserCoordinator<String>()
        var received: List<String>? = listOf("sentinel")
        coordinator.begin { received = it }

        coordinator.completePickerResult(
            resultOk = false,
            singleUri = "content://ignored",
            clipUris = emptyList(),
        )

        assertNull(received)
        assertFalse(coordinator.hasPending)
    }

    @Test
    fun `coordinator cancels stale callback before starting a new chooser`() {
        val coordinator = FileChooserCoordinator<String>()
        var firstCallbackInvoked = false
        var firstValue: List<String>? = listOf("sentinel")
        coordinator.begin {
            firstCallbackInvoked = true
            firstValue = it
        }

        var secondValue: List<String>? = null
        coordinator.begin { secondValue = it }

        assertTrue(firstCallbackInvoked)
        assertNull(firstValue)
        assertTrue(coordinator.hasPending)

        coordinator.completePickerResult(
            resultOk = true,
            singleUri = "content://second",
            clipUris = emptyList(),
        )
        assertEquals(listOf("content://second"), secondValue)
    }

    @Test
    fun `coordinator handles camera capture success and empty-file failure`() {
        val coordinator = FileChooserCoordinator<String>()
        var received: List<String>? = null
        coordinator.begin { received = it }
        coordinator.setPendingCameraOutput("content://fileprovider/capture.jpg")

        coordinator.completeCameraResult(resultOk = true, fileHasContent = true)
        assertEquals(listOf("content://fileprovider/capture.jpg"), received)

        var failedResult: List<String>? = listOf("sentinel")
        coordinator.begin { failedResult = it }
        coordinator.setPendingCameraOutput("content://fileprovider/empty.jpg")
        coordinator.completeCameraResult(resultOk = true, fileHasContent = false)
        assertNull(failedResult)
    }

    @Test
    fun `createCameraCaptureFile creates jpg inside camera_captures subdirectory`() {
        val tempRoot = Files.createTempDirectory("purrcy_test_cache").toFile()
        try {
            val file = WebViewFileChooser.createCameraCaptureFile(tempRoot)
            assertTrue(file.exists())
            assertEquals(WebViewFileChooser.CAMERA_CAPTURES_DIR, file.parentFile?.name)
            assertTrue(file.name.endsWith(".jpg"))
        } finally {
            tempRoot.deleteRecursively()
        }
    }
}
