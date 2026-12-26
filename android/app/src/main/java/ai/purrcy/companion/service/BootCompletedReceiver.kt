package ai.purrcy.companion.service

import ai.purrcy.companion.PurrcyApplication
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent

/**
 * Restarts [PurrcyDeviceService] after device reboot (or app upgrade) when the device is
 * paired and Background Sync is enabled.
 */
class BootCompletedReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val action = intent.action
        if (action != Intent.ACTION_BOOT_COMPLETED && action != Intent.ACTION_MY_PACKAGE_REPLACED) {
            return
        }
        val app = context.applicationContext as? PurrcyApplication ?: return
        if (app.companionPreferences.backgroundSyncEnabled && app.authRepository.loadCredentials() != null) {
            PurrcyDeviceService.syncServiceState(app)
        }
    }
}
