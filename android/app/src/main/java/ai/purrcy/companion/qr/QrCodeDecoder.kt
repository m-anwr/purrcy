package ai.purrcy.companion.qr

import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer

/**
 * Decodes QR codes from CameraX YUV luminance planes using ZXing.
 * Pure JVM class so it can be unit-tested without an Android runtime.
 */
class QrCodeDecoder {

    private val reader = MultiFormatReader().apply {
        setHints(
            mapOf(
                DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.QR_CODE),
                DecodeHintType.TRY_HARDER to true,
            ),
        )
    }

    fun decodeYuv(
        yPlane: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int = width,
    ): String? {
        if (width <= 0 || height <= 0 || yPlane.isEmpty()) return null
        val normalized = if (rowStride == width) {
            yPlane
        } else {
            compactRowStride(yPlane, width, height, rowStride)
        }
        val source = PlanarYUVLuminanceSource(
            normalized,
            width,
            height,
            0,
            0,
            width,
            height,
            false,
        )
        val bitmap = BinaryBitmap(HybridBinarizer(source))
        return try {
            reader.decodeWithState(bitmap).text
        } catch (_: NotFoundException) {
            null
        } finally {
            reader.reset()
        }
    }

    private fun compactRowStride(
        src: ByteArray,
        width: Int,
        height: Int,
        rowStride: Int,
    ): ByteArray {
        val dst = ByteArray(width * height)
        for (row in 0 until height) {
            val srcOffset = row * rowStride
            if (srcOffset + width > src.size) break
            System.arraycopy(src, srcOffset, dst, row * width, width)
        }
        return dst
    }
}
